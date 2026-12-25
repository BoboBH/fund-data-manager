"""基金详情页补齐采集(backlog 型)。domain=fund_detail。

扫描 eid_fund_info 骨架行(INFO_STATUS='SKELETON', ORDER BY ID LIMIT), 逐条
GET fund_detail.do → 原始 HTML 经 RawStore 落盘 → eid_raw_fetch_catalog 登记
(复用 document_pdf._register, UK 幂等) → parse_fund_detail 解析字段 →
ODKU 补齐 eid_fund_info(全称/成立日/托管人/经理/类型/双费率), 解析器判定
全称或成立日命中时置 INFO_STATUS=FULL → 推进 eid_fund_registry.DETAIL_LAST_FETCH。

非 200 响应或行内异常(毒行): 跳过该行, 不落盘/不登记/不推进
DETAIL_LAST_FETCH(下轮重试), 台账入批次 ERROR_MSG("skipped rows: fid:HTTP n"
/ "fid:error: 摘要", 前 10 条), 批次仍 DONE — 单行毒行不得头阻塞整队;
FAILED 仅留给非行级灾难(如批次结构层异常), 摘要 str[:1000], done 计数仍返回。
收尾以 update_batch_cursor 写计数: ROWS_DONE=成功补齐数,
REQUESTS_DONE=本批扫描行数; 终态写出加防护, finish 失败不外抛、不掩盖原结果。

重扫口径如实: 扫描只过滤 INFO_STATUS='SKELETON'(ORDER BY ID LIMIT) — 解析仍
SKELETON 的行(如缺成立日/全称的页族)每轮原样重扫; DETAIL_LAST_FETCH 推进
仅是簿记, 不是重扫过滤; 季度全刷只刷新 FULL 行。冒烟期观察
"SKELETON 且 DETAIL_LAST_FETCH 非空" 计数, 评估该类行占比。
"""
from __future__ import annotations

import datetime as dt
import logging

import sqlalchemy as sa

from funddm.collectors.document_pdf import _register
from funddm.db.dao import get_or_create_batch, update_batch_cursor, finish_batch, is_backed_off
from funddm.eid.endpoints import ENDPOINTS
from funddm.eid.fund_detail_parser import parse_fund_detail
from funddm.raw_store import RawStore

log = logging.getLogger("funddm.fund_info")


def _skeleton_candidates(engine, limit: int, since: str | None) -> list[dict]:
    """SKELETON 候选集: since=None → 全量骨架(旧口径); 设窗(如近10天) → 仅
    有近期公告活动的骨架基金(增量口径, 用户 2026-12-25 指定: 不全量 backfill,
    只做最近10天出来的)。"""
    base = ("SELECT f.EID_FUND_ID fid, f.FUND_CODE code FROM eid_fund_info f "
            "WHERE f.INFO_STATUS='SKELETON'")
    if since is None:
        sql, params = base + " ORDER BY f.ID LIMIT :l", {"l": limit}
    else:
        sql = (base + " AND EXISTS (SELECT 1 FROM eid_bulletin b "
                      "WHERE b.FUND_CODE=f.FUND_CODE AND b.UPLOAD_DATE >= :since) "
                      "ORDER BY f.ID LIMIT :l")
        params = {"l": limit, "since": since}
    with engine.begin() as c:
        return c.execute(sa.text(sql), params).mappings().all()


