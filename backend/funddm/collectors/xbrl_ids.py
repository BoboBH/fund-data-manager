"""XBRL 实例 id 通用回填(2026-12-20)。

发现路由(站内 JS+用户样例实证, 对全部公告类型有效):
/fund/disclose/advanced_search_xbrl.do (aoData: reportTypeCode={码} +
startUploadDate/endUploadDate, mData 列序见 _COLS) → 每条公告行含 XBRL 体系
uploadInfoId(九位, 与公告明细 id 不同空间);
/fund/disclose/instance_html_view.do?instanceid=<该id> → 实例 HTML(200)。

按 (FUND_CODE, UPLOAD_DATE) join 回填 eid_bulletin.XBRL_INSTANCE_ID + 重置
对应管线的 DONE 台账(台账驱动重处理, 项目增量规则)。已验证类型: FC130050
分红 / FC100050 经理变更 / FA010070+FA010080 概要 / FC190090 申赎。
"""
from __future__ import annotations

import datetime as dt
import json
import logging

import sqlalchemy as sa

from funddm.eid.endpoints import build_ao

log = logging.getLogger("funddm.xbrl_ids")

_XBRL_SEARCH = "/fund/disclose/advanced_search_xbrl.do"
_COLS = ["fundCode", "classificationCode", "fundId", "organName",
         "reportDesp", "reportSendDate", "uploadInfoId", "uploadDate"]

# 公告码 → {台账类型, 已升级排除谓词}: 回填后重置 DONE 让管线升级为 XBRL 源;
# "已升级排除" = 落地表已是 XBRL 源的公告不再重置(否则每次回填都循环重处理,
# 2026-12-20 实证: Nov 320 行 DONE 被第二轮重置)。TARGET_ID=公告明细id 字符串。
_UPGRADE_EXCLUDE = {
    "FC100050": ("eid_fund_manager_change_ann", "SOURCE_KIND"),
    "FC130050": ("eid_event_dividend", "SOURCE_TYPE"),
    "FC130060": ("eid_event_dividend", "SOURCE_TYPE"),
}
LEDGER_BY_CODE = {
    "FC130050": "dividend_parse",
    "FC130060": "dividend_parse",
    "FC100050": "manager_change_parse",
    "FA010070": "gaiyao_parse",
    "FA010080": "gaiyao_parse",
    "FA010030": "gaiyao_parse",
    "FC190090": "subs_parse",
    "FC190100": "subs_parse",
    "FC190110": "subs_parse",
}


def _exclude_pred(code: str) -> str:
    """已升级排除谓词(无落地标记的类型返回恒假→不排除)。"""
    t = _UPGRADE_EXCLUDE.get(code)
    if not t:
        return "1=0"
    table, col = t
    return (f"TARGET_ID NOT IN (SELECT CAST(ANNOUNCE_DETAIL_ID AS CHAR) "
            f"COLLATE utf8mb4_general_ci FROM {table} WHERE {col}='XBRL')")


def _month_windows(start_date: str, end_date: str):
    d0, d1 = dt.date.fromisoformat(start_date), dt.date.fromisoformat(end_date)
    d = d0
    while d <= d1:
        ws = max(d, dt.date(d.year, d.month, 1)).isoformat()
        we = min(dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1) - dt.timedelta(days=1), d1).isoformat()
        yield ws, we
        d = dt.date.fromisoformat(we) + dt.timedelta(days=1)


def fetch_xbrl_rows(client, report_code: str, start_date: str, end_date: str) -> list[dict]:
    """按窗口查询某公告码的 XBRL 公告行(跨月自动切片+分页)。"""
    out = []
    for ws, we in _month_windows(start_date, end_date):
        total, start = None, 0
        while True:
            extra = {'fundType': '', 'reportTypeCode': report_code, 'reportYear': '',
                     'fundCompanyShortName': '', 'fundCode': '', 'fundShortName': '',
                     'startUploadDate': ws, 'endUploadDate': we}
            params = build_ao(extra, start=start, length=200, icolumns=len(_COLS),
                              mdata_props=_COLS)
            res = client.get(_XBRL_SEARCH, params)
            data = json.loads(res.content.decode("utf-8", errors="replace"))
            total = int(data.get("iTotalDisplayRecords") or 0)
            rows = data.get("aaData") or []
            out.extend(rows)
            start += len(rows)
            if not rows or start >= total:
                break
    return out


def backfill_xbrl_ids(engine, client, report_codes, start_date: str, end_date: str,
                      reset_ledger: bool = True) -> dict:
    """回填 eid_bulletin.XBRL_INSTANCE_ID(按码) 并重置对应管线 DONE 台账。"""
    codes = [report_codes] if isinstance(report_codes, str) else list(report_codes)
    stats = {"xbrl_rows": 0, "matched": 0, "ledger_reset": 0, "unmatched": []}
    with engine.begin() as c:
        for code in codes:
            rows = fetch_xbrl_rows(client, code, start_date, end_date)
            stats["xbrl_rows"] += len(rows)
            for r in rows:
                xid = r.get("uploadInfoId")
                fc, ud = r.get("fundCode"), (r.get("uploadDate") or "")[:10]
                if not xid or not fc or not ud:
                    stats["unmatched"].append({"code": code, "row": r, "why": "缺关键字段"})
                    continue
                res = c.execute(sa.text(
                    "UPDATE eid_bulletin SET XBRL_INSTANCE_ID=:x "
                    "WHERE FUND_CODE=:f AND UPLOAD_DATE=:d AND REPORT_CODE=:c "
                    "AND (XBRL_INSTANCE_ID IS NULL OR XBRL_INSTANCE_ID<>:x)"),
                    {"x": xid, "f": fc, "d": ud, "c": code})
                if res.rowcount:
                    stats["matched"] += res.rowcount
                else:
                    exists = c.execute(sa.text(
                        "SELECT COUNT(*) n FROM eid_bulletin WHERE FUND_CODE=:f "
                        "AND UPLOAD_DATE=:d AND REPORT_CODE=:c"), {"f": fc, "d": ud, "c": code}).scalar()
                    if not exists:
                        stats["unmatched"].append({"code": code, "fundCode": fc,
                                                   "uploadDate": ud, "xid": xid,
                                                   "why": "bulletin 无此公告(索引缺口)"})
        if reset_ledger:
            for code in codes:
                ledger_type = LEDGER_BY_CODE.get(code)
                if not ledger_type:
                    continue
                res = c.execute(sa.text(
                    "DELETE FROM eid_process_log WHERE PROCESS_TYPE=:lt "
                    "AND STATUS='DONE' AND TARGET_ID IN (SELECT CAST(UPLOAD_INFO_DETAIL_ID AS CHAR) "
                    "COLLATE utf8mb4_general_ci FROM eid_bulletin WHERE REPORT_CODE=:c "
                    "AND XBRL_INSTANCE_ID IS NOT NULL AND UPLOAD_DATE BETWEEN :s AND :e) "
                    "AND " + _exclude_pred(code)),
                    {"lt": ledger_type, "c": code, "s": start_date, "e": end_date})
                stats["ledger_reset"] += res.rowcount
    log.info("xbrl id backfill %s %s~%s: %s", codes, start_date, end_date, stats)
    return stats
