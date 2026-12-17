"""EID 端点常量与 DataTables aoData 协议构造。参数与验证依据见设计文档 §2。"""
import json

ENDPOINTS = {
    "dict":            "/fund/disclose/publicAfficheSearchData.json",
    "bulletin_search": "/fund/disclose/advanced_search_report.do",
    "nav_daily":       "/fund/disclose/publicDailyReportData.json",
    "nav_more":        "/fund/disclose/getPublicFundJZInfoMore.do",
    "pdf":             "/fund/disclose/instance_show_pdf_id.do",
    "xbrl_view":       "/fund/disclose/instance_html_view.do",
    "fund_detail":     "/fund/disclose/fund_detail.do",
}

def build_ao(extra: dict | None = None, start: int = 0, length: int = 200,
             icolumns: int = 5) -> dict:
    ao = [
        {"name": "sEcho", "value": "1"},
        {"name": "iColumns", "value": str(icolumns)},
        {"name": "sColumns", "value": ""},
        {"name": "iDisplayStart", "value": str(start)},
        {"name": "iDisplayLength", "value": str(length)},
    ]
    for k, v in (extra or {}).items():
        ao.append({"name": k, "value": "" if v is None else str(v)})
    return {"aoData": json.dumps(ao, ensure_ascii=False)}
