"""事件类公告解析入库(Task 16)。扫描 eid_bulletin 近期五类事件公告 →
标题+PDF 文本 → extract_events 规则提取 → 按公告先删后插(幂等刷新:
重跑同公告整行替换, 置信度升级不残留旧行)。

日期哨兵约定(对照 alembic 0001 DDL):
- eid_event_dividend.EX_DATE / eid_event_split.EFFECT_DATE 均 NOT NULL DEFAULT
  '1000-01-01', 但显式插入 NULL 会违反约束 → 解析不到日期的行在入库前置
  '1000-01-01' 占位(未解析日期的行即为占位行, 占位值固定 → 同公告重跑 UK 稳定)。

_UPDATES(update_cols)逐表对照 UK 写死, 一律不含 UK 列(ODKU 更新 UK 列无意义
且会破坏幂等语义):
- eid_event_manager      UK(ANNOUNCE_DETAIL_ID,MANAGER_NAME,CHANGE_TYPE)
- eid_event_fee          UK(ANNOUNCE_DETAIL_ID,FEE_TYPE)
- eid_event_dividend     UK(SOURCE_TYPE,ANNOUNCE_DETAIL_ID,EID_FUND_ID,EX_DATE)
                         (SOURCE_TYPE 由本模块固定 'ANNOUNCE' 提供; EX_DATE 是
                          UK 列不更新, 占位行固定 '1000-01-01' → UK 稳定)
- eid_event_split        UK(ANNOUNCE_DETAIL_ID,EID_FUND_ID,ACTION_TYPE,EFFECT_DATE)
                         (EFFECT_DATE 既是 UK 列又是哨兵列 → 从 update_cols 去掉:
                          占位行固定 '1000-01-01', 真实日期行是新 UK, 先删后插
                          已保证无残留, 无需 update)
"""
from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path

import fitz
import sqlalchemy as sa
from sqlalchemy import bindparam

from funddm.db.dao import insert_rows
from funddm.db.models import t_event_dividend, t_event_fee, t_event_manager, t_event_split
from funddm.eid.extractors import extract_events

log = logging.getLogger("funddm.events")

EVENT_CODES = ("FC100050", "FC140010", "FC130050", "FC130060", "FC200040")
_TABLES = {"FC100050": t_event_manager, "FC140010": t_event_fee,
           "FC130050": t_event_dividend, "FC130060": t_event_dividend,
           "FC200040": t_event_split}
_UPDATES = {
    t_event_manager: ["CONFIDENCE", "PARSE_NOTE", "CHANGE_DATE"],
    t_event_fee: ["OLD_RATE", "NEW_RATE", "EFFECT_DATE", "CONFIDENCE", "PARSE_NOTE"],
    t_event_dividend: ["PER_UNIT_AMOUNT", "RECORD_DATE", "PAY_DATE", "CONFIDENCE", "PARSE_NOTE"],
    t_event_split: ["SPLIT_RATIO", "BASE_DATE", "CONFIDENCE", "PARSE_NOTE"],
}
_SENTINEL = {t_event_dividend: "EX_DATE", t_event_split: "EFFECT_DATE"}


def _pdf_text(data_root: str, udid, pdf_path: str | None) -> str | None:
    """本地已归档 PDF → 全文文本; 缺文件/解析失败返回 None(标题规则兜底)。"""
    if not pdf_path:
        return None
    p = Path(data_root) / pdf_path
    if not p.exists():
        log.warning("pdf missing for bulletin %s: %s", udid, pdf_path)
        return None
    try:
        with fitz.open(str(p)) as doc:
            return "\n".join(pg.get_text() for pg in doc)
    except Exception:  # noqa: BLE001
        log.exception("pdf text extract fail %s", pdf_path)
        return None


