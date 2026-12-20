"""EID 响应 → 业务行。字段映射依据 2026-12-17 探针实测（设计文档 §2）。

nav_rows_to_db 返回的 funds/registry 按 EID_FUND_ID 首见去重（first-wins，
探针行序为 master 份额在前，保留无份额后缀的名称/代码）；nav 行不去重
（每份额类一行，唯一键含 CLASS_CODE）。
"""
from __future__ import annotations

def _num(v):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

def _s(v):
    return None if v in (None, "") else str(v)

def parse_nav_page(payload: dict) -> tuple[int, list[dict]]:
    return int(payload.get("iTotalDisplayRecords") or 0), payload.get("aaData") or []

_NAV_VALUE_FIELDS = ("SHARE_NAV", "TOTAL_NAV", "ASSET_NAV",
                     "GAIN_PER", "GAIN_PER_WAN", "SEVEN_DAY_YIELD")


def nav_rows_to_db(rows: list[dict], source_batch_id: str, fetch_id: int):
    """返回 (nav_rows, fund_rows, registry_rows)。

    全 NULL 占位行在写入前过滤(2026-12-20 用户规则+实证): EID 每日披露按基金
    类别分页, 同一份额会在"汇总类(2030-1030)"与所属类别各出现一次, 汇总行
    ~72% 六个值字段全空(~1.0 万行/日)——零信息不入库; 磁盘 raw 原样件仍保留
    全量可追溯。货币基金行(SHARE_NAV NULL 但有万份收益/七日年化)不受影响。
    """
    nav, funds, registry = [], [], []
    seen_funds: set = set()
    for r in rows:
        fund = r.get("fund") or {}
        fid = _s(fund.get("idStr")) or _s(r.get("fundidStr"))
        code = _s(r.get("code"))
        if not fid or not code or not _s(r.get("valuationDate")):
            continue
        cls = (r.get("classification") or {}).get("code") or "-"
        # 宇宙注册必须先于占位行过滤: 占位行的基金同样真实存在, 首见(无后缀 master
        # 份额)命名不受行是否带值影响
        if fid not in seen_funds:  # first-wins：保留 master 份额的无后缀名称/代码
            seen_funds.add(fid)
            funds.append({"EID_FUND_ID": fid, "FUND_CODE": code, "SHORT_NAME": _s(r.get("shortName")),
                          "INFO_STATUS": "SKELETON"})
            registry.append({"EID_FUND_ID": fid, "FUND_CODE": code, "FUND_NAME": _s(r.get("shortName")),
                             "SOURCE_DOMAIN": "nav_snapshot", "SOURCE_BATCH_ID": source_batch_id,
                             "TRACK_FLAG": 1})
        row = {
            "EID_FUND_ID": fid, "FUND_CODE": code, "CLASS_CODE": cls,
            "VALUATION_DATE": _s(r.get("valuationDate")),
            "SHARE_NAV": _num(r.get("shareNetValue")),
            "TOTAL_NAV": _num(r.get("totalNetValue")),
            "ASSET_NAV": _num(r.get("assetNetValue")),
            "GAIN_PER": _num(r.get("gainPer")),
            "GAIN_PER_WAN": _num(r.get("gainPerWan")),
            "SEVEN_DAY_YIELD": _num(r.get("yearSevenDayYieldRate")),
            "UPLOAD_DATE": _s(r.get("uploadDate")), "FETCH_ID": fetch_id,
        }
        if not any(row[k] is not None for k in _NAV_VALUE_FIELDS):
            continue  # 全NULL占位行: 零信息不入库
        nav.append(row)
    return nav, funds, registry

def parse_bulletin_page(payload: dict) -> tuple[int, list[dict]]:
    return int(payload.get("iTotalDisplayRecords") or 0), payload.get("aaData") or []

def bulletin_row_to_db(r: dict, fetch_id: int) -> dict:
    return {
        "UPLOAD_INFO_DETAIL_ID": int(r["uploadInfoDetailId"]),
        "UPLOAD_INFO_ID": int(r["uploadInfoId"]) if r.get("uploadInfoId") not in (None, "") else None,
        "XBRL_INSTANCE_ID": int(r["idStr"]) if r.get("idStr") not in (None, "") else None,
        "FUND_ID": _s(r.get("fundId")), "FUND_CODE": _s(r.get("fundCode")),
        "FUND_SHORT_NAME": _s(r.get("fundShortName")), "ORGAN_NAME": _s(r.get("organName")),
        "REPORT_CODE": _s(r.get("reportCode")) or "", "REPORT_NAME": _s(r.get("reportName")) or "",
        "REPORT_DESC": _s(r.get("reportDespNew") or r.get("reportDesp")),
        "REPORT_YEAR": _s(r.get("reportYear")),
        "UPLOAD_DATE": _s(r.get("uploadDate")), "REPORT_SEND_DATE": _s(r.get("reportSendDate")),
        "TABLE_NAME": _s(r.get("tableName")), "CORRECTIONS_NUM": int(r.get("correctionsNum") or 0),
        "FETCH_ID": fetch_id,
    }

def extract_report_codes(dict_payload: dict) -> list[str]:
    """叶子类型码 = 长度 8 的代码（如 FB030030；父级 FA/FB010 长度 2/5）。"""
    out = []
    for item in dict_payload.get("reportTypeList") or []:
        for code in item:
            if len(code) == 8:
                out.append(code)
    return out
