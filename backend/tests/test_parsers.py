import json, pathlib
from funddm.eid.parsers import (parse_nav_page, nav_rows_to_db,
                                parse_bulletin_page, bulletin_row_to_db, extract_report_codes)

FIX = pathlib.Path(__file__).parent / "fixtures"

def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))

def test_parse_nav_page_from_probe():
    payload = load("daily_nav.json")
    total, rows = parse_nav_page(payload)
    assert total == 36481 and len(rows) == 20

def test_nav_rows_to_db_shape():
    _, rows = parse_nav_page(load("daily_nav.json"))
    nav, funds, registry = nav_rows_to_db(rows, source_batch_id="B1", fetch_id=1)
    r0 = nav[0]
    assert {"EID_FUND_ID","FUND_CODE","CLASS_CODE","VALUATION_DATE","SHARE_NAV","TOTAL_NAV",
            "ASSET_NAV","GAIN_PER","GAIN_PER_WAN","SEVEN_DAY_YIELD","UPLOAD_DATE","FETCH_ID"} <= set(r0)
    assert r0["CLASS_CODE"]  # 来自 classification.code，非空
    assert r0["FETCH_ID"] == 1
    fields = ("SHARE_NAV", "TOTAL_NAV", "ASSET_NAV", "GAIN_PER", "GAIN_PER_WAN", "SEVEN_DAY_YIELD")
    assert all(any(r[k] is not None for k in fields) for r in nav)  # 全NULL占位行已过滤(12-20 规则)
    f0 = funds[0]
    assert f0["INFO_STATUS"] == "SKELETON" and f0["FUND_CODE"]
    assert registry[0]["SOURCE_DOMAIN"] == "nav_snapshot" and registry[0]["SOURCE_BATCH_ID"] == "B1"

def test_nav_rows_filter_all_null():
    """全NULL占位行写入前过滤(12-20 实证: EID 类别分页结构 ~1.0 万行/日空行);
    仅七日年化/万份收益有值的货币基金行保留; funds/registry 宇宙引导不受影响。"""
    rows = [
        {"fund": {"idStr": "991001", "shortName": "占位行"}, "code": "ZZ0001",
         "classification": {"code": "2030-1030"}, "valuationDate": "2026-12-18",
         "shareNetValue": "", "totalNetValue": "", "assetNetValue": "",
         "gainPer": "", "gainPerWan": "", "yearSevenDayYieldRate": "",
         "uploadDate": "2026-12-18"},
        {"fund": {"idStr": "991002", "shortName": "货基"}, "code": "ZZ0002",
         "classification": {"code": "2030-1050"}, "valuationDate": "2026-12-18",
         "shareNetValue": "", "totalNetValue": "", "assetNetValue": "",
         "gainPer": "", "gainPerWan": 0.9, "yearSevenDayYieldRate": 1.85,
         "uploadDate": "2026-12-18"},
        {"fund": {"idStr": "991003", "shortName": "股基"}, "code": "ZZ0003",
         "classification": {"code": "2030-1010"}, "valuationDate": "2026-12-18",
         "shareNetValue": 1.23, "totalNetValue": 1.45, "assetNetValue": "",
         "gainPer": 0.5, "gainPerWan": "", "yearSevenDayYieldRate": "",
         "uploadDate": "2026-12-18"},
    ]
    nav, funds, _ = nav_rows_to_db(rows, source_batch_id="B2", fetch_id=1)
    assert [r["FUND_CODE"] for r in nav] == ["ZZ0002", "ZZ0003"]  # 全NULL行剔除; 货基行保留
    assert len(funds) == 3  # 宇宙引导照常(占位行基金仍注册)

def test_nav_dedupes_fund_rows():
    """funds/registry 按 EID_FUND_ID 首见去重；nav 行不去重。"""
    _, rows = parse_nav_page(load("daily_nav.json"))
    nav, funds, registry = nav_rows_to_db(rows, source_batch_id="B1", fetch_id=1)
    assert len(funds) == len({f["EID_FUND_ID"] for f in funds})
    assert len(registry) == len({r["EID_FUND_ID"] for r in registry})
    f88 = next(f for f in funds if f["EID_FUND_ID"] == "88")
    assert f88["FUND_CODE"] == "050004"  # 首见=master 份额（后见 016751 为 C 类，不覆盖）
    assert f88["SHORT_NAME"] == "博时精选混合"  # 无份额后缀名称

def test_bulletin_xbrl_id_int_coercion():
    row = {"uploadInfoDetailId": 999, "idStr": "12345"}  # idStr 为字符串
    db = bulletin_row_to_db(row, fetch_id=1)
    assert db["XBRL_INSTANCE_ID"] == 12345 and isinstance(db["XBRL_INSTANCE_ID"], int)

def test_parse_bulletin_page_from_probe():
    payload = load("affiche_q3.json")
    total, rows = parse_bulletin_page(payload)
    assert total == 12999 and len(rows) == 20
    db = bulletin_row_to_db(rows[0], fetch_id=9)
    assert db["UPLOAD_INFO_DETAIL_ID"] == 1428975
    assert db["REPORT_CODE"] == "FB030030" and db["TABLE_NAME"] == "PDF"
    assert db["UPLOAD_DATE"] == "2025-10-30" and db["CORRECTIONS_NUM"] == 0
    assert db["XBRL_INSTANCE_ID"] is None  # PDF 行无 idStr

def test_extract_report_codes_leaf_only():
    codes = extract_report_codes(load("search_dict.json"))
    assert "FB030030" in codes and "FB030" not in codes and "FB" not in codes
    assert len(codes) > 80  # 实测探针样本含 84 个叶子类型码（8 位，如 FB030030）
