"""fund-info-pipeline: 多基金信息域统一编排入口。

逐基金(节流内联在 client):
1. validate_fund.do 在架探测 —— 不在架(QDII 美元份额等)直接跳过, 不发概要/切片;
2. eid_fund_info 家族骨架行兜底(validate 实证 fundId; 既有行不触碰, 见 _ensure_skeleton);
3. gaiyao_refresh —— FA010070/080 概要月度切片索引 → 最新份下载 → 解析 →
   主档经理/基准/投资文本 + 份额费率落地(真站, ~4-5 分钟/只, 节流 pacing);
4. FC100050(经理变更公告)月度切片索引(复用 month_slices 防服务端单窗口跨度上限)。

单基金失败(概要 FAILED / validate 异常或不在架)记台账后继续下一只, 不中止整批。

全部基金循环结束后统一收尾(整批各一次, 幂等):
  pdf_backlog 定向清仓(仅本批基金 × FC100050, limit 500, 最新优先) →
  parse_recent_events(lookback 覆盖整个窗口 + 10 天余量) →
  manager_info_refresh(人员派生, 纯本地) → shareclass_refresh(份额主档重建, 纯本地)。

stats 契约: {"status": DONE|FAILED, "codes_ok", "codes_failed",
"skipped_not_on_eid", "steps", "error"} —— DONE=至少一只跑通且收尾无硬异常;
全部基金失败置 FAILED(CLI 退出码非 0); 空码清单直接 FAILED 不出门
(防 pdf_backlog 空 IN 过滤退化为全量下载)。
"""
from __future__ import annotations

import datetime as dt
import logging

import sqlalchemy as sa
from sqlalchemy.dialects.mysql import insert

from funddm.collectors.bulletin_index import BulletinIndexCollector
from funddm.collectors.document_pdf import pdf_backlog
from funddm.collectors.events import parse_recent_events
from funddm.collectors.gaiyao import gaiyao_refresh, month_slices
from funddm.collectors.manager_info import manager_info_refresh
from funddm.collectors.shareclass import shareclass_refresh
from funddm.db.models import t_fund_info

log = logging.getLogger("funddm.pipelines.fund_info")

EVENT_CODE = "FC100050"   # 经理变更公告类
PDF_DRAIN_LIMIT = 500     # 收尾清仓上限(定向子集, 量小)
LOOKBACK_PAD_DAYS = 10    # 事件解析回看余量


def _ensure_skeleton(engine, code: str, fund_id: str) -> str:
    """eid_fund_info 家族行兜底: 按 FUND_CODE 预查, 无行才 INSERT
    (EID_FUND_ID=validate 实证值, INFO_STATUS='SKELETON'), ODKU 以同值自写
    兜 UK_EID_FUND_ID 相撞(不同码同 fundId 时 no-op, 不增行不改旧行)。
    已有行一律 'exists' 原样返回 —— INFO_STATUS 恒不降级、fundId 漂移保守不追。"""
    with engine.begin() as conn:
        exists = conn.execute(sa.select(t_fund_info.c.ID).where(
            t_fund_info.c.FUND_CODE == code).limit(1)).scalar()
        if exists:
            return "exists"
        stmt = insert(t_fund_info).values(
            EID_FUND_ID=fund_id, FUND_CODE=code, INFO_STATUS="SKELETON")
        stmt = stmt.on_duplicate_key_update(
            EID_FUND_ID=stmt.inserted.EID_FUND_ID)  # 相撞即同值自写 = no-op
        conn.execute(stmt)
        return "inserted"


