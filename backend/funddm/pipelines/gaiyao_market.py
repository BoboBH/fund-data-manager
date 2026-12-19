"""gaiyao-market: 市场全量概要解析 pipeline(台账防重复, 分夜跑可配)。

与单基金 gaiyao_refresh(索引→按份额分组→下载)互补: 本 pipeline 不发索引请求,
直接扫 eid_bulletin 近 N 天(或显式 start_date)FA010070/FA010080 概要公告
(全市场; fund_codes 可定向补数), 逐份:

1. PDF: PDF_PATH 已有且文件在盘 → 直接读取不重下; 悬空/为空 →
   instance_show_pdf_id.do?instanceid=UPLOAD_INFO_ID(单参数, 实证带
   uploadInfoDetailId 反被 404)下载 → 三重校验(魔数/体积/fitz, 失败重下 1 次)
   → RawStore 存 gaiyao_market/<UDID>.pdf + eid_raw_fetch_catalog 登记
   → 回填 eid_bulletin.PDF_PATH(与 pdf_backlog 同口径);
2. 文本: fitz 提取 → 少于 10 字符视为扫描件(图像 PDF): 台账 DONE +
   DETAIL='image pdf', 不重试;
3. 解析落地: parse_gaiyao → apply_gaiyao_result(main_code=公告 FUND_CODE,
   fid=公告 FUND_ID)—— 份额费率 + 家族字段一次落地;
4. 台账: eid_process_log(PROCESS_TYPE='gaiyao_parse',
   TARGET_ID=CAST(UPLOAD_INFO_DETAIL_ID AS CHAR)) 唯一键 ODKU。

防重复: 扫描 LEFT JOIN 台账只排除 STATUS='DONE' —— FAILED 行下轮自动重扫重下
(重试友好); 落地+DONE 同一事务原子(失败整体回滚), FAILED 单独事务补记。
每份独立事务, 单份异常不中止后续。limit 截断待处理清单(扫描序 UPLOAD_DATE
DESC 最新优先), 供分夜跑。返回
{"status", "announcements": 窗口公告数, "parsed": 成功处理数,
"failed": [(UDID, 错误摘要)...], "skipped_done": 台账 DONE 跳过数}。
"""
from __future__ import annotations

import datetime as dt
import logging

import sqlalchemy as sa
from sqlalchemy import bindparam
from sqlalchemy.dialects.mysql import insert

from funddm.collectors.document_pdf import _register, validate_pdf
from funddm.collectors.gaiyao import GAIYAO_CODES, _pdf_text, apply_gaiyao_result
from funddm.db.dao import get_or_create_batch
from funddm.db.models import t_process_log
from funddm.eid.endpoints import ENDPOINTS
from funddm.eid.gaiyao_parser import parse_gaiyao

log = logging.getLogger("funddm.pipelines.gaiyao_market")

PROCESS_TYPE = "gaiyao_parse"  # 台账处理类型(其他处理域按自定类型复用同表)
_MIN_TEXT = 10                 # 文字层阈值: 少于该字符数视为扫描件(DONE 不重试)
DOMAIN = "gaiyao_market"       # RAW 归档域 + 批次 DOMAIN

# 扫描: 窗口内概要公告 + DONE 台账可见性(done_seen); FAILED 不在 JOIN 条件内
# → 不置 done_seen → 下轮重试。UPLOAD_INFO_ID 空 = 无 PDF 可下, 永不可处理, 排除。
# CAST 结果默认取连接排序规则(MySQL 8 为 utf8mb4_0900_ai_ci), 与表列
# general_ci 相撞报 1267 —— 显式 COLLATE 对齐(1267 实证)。
_SCAN_SQL = (
    "SELECT b.UPLOAD_INFO_DETAIL_ID udid, b.UPLOAD_INFO_ID uid, b.FUND_ID fid, "
    "b.FUND_CODE fcode, b.UPLOAD_DATE udate, b.PDF_PATH ppath, "
    "(pl.ID IS NOT NULL) done_seen "
    "FROM eid_bulletin b LEFT JOIN eid_process_log pl "
    "ON pl.PROCESS_TYPE = :ptype AND pl.STATUS = 'DONE' "
    "AND pl.TARGET_ID = CAST(b.UPLOAD_INFO_DETAIL_ID AS CHAR) "
    "COLLATE utf8mb4_general_ci "
    "WHERE b.REPORT_CODE IN :codes AND b.UPLOAD_DATE >= :start "
    "AND b.UPLOAD_INFO_ID IS NOT NULL"
    "{fund_filter}"
    " ORDER BY b.UPLOAD_DATE DESC, b.UPLOAD_INFO_DETAIL_ID DESC")


def _ledger(conn, target: str, status: str, detail: str | None = None) -> None:
    """台账 ODKU: (PROCESS_TYPE, TARGET_ID) 唯一, 重处理翻新 STATUS/DETAIL。"""
    stmt = insert(t_process_log).values(
        PROCESS_TYPE=PROCESS_TYPE, TARGET_ID=target, STATUS=status, DETAIL=detail)
    conn.execute(stmt.on_duplicate_key_update(STATUS=status, DETAIL=detail))


