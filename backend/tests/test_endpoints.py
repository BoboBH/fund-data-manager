import json
from funddm.eid.endpoints import build_ao, ENDPOINTS

def test_build_ao_keys():
    params = build_ao({"reportType": "FB030030", "reportYear": "2025"}, 100, 200)
    ao = json.loads(params["aoData"])
    names = {item["name"] for item in ao}
    assert {"sEcho", "iDisplayStart", "iDisplayLength", "reportType", "reportYear"} <= names
    start = next(i["value"] for i in ao if i["name"] == "iDisplayStart")
    length = next(i["value"] for i in ao if i["name"] == "iDisplayLength")
    assert (start, length) == ("100", "200")

def test_build_ao_mdata_props():
    params = build_ao({}, 0, 300, icolumns=5,
                      mdata_props=["fund1", "fund1", "fund1", "fund1", "valuationDate"])
    ao = json.loads(params["aoData"])
    md = [i["value"] for i in ao if i["name"].startswith("mDataProp_")]
    assert md == ["fund1", "fund1", "fund1", "fund1", "valuationDate"]
    assert not any(i["name"].startswith("mDataProp_")
                   for i in json.loads(build_ao({}, 0, 200)["aoData"]))  # 缺省不发

def test_endpoint_paths():
    assert ENDPOINTS["bulletin_search"] == "/fund/disclose/advanced_search_report.do"
    assert ENDPOINTS["nav_daily"] == "/fund/disclose/publicDailyReportData.json"
    assert ENDPOINTS["nav_more"] == "/fund/disclose/getPublicFundJZInfoMore.do"
    assert ENDPOINTS["dict"] == "/fund/disclose/publicAfficheSearchData.json"
    assert ENDPOINTS["pdf"] == "/fund/disclose/instance_show_pdf_id.do"
    assert ENDPOINTS["xbrl_view"] == "/fund/disclose/instance_html_view.do"
    assert ENDPOINTS["fund_detail"] == "/fund/disclose/fund_detail.do"
    assert ENDPOINTS["company_affiche"] == "/fund/disclose/fund_compay_affiche.do"
    assert ENDPOINTS["validate"] == "/fund/disclose/validate_fund.do"