def fund_info_pipeline(engine, client, store, settings, codes: list[str],
                       start_date: str, end_date: str | None = None) -> dict:
    """逐基金 validate → 概要(主档/份额费率) → FC100050 月度切片索引(经理事件);
    全部完成后: PDF 定向清仓 → 事件解析 → 人员派生 → 份额主档重建。返回完整 stats。"""
    codes = list(dict.fromkeys(codes or []))  # 去重保序
    if not codes:
        return {"status": "FAILED", "codes_ok": [], "codes_failed": [],
                "skipped_not_on_eid": [], "steps": {},
                "error": "codes 为空: 拒绝空批(收尾清仓的空 IN 过滤会退化为全量下载)"}
    end_date = end_date or dt.date.today().isoformat()
    windows = month_slices(start_date, end_date)
    lookback_days = ((dt.date.today() - dt.date.fromisoformat(start_date)).days
                     + LOOKBACK_PAD_DAYS)
    stats: dict = {"status": "DONE", "codes_ok": [], "codes_failed": [],
                   "skipped_not_on_eid": [], "steps": {}, "error": None}
    steps = stats["steps"]
    steps["skeleton"], steps["gaiyao"], steps["fc100050_index"] = {}, {}, {}
    errors: list[str] = []

    for code in codes:
        try:
            fund_id = client.validate_fund(code)
        except Exception as e:  # noqa: BLE001 — validate 兜底承诺: 异常折叠为不在架
            log.warning("pipeline validate %s raised: %s", code, e)
            fund_id = None
        if not fund_id:
            stats["skipped_not_on_eid"].append(code)
            continue
        try:
            steps["skeleton"][code] = _ensure_skeleton(engine, code, fund_id)
        except Exception as e:  # noqa: BLE001 — 骨架为兜底非门禁, 失败不挡概要(可自行建行)
            errors.append(f"skeleton {code}: {str(e)[:120]}")
            steps["skeleton"][code] = f"FAILED: {str(e)[:80]}"
        try:
            g = gaiyao_refresh(engine, client, store, settings, fund_code=code,
                               start_date=start_date, end_date=end_date)
        except Exception as e:  # noqa: BLE001 — handler 层约定: 异常折叠为 FAILED
            log.exception("pipeline gaiyao %s raised", code)
            g = {"status": "FAILED", "funds": 0, "classes": 0, "pdfs": 0,
                 "error": str(e)[:1000]}
        steps["gaiyao"][code] = g
        if g.get("status") != "DONE":
            stats["codes_failed"].append(code)
            errors.append(f"gaiyao {code}: {g.get('status')} {str(g.get('error'))[:120]}")
            continue
        stats["codes_ok"].append(code)
        slices = []
        for a, b in windows:
            try:
                s = BulletinIndexCollector(
                    client=client, store=store, engine=engine, settings=settings,
                    start_date=a, end_date=b, codes=[EVENT_CODE], fund_code=code).run()
            except Exception as e:  # noqa: BLE001 — 单切片失败不中止其余窗口
                log.exception("pipeline fc100050 slice %s %s~%s failed", code, a, b)
                s = {"status": "FAILED", "requests": 0, "rows": 0, "error": str(e)[:200]}
            slices.append({"window": [a, b],
                           "status": s.get("status"), "requests": s.get("requests"),
                           "rows": s.get("rows")})
            if s.get("status") not in ("DONE", "SKIPPED_BACKOFF"):
                errors.append(f"fc100050 {code}@{a}~{b}: {s.get('status')} "
                              f"{str(s.get('error'))[:80]}")
        steps["fc100050_index"][code] = slices

    # ---- 收尾(整批各一次, 本地步骤幂等): 清仓→解析→派生→份额刷新 ----
    hard = False
    try:
        steps["pdf_backlog"] = pdf_backlog(engine, client, settings.data_root, settings,
                                           limit=PDF_DRAIN_LIMIT, report_codes=[EVENT_CODE],
                                           fund_codes=codes, order_desc=True)
    except Exception as e:  # noqa: BLE001
        log.exception("pipeline pdf_backlog failed")
        steps["pdf_backlog"] = {"status": "FAILED", "done": 0, "error": str(e)[:1000]}
        errors.append(f"pdf_backlog: {str(e)[:120]}")
        hard = True
    try:
        steps["events"] = parse_recent_events(engine, client, lookback_days=lookback_days,
                                              data_root=settings.data_root)
    except Exception as e:  # noqa: BLE001
        log.exception("pipeline parse_recent_events failed")
        steps["events"] = {"status": "FAILED", "error": str(e)[:1000]}
        errors.append(f"events: {str(e)[:120]}")
        hard = True
    try:
        steps["manager"] = manager_info_refresh(engine)
    except Exception as e:  # noqa: BLE001
        log.exception("pipeline manager_info_refresh failed")
        steps["manager"] = {"status": "FAILED", "error": str(e)[:1000]}
        errors.append(f"manager: {str(e)[:120]}")
        hard = True
    try:
        steps["shareclass"] = shareclass_refresh(engine, settings.data_root)
    except Exception as e:  # noqa: BLE001
        log.exception("pipeline shareclass_refresh failed")
        steps["shareclass"] = {"status": "FAILED", "error": str(e)[:1000]}
        errors.append(f"shareclass: {str(e)[:120]}")
        hard = True

    stats["error"] = ("; ".join(errors)[:1000]) or None
    if hard:
        stats["status"] = "FAILED"
    elif stats["codes_failed"] and not stats["codes_ok"]:
        stats["status"] = "FAILED"  # 全军覆没 → 退出码非 0, 台账见 codes_failed
    return stats