def fund_info_backlog(engine, client, data_root: str, settings, limit: int = 200,
                      days: int | None = None) -> dict:
    """骨架基金 → 详情页抓取/落盘/登记 → 解析补齐 INFO_STATUS=FULL(全称或成立日命中)。
    days=None 全量骨架(旧口径); days=N 增量: 仅近 N 天有公告活动的骨架基金。
    非 200/异常行跳过不推进(台账留痕)。返回 stats dict:
    {"status": DONE|FAILED, "done": 补齐数, "error": 摘要} — 中途异常批次
    FAILED 时 CLI 据此退出码非 0, 不再以 done 计数掩盖。"""
    if is_backed_off(engine, "fund_detail", ENDPOINTS["fund_detail"]):  # 批次级退避让路
        return {"status": "SKIPPED_BACKOFF", "done": 0, "error": None}
    store = RawStore(data_root)
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat() if days else None
    rows = _skeleton_candidates(engine, limit, since)
    if not rows:
        return {"status": "DONE", "done": 0, "error": None}
    with engine.begin() as c:
        batch = get_or_create_batch(c, "fund_detail", {"mode": "skeleton", "n": len(rows)})
    done = 0
    failures: list[tuple[str, str]] = []
    status, error = "DONE", None
    try:
        for r in rows:
            params = {"fundId": r["fid"], "rnd": "0.1"}
            try:  # 行级隔离: 毒行只进台账, 不中止批次(FAILED 留给非行级灾难)
                res = client.get(ENDPOINTS["fund_detail"], params)
                if res.status_code != 200:
                    failures.append((r["fid"], f"HTTP {res.status_code}"))
                    continue  # 不推进 DETAIL_LAST_FETCH, 下轮重试
                fields = parse_fund_detail(res.content.decode("utf-8", errors="replace"))
                url = settings.base_url + ENDPOINTS["fund_detail"]
                stored = store.save("fund_detail", f"{r['fid']}.html", res.content, meta={
                    "url": url, "params": params, "batch_id": batch["BATCH_ID"],
                    "http_status": res.status_code, "content_type": res.content_type})
                with engine.begin() as c:
                    _register(c, batch["BATCH_ID"], "fund_detail", ENDPOINTS["fund_detail"],
                              params, url, res, stored, dt.date.today())
                    # 只补不洗: 详情页缺字段(NULL)不冲掉概要已落值(563130 实证:
                    # 募集期详情页无经理, 曾把概要落的经理名冲成 NULL);
                    # INFO_STATUS 只升不降(FULL 不因详情页缺字段回 SKELETON)
                    c.execute(sa.text(
                        "UPDATE eid_fund_info SET FULL_NAME=COALESCE(:f, FULL_NAME), "
                        "FOUND_DATE=COALESCE(:d, FOUND_DATE), "
                        "CUSTODIAN_NAME=COALESCE(:c, CUSTODIAN_NAME), "
                        "MANAGER_NAME=COALESCE(:m, MANAGER_NAME), "
                        "FUND_TYPE_NAME=COALESCE(:t, FUND_TYPE_NAME), "
                        "ORGAN_NAME=COALESCE(:o, ORGAN_NAME), "
                        "MGMT_FEE_RATE=COALESCE(:mf, MGMT_FEE_RATE), "
                        "CUSTODY_FEE_RATE=COALESCE(:cf, CUSTODY_FEE_RATE), "
                        "INFO_STATUS=IF(INFO_STATUS='FULL', 'FULL', :s) "
                        "WHERE EID_FUND_ID=:fid"),
                        {"f": fields["FULL_NAME"], "d": fields["FOUND_DATE"],
                         "c": fields["CUSTODIAN_NAME"], "m": fields["MANAGER_NAME"],
                         "t": fields["FUND_TYPE_NAME"], "o": fields["ORGAN_NAME"],
                         "mf": fields["MGMT_FEE_RATE"], "cf": fields["CUSTODY_FEE_RATE"],
                         "s": fields["INFO_STATUS"], "fid": r["fid"]})
                    c.execute(sa.text("UPDATE eid_fund_registry SET DETAIL_LAST_FETCH=:d "
                                      "WHERE EID_FUND_ID=:fid"),
                              {"d": dt.date.today(), "fid": r["fid"]})
            except Exception as e:  # noqa: BLE001 — 单行失败(网络层已重试过), 隔离留痕
                failures.append((r["fid"], f"error: {e}"))
                log.exception("row fund %s failed, skipped", r["fid"])
                continue
            done += 1
    except Exception as e:  # noqa: BLE001 — 非行级灾难(结构层), 中止本批
        status, error = "FAILED", str(e)[:1000]
        log.exception("fund_info_backlog aborted, batch %s", batch["BATCH_ID"])
    if failures and status == "DONE":  # 台账(均带 fid); FAILED 时异常摘要优先
        note = "skipped rows: " + "; ".join(f"{fid}:{msg}" for fid, msg in failures[:10])
        error = ((error + "; ") if error else "") + note
        error = error[:1000] if error else None
    try:  # 终态写出: 计数 + 状态; 失败不外抛、不掩盖原结果
        with engine.begin() as c:
            update_batch_cursor(c, batch["BATCH_ID"], None, rows_done=done,
                                requests_done=len(rows))
            finish_batch(c, batch["BATCH_ID"], status, error)
    except Exception:  # noqa: BLE001
        log.exception("finish failed for batch %s", batch["BATCH_ID"])
    return {"status": status, "done": done, "error": error}