def _obtain_pdf(engine, client, store, url: str, batch_id: str, r) -> bytes:
    """取单份 PDF 字节: PDF_PATH 在盘复用; 否则下载→校验(重下 1 次)→归档→
    登记→回填 PDF_PATH(独立事务: 后续解析失败不丢已下载件)。损坏件抛 ValueError
    (外层记 FAILED 台账, 下轮重下)。"""
    rel, uid = r["ppath"], r["uid"]
    if rel and (store.root / rel).is_file():  # 已归档件直接复用, 不重复下载
        return (store.root / rel).read_bytes()
    params = {"instanceid": uid}  # 只传 instanceid(带 uploadInfoDetailId 反 404)
    res = client.get(ENDPOINTS["pdf"], params)
    if not validate_pdf(res.content):  # 校验失败重下 1 次(仿 pdf_backlog)
        res = client.get(ENDPOINTS["pdf"], params)
    if not validate_pdf(res.content):
        raise ValueError(f"bad pdf instanceid={uid} {len(res.content)}B")
    stored = store.save(DOMAIN, f"{r['udid']}.pdf", res.content, meta={
        "url": url, "params": params, "batch_id": batch_id,
        "http_status": res.status_code, "content_type": res.content_type})
    with engine.begin() as c:
        _register(c, batch_id, DOMAIN, ENDPOINTS["pdf"], params, url, res,
                  stored, r["udate"])
        c.execute(sa.text("UPDATE eid_bulletin SET PDF_PATH=:p "
                          "WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                  {"p": stored.rel_path, "u": r["udid"]})
    return res.content


def _process_one(engine, client, store, url: str, batch_id: str, r) -> str:
    """单份公告全处理(取 PDF → 文本 → 解析 → 落地 + DONE 台账), 返回台账 DETAIL。
    落地与 DONE 同一事务原子; 扫描件不解析直接 DONE(不重试)。异常上抛由外层
    记 FAILED(重试友好)并继续下一份。"""
    udid = str(r["udid"])
    content = _obtain_pdf(engine, client, store, url, batch_id, r)
    text = _pdf_text(content)
    if len(text.strip()) < _MIN_TEXT:  # 扫描件: 无文字层, DONE 收口不重试
        with engine.begin() as c:
            _ledger(c, udid, "DONE", "image pdf")
        return "image pdf"
    doc = parse_gaiyao(text)
    with engine.begin() as c:  # 落地 + DONE 原子: 任一异常整体回滚(无半落地状态)
        applied = apply_gaiyao_result(c, doc, main_code=r["fcode"], fid=r["fid"])
        detail = f"code={applied['class_code']}" if applied["class_code"] else "no code"
        _ledger(c, udid, "DONE", detail)
    return detail


def gaiyao_market_pipeline(engine, client, store, settings, days: int = 7,
                           start_date: str | None = None, limit: int | None = None,
                           fund_codes: list[str] | None = None) -> dict:
    """市场全量概要解析: 扫描近 N 天概要公告(台账防重复)→逐份下载/复用 PDF→
    解析→落地→台账。start_date 缺省 today-days 回推; limit 截断待处理清单
    (最新优先, 分夜跑); fund_codes 定向基金码(补数/测试, 缺省全市场)。
    单份失败记 FAILED 台账 + failed 清单后继续, 不中止整批。"""
    start = start_date or (dt.date.today() - dt.timedelta(days=days)).isoformat()
    stats: dict = {"status": "DONE", "announcements": 0, "parsed": 0,
                   "failed": [], "skipped_done": 0, "error": None}
    sql = _SCAN_SQL.format(
        fund_filter=" AND b.FUND_CODE IN :fcs" if fund_codes else "")
    try:
        with engine.connect() as conn:
            stmt = sa.text(sql).bindparams(bindparam("codes", expanding=True))
            params: dict = {"codes": list(GAIYAO_CODES), "start": start,
                            "ptype": PROCESS_TYPE}
            if fund_codes:
                params["fcs"] = list(fund_codes)
            rows = conn.execute(stmt, params).mappings().all()
    except Exception as e:  # noqa: BLE001 — 扫描失败无方可处理, 折叠为 FAILED
        log.exception("gaiyao_market scan failed")
        stats.update(status="FAILED", error=str(e)[:1000])
        return stats
    stats["announcements"] = len(rows)
    pending = [r for r in rows if not r["done_seen"]]
    stats["skipped_done"] = len(rows) - len(pending)
    if limit is not None:
        pending = pending[:max(0, limit)]
    if not pending:
        return stats
    with engine.begin() as c:
        batch = get_or_create_batch(c, DOMAIN, {"days": days, "start": start,
                                                "limit": limit})
    batch_id, url = batch["BATCH_ID"], settings.base_url + ENDPOINTS["pdf"]
    for r in pending:
        udid = str(r["udid"])
        try:
            _process_one(engine, client, store, url, batch_id, r)
            stats["parsed"] += 1
        except Exception as e:  # noqa: BLE001 — 单份失败不中止: FAILED 台账后继续
            log.exception("gaiyao_market %s failed", udid)
            stats["failed"].append((udid, str(e)[:200]))
            try:
                with engine.begin() as c:
                    _ledger(c, udid, "FAILED", str(e)[:1000])
            except Exception:  # noqa: BLE001 — FAILED 补记失败不掩盖原错误
                log.exception("gaiyao_market ledger FAILED write %s", udid)
    return stats