def parse_recent_events(engine, client, lookback_days: int = 3, data_root: str = "./data/raw") -> dict:
    """扫描近期事件类公告 → 标题+PDF文本提取 → 按公告先删后插(幂等刷新,置信度升级不残留旧行)。

    毒公告隔离: 单公告解析/入库异常不中止窗口 — 记 stats["failed"]
    ((UPLOAD_INFO_DETAIL_ID, 摘要[:200]) 台账)后继续后续公告, 事件无
    eid_crawl_batch 行, failed 清单即运维信号。status 仅在整体灾难时 FAILED。
    client 按基线签名保留(当前实现只读本地已归档 PDF, 不发起下载; 无 PDF 时走标题规则)。
    """
    since = (dt.date.today() - dt.timedelta(days=lookback_days)).isoformat()
    with engine.begin() as c:
        rows = c.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID udid, FUND_ID, FUND_CODE, FUND_SHORT_NAME, "
            "REPORT_CODE, REPORT_NAME, PDF_PATH FROM eid_bulletin "
            "WHERE REPORT_CODE IN :codes AND UPLOAD_DATE >= :since ORDER BY ID")
            .bindparams(bindparam("codes", expanding=True)),
            {"codes": list(EVENT_CODES), "since": since}).mappings().all()
    n = 0
    failed: list[tuple[int, str]] = []  # 毒公告台账 (udid, 摘要)
    status, error = "DONE", None
    try:
        for b in rows:
            try:
                text = _pdf_text(data_root, b["udid"], b["PDF_PATH"])
                events = extract_events(b["REPORT_CODE"], b["REPORT_NAME"], text)
                table = _TABLES[b["REPORT_CODE"]]
                with engine.begin() as c:
                    c.execute(sa.text(f"DELETE FROM {table.name} WHERE ANNOUNCE_DETAIL_ID=:a"),
                              {"a": b["udid"]})
                    for ev in events:
                        # 提取器注释(REIT总额分配 total=...)与 title 注释拼接保留,
                        # 不能被 title 注释整体覆盖(否则总额信息入库即丢)
                        note = f"title={b['REPORT_NAME'][:80]}"
                        if ev.get("PARSE_NOTE"):
                            note = f"{note};{ev['PARSE_NOTE']}"
                        row = {"ANNOUNCE_DETAIL_ID": b["udid"], "EID_FUND_ID": b["FUND_ID"],
                               "FUND_CODE": b["FUND_CODE"], "FUND_SHORT_NAME": b["FUND_SHORT_NAME"],
                               **ev, "PARSE_NOTE": note}
                        if b["REPORT_CODE"] == "FC100050":
                            row.setdefault("CHANGE_DATE", None)
                        if b["REPORT_CODE"] == "FC140010":
                            # 提取器尚未产出生效日 → 显式补 None 占位: 否则 INSERT 列表缺
                            # EFFECT_DATE, ODKU 别名 new.EFFECT_DATE 无法解析(实证 1054)
                            row.setdefault("EFFECT_DATE", None)
                        if table is t_event_dividend:  # UK 列, DDL 默认 'ANNOUNCE', 显式提供
                            row["SOURCE_TYPE"] = "ANNOUNCE"
                        col = _SENTINEL.get(table)
                        if col and row.get(col) in (None, ""):
                            row[col] = "1000-01-01"  # 未解析到日期的占位(DDL约定)
                        insert_rows(c, table, [row], _UPDATES[table])
            except Exception as e:  # noqa: BLE001 — 毒公告: 本公告事务已回滚, 窗口继续
                failed.append((b["udid"], str(e)[:200]))
                log.exception("announcement %s parse failed, skipped", b["udid"])
                continue
            n += len(events)
    except Exception as e:  # noqa: BLE001 — 循环外整体灾难(如库连接彻底中断), 置 FAILED
        status, error = "FAILED", str(e)[:1000]
        log.exception("events parse aborted")
    return {"status": status, "error": error, "announcements": len(rows), "events": n,
            "failed": failed}
