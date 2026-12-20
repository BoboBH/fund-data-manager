"""分红 XBRL 实例 id 回填(2026-12-20)。

发现路由(用户样例+页面 JS 实证):
1) /fund/disclose/advanced_search_xbrl.do (aoData: reportTypeCode=FC130050 +
   startUploadDate/endUploadDate, mData 列序 fundCode/classificationCode/
   fundId/organName/reportDesp/reportSendDate/uploadInfoId) → 每条 XBRL 分红
   公告行, uploadInfoId 为 **XBRL 体系 id**(九位, 与公告明细 id 不同空间);
2) /fund/disclose/instance_html_view.do?instanceid=<该id> → 分红实例 HTML(200)。

本步骤: 按月切片查询 → 按 (FUND_CODE, UPLOAD_DATE) join 回 eid_bulletin →
回填 XBRL_INSTANCE_ID + 重置 dividend_parse 台账(DONE→删除, 让管线按增量
规则重新处理升级为 XBRL 源); 无匹配的行记 WARN(标题/日期漂移, 人工看)。
"""
from __future__ import annotations

import logging

import sqlalchemy as sa

from funddm.eid.endpoints import build_ao

log = logging.getLogger("funddm.xbrl_div")

_XBRL_SEARCH = "/fund/disclose/advanced_search_xbrl.do"
_COLS = ["fundCode", "classificationCode", "fundId", "organName",
         "reportDesp", "reportSendDate", "uploadInfoId", "uploadDate"]


def _parse_date(s: str):
    return s[:10] if s else None


def fetch_xbrl_dividend_rows(client, start_date: str, end_date: str) -> list[dict]:
    """按窗口查询 XBRL 分红公告行(窗口跨月自动切片)。"""
    import datetime as dt
    d0, d1 = dt.date.fromisoformat(start_date), dt.date.fromisoformat(end_date)
    out = []
    d = d0
    while d <= d1:
        ws = max(d, dt.date(d.year, d.month, 1)).isoformat()
        we = min(dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1) - dt.timedelta(days=1), d1).isoformat()
        total, start = None, 0
        while True:
            extra = {'fundType': '', 'reportTypeCode': 'FC130050', 'reportYear': '',
                     'fundCompanyShortName': '', 'fundCode': '', 'fundShortName': '',
                     'startUploadDate': ws, 'endUploadDate': we}
            params = build_ao(extra, start=start, length=200, icolumns=len(_COLS),
                              mdata_props=_COLS)
            res = client.get(_XBRL_SEARCH, params)
            import json
            data = json.loads(res.content.decode("utf-8", errors="replace"))
            total = int(data.get("iTotalDisplayRecords") or 0)
            rows = data.get("aaData") or []
            out.extend(rows)
            start += len(rows)
            if not rows or start >= total:
                break
        d = (dt.date.fromisoformat(we) + dt.timedelta(days=1))
    return out


def backfill_xbrl_ids(engine, client, start_date: str, end_date: str,
                      reset_ledger: bool = True) -> dict:
    """回填 eid_bulletin.XBRL_INSTANCE_ID 并重置分红台账(窗口内)。"""
    rows = fetch_xbrl_dividend_rows(client, start_date, end_date)
    stats = {"xbrl_rows": len(rows), "matched": 0, "unmatched": [], "ledger_reset": 0}
    with engine.begin() as c:
        for r in rows:
            xid = r.get("uploadInfoId")
            fc, ud = r.get("fundCode"), _parse_date(r.get("uploadDate"))
            if not xid or not fc or not ud:
                stats["unmatched"].append({"row": r, "why": "缺fundCode/uploadDate/uploadInfoId"})
                continue
            res = c.execute(sa.text(
                "UPDATE eid_bulletin SET XBRL_INSTANCE_ID=:x "
                "WHERE FUND_CODE=:f AND UPLOAD_DATE=:d AND REPORT_CODE='FC130050' "
                "AND (XBRL_INSTANCE_ID IS NULL OR XBRL_INSTANCE_ID<>:x)"),
                {"x": xid, "f": fc, "d": ud})
            if res.rowcount:
                stats["matched"] += res.rowcount
            else:
                exists = c.execute(sa.text(
                    "SELECT COUNT(*) n FROM eid_bulletin WHERE FUND_CODE=:f "
                    "AND UPLOAD_DATE=:d AND REPORT_CODE='FC130050'"), {"f": fc, "d": ud}).scalar()
                if not exists:
                    stats["unmatched"].append({"fundCode": fc, "uploadDate": ud,
                                               "xid": xid, "why": "bulletin 无此公告(索引缺口)"})
        if reset_ledger and stats["matched"]:
            # 重置已回填公告的分红台账 → 管线下一轮按增量规则升级为 XBRL 源
            res = c.execute(sa.text(
                "DELETE FROM eid_process_log WHERE PROCESS_TYPE='dividend_parse' "
                "AND STATUS='DONE' AND TARGET_ID IN (SELECT CAST(UPLOAD_INFO_DETAIL_ID AS CHAR) "
                "COLLATE utf8mb4_general_ci FROM eid_bulletin WHERE REPORT_CODE='FC130050' "
                "AND XBRL_INSTANCE_ID IS NOT NULL AND UPLOAD_DATE BETWEEN :s AND :e)"),
                {"s": start_date, "e": end_date})
            stats["ledger_reset"] = res.rowcount
    log.info("xbrl dividend id backfill %s~%s: %s", start_date, end_date, stats)
    return stats
