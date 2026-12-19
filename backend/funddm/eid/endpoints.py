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
    "company_affiche": "/fund/disclose/fund_compay_affiche.do",
    # 基金在架探测: POST 表单 {'cFundCode': 码, 't': 随机数} → {"fundId": n, "isSuccess": true}
    # / {"isSuccess": false}(不在架, 如 QDII 美元份额)。pipeline 逐基金前置校验用。
    "validate":        "/fund/disclose/validate_fund.do",
}

def build_ao(extra: dict | None = None, start: int = 0, length: int = 200,
             icolumns: int = 5, mdata_props: list[str] | None = None) -> dict:
    """构造 DataTables aoData 参数。

    注意: 净值类端点缺 mDataProp 会被服务端钳制在 ~20 行/页(2026-12-17 实证);
    公告搜索端点不需要。净值调用方须传 mdata_props(逐列字段名, 数量==icolumns)。
    """
    ao = [
        {"name": "sEcho", "value": "1"},
        {"name": "iColumns", "value": str(icolumns)},
        {"name": "sColumns", "value": ""},
        {"name": "iDisplayStart", "value": str(start)},
        {"name": "iDisplayLength", "value": str(length)},
    ]
    for i, v in enumerate(mdata_props or []):
        ao.append({"name": f"mDataProp_{i}", "value": v})
    for k, v in (extra or {}).items():
        ao.append({"name": k, "value": "" if v is None else str(v)})
    return {"aoData": json.dumps(ao, ensure_ascii=False)}
