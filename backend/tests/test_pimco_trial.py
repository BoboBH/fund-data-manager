"""pimco_trial 映射/分组/校验纯函数单测(v2 多市场: HK/US)。

fixture 为 PIMCO fundDetails API 行的最小形态(真实响应字段子集, HK 行含
SOURCE_MARKET 标签——主流程 fetch 后即打上); 网络/建表/入库不入本测试
(E2E 由 scripts/pimco_trial.py 亲自跑)。
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pimco_trial as pt  # noqa: E402


def _row(**kw) -> dict:
    base = {
        "Name": "Income Fund",
        "SOURCE_MARKET": "HK",
        "ISIN": "IE00B8FHF406",
        "Cusip": "G7S049542",
        "Sedol": "BN12JT7",
        "Ticker": "PIGCMIR",
        "Share Class": "M Retail Class",
        "Share Type": "Income II",
        "Share Class Inception Date": "2023-11-30",
        "NAV Currency": "USD",
        "Manager": "Daniel J. Ivascyn, Alfred Murata, Joshua Anderson",
        "Vehicle": "GIS",
        "Categories": [
            {"name": "Asset Class", "values": [{"code": "MTA", "name": "Multi Asset", "values": []}]},
            {"name": "Solution", "values": []},
        ],
        "Hedging Style": "NA",
    }
    base.update(kw)
    return base


def _us_row(**kw) -> dict:
    """US 市场行形态: 无 ISIN/Sedol/Share Type/NAV Currency/Manager(2026-12-19 实证)。"""
    base = {
        "Name": "PIMCO Income Fund",
        "SOURCE_MARKET": "US",
        "ISIN": "",
        "Cusip": "G6924A107",
        "Sedol": "",
        "Ticker": "PIMIX",
        "Share Class": "Institutional Class",
        "Share Type": "",
        "Share Class Inception Date": "1997-05-30",
        "NAV Currency": "",
        "Manager": "",
        "Vehicle": "MF",
        "Categories": [
            {"name": "Asset Class", "values": [{"code": "FI", "name": "Fixed Income", "values": []}]},
        ],
        "Hedging Style": "",
    }
    base.update(kw)
    return base


def test_group_funds_and_fallback_single_fund():
    orphan = _row(Name="", ISIN="IE00SOL01")
    orphan["Share Class"] = "Orphan Class"
    rows = [_row(), _row(ISIN="IE00ZZZ01", Ticker="T1"), orphan,
            _us_row(Ticker="T2")]
    groups = pt.group_funds(rows)
    assert set(groups) == {("HK", "Income Fund"), ("HK", "__single__:IE00SOL01"),
                           ("US", "PIMCO Income Fund")}
    assert len(groups[("HK", "Income Fund")]) == 2
    # 备用规则: Name 缺失 → 该 share 独立成 fund, FULLNAME 回退 Share Class
    assert pt.fund_fullname("", groups[("HK", "__single__:IE00SOL01")]) == "Orphan Class"
    assert pt.fund_fullname("Income Fund", groups[("HK", "Income Fund")]) == "Income Fund"


def test_base_currency_mode_with_usd_tiebreak():
    usd = {"NAV Currency": "USD"}
    assert pt.base_currency([usd, {"NAV Currency": "HKD"}, usd]) == "USD"
    # USD 存在即优先(GIS 记账本币), 即使众数是别的币种 —— 对冲份额实证教训
    assert pt.base_currency([usd, {"NAV Currency": "HKD"}, {"NAV Currency": "HKD"}]) == "USD"
    # 并列无 USD → 字母序
    assert pt.base_currency([{"NAV Currency": "HKD"}, {"NAV Currency": "EUR"}]) == "EUR"
    assert pt.base_currency([{"NAV Currency": "HKD"}]) == "HKD"
    assert pt.base_currency([]) == ""  # US 端无 NAV Currency 源 → 空串, 上层回退 USD


def test_portfolio_managers_union_first_appearance():
    rows = [_row(), _row(Manager="Alfred Murata, Qi Wang"), _row(Manager="Alfred Murata")]
    assert pt.portfolio_managers(rows) == \
        "Daniel J. Ivascyn、Alfred Murata、Joshua Anderson、Qi Wang"


def test_asset_class_from_categories():
    assert pt.asset_class(_row()) == "Multi Asset"
    assert pt.asset_class(_us_row()) == "Fixed Income"
    assert pt.asset_class(_row(Categories=[])) == ""


def test_fund_asset_class_modal_deterministic():
    # 多资产策略: 行带多标签, 众数并列时按字母序(顺序无关)
    multi = _us_row(Categories=[
        {"name": "Asset Class", "values": [{"name": n} for n in
         ("Real Asset", "Alternatives", "Multi Asset")]}])
    assert pt.fund_asset_class([multi, multi]) == "Alternatives"  # 并列 → 字母序
    single = [_row()]
    assert pt.fund_asset_class(single) == "Multi Asset"
    assert pt.fund_asset_class([]) == ""
    # 顺序无关
    assert pt.fund_asset_class([multi]) == pt.fund_asset_class([multi])


def test_build_fund_row_hk_gis():
    rows = [_row(ISIN="A"), _row(ISIN="B")]
    rows[1]["NAV Currency"] = "HKD"
    rows[1]["Share Class Inception Date"] = "2020-01-15"
    f = pt.build_fund_row("HK", "Income Fund", rows, "PI001")
    assert f["FULLNAME"] == "Income Fund"
    assert f["SOURCE_MARKET"] == "HK"
    assert f["FUND_TYPE"] == "Multi Asset"
    assert f["DOMICILE"] == "IRL"  # Vehicle=GIS
    assert f["REGION"] == "EU"
    assert f["OPERATION_MODE"] == "OEF"      # 英文枚举(用户指定)
    assert f["LEGAL_STRUCTURE"] == "UCITS"
    assert f["BASE_CURRENCY"] == "USD"  # USD 存在即优先
    assert f["INCEPT_DATE"] == dt.date(2020, 1, 15)
    assert f["MGMT_CO_NAME"] == pt.MGMT_CO_NAME
    assert f["IS_VALID"] == 1
    assert f["FUND_CODE"] == "PI001"


def test_build_fund_row_us_mf():
    rows = [_us_row(), _us_row(Ticker="PIMIX2")]
    f = pt.build_fund_row("US", "PIMCO Income Fund", rows, "PI099")
    assert f["SOURCE_MARKET"] == "US"
    assert f["FUND_TYPE"] == "Fixed Income"
    assert f["DOMICILE"] == "USA"
    assert f["REGION"] == "US"
    assert f["OPERATION_MODE"] == "OEF"
    assert f["LEGAL_STRUCTURE"] == "CORP"
    assert f["BASE_CURRENCY"] == "USD"  # NAV Currency 无源 → 固定 USD
    assert f["PORTFOLIO_MANAGER"] is None  # Manager 无源 → NULL
    assert f["INCEPT_DATE"] == dt.date(1997, 5, 30)


def test_build_fund_row_vehicle_derivations():
    cases = {"CEF": ("CEF", "USA"), "INT": ("INTERVAL", "USA"),
             "ETF": ("OEF", "USA"), "GIS": ("OEF", "IRL")}
    for veh, (mode, dom) in cases.items():
        f = pt.build_fund_row("HK", "X", [_row(Vehicle=veh)], "PI001")
        assert f["OPERATION_MODE"] == mode, veh
        assert f["DOMICILE"] == dom, veh


def test_dist_policy_mapping():
    assert pt.dist_policy("Accumulation") == "2"
    assert pt.dist_policy("Income") == "1"
    assert pt.dist_policy("Income II") == "1"
    assert pt.dist_policy("Income II Q") == "1"
    assert pt.dist_policy("Income A") == "1"
    assert pt.dist_policy("") == "1"  # US 端无源


def test_map_shareclass_row_fields():
    c = pt.map_shareclass_row(_row(), fund_id=7, sec_id=90000001, market="HK")
    assert c["SEC_ID"] == 90000001
    assert c["FUND_ID"] == 7
    assert c["SOURCE_MARKET"] == "HK"
    assert c["ISIN"] == "IE00B8FHF406"
    assert c["CUSIP"] == "G7S049542"
    assert c["SEDOL"] == "BN12JT7"
    assert c["SYMBOL"] == "PIGCMIR"
    assert c["SYMBOL_TYPE"] == "Ticker"
    assert c["CLASS_NAME"] == "M Retail Class"
    assert c["CLASS_TYPE"] == "Income II"
    assert c["ISSUE_DATE"] == dt.date(2023, 11, 30)
    assert c["DIST_POLICY"] == "1"
    assert c["PURCHASE_STATUS"] == 1 and c["REDEEM_STATUS"] == 1


def test_map_shareclass_row_us_no_source_fields():
    c = pt.map_shareclass_row(_us_row(), fund_id=8, sec_id=90000315, market="US")
    assert c["SOURCE_MARKET"] == "US"
    assert c["ISIN"] is None            # US 无源
    assert c["SEDOL"] is None
    assert c["CLASS_TYPE"] is None      # Share Type 无源
    assert c["DIST_POLICY"] == "1"      # 无源默认分配
    assert c["CUSIP"] == "G6924A107"
    assert c["SYMBOL"] == "PIMIX"
    assert c["ISSUE_DATE"] == dt.date(1997, 5, 30)


def test_make_fund_codes_sorted_deterministic():
    c = pt.make_fund_codes([("HK", "B Fund"), ("HK", "A Fund"), ("US", "Z Fund")])
    assert c == {("HK", "A Fund"): "PI001", ("HK", "B Fund"): "PI002",
                 ("US", "Z Fund"): "PI003"}
    assert pt.make_fund_codes([("US", "Z Fund"), ("HK", "A Fund"), ("HK", "B Fund")]) == c


def test_assign_sec_ids_deterministic():
    pairs = [("HK", "Income Fund", "IE00B"), ("HK", "Income Fund", "IE00A"),
             ("US", "PIMCO Income Fund", "G6924A107")]
    m1 = pt.assign_sec_ids(pairs)
    m2 = pt.assign_sec_ids(list(reversed(pairs)))
    assert m1 == m2  # 排序后分配, 与输入序无关
    assert m1 == {("HK", "IE00A"): 90000001, ("HK", "IE00B"): 90000002,
                  ("US", "G6924A107"): 90000003}


def test_parse_benchmark_from_fact_sheet():
    # 真实样本: 2026-12-19 Income Fund E USD ACC fact sheet 提取文本
    text = ("About the Benchmark\n"
            "Bloomberg U.S. Aggregate Index represents securities that are SEC-registered, \n"
            "taxable, and dollar denominated. The index covers the U.S. investment grade \n"
            "fixed income universe.")
    assert pt.parse_benchmark(text) == "Bloomberg U.S. Aggregate Index"
    # 名称跨行
    text2 = ("About the Benchmark\n"
             "Bloomberg Global Credit\n Hedged USD Index is comprised of global bonds.")
    assert pt.parse_benchmark(text2) == "Bloomberg Global Credit Hedged USD Index"
    # 段落缺失
    assert pt.parse_benchmark("no such section here") is None
    # 无停用动词 → 取第一句
    text3 = "About the Benchmark\nBloomberg 1-5 Year Index. More text follows."
    assert pt.parse_benchmark(text3) == "Bloomberg 1-5 Year Index."


def test_pick_base_class_prefers_usd_unhedged():
    grp = [_row(ISIN="A", Ticker="T1"),  # USD NA(默认 fixture)
           _row(ISIN="B", Ticker="T2", **{})]
    grp[1]["NAV Currency"] = "EUR"
    grp[1]["Hedging Style"] = "Hedged"
    assert pt.pick_base_class(grp)["ISIN"] == "A"
    # 无 USD 时选非对冲
    grp2 = [{"NAV Currency": "EUR", "Hedging Style": "Hedged", "ISIN": "C"},
            {"NAV Currency": "GBP", "Hedging Style": "Unhedged", "ISIN": "D"}]
    assert pt.pick_base_class(grp2)["ISIN"] == "D"


def test_check_landed_clean_passes():
    rows = [_row(ISIN="A", Cusip="CUSIPA"), _row(ISIN="B", Cusip="CUSIPB"), _us_row()]
    acc = rows[1]
    acc["Share Type"] = "Accumulation"
    funds = [pt.build_fund_row("HK", "Income Fund", rows[:2], "PI001"),
             pt.build_fund_row("US", "PIMCO Income Fund", rows[2:], "PI002")]
    for i, f in enumerate(funds, 1):
        f["FUND_ID"] = i
    classes = [pt.map_shareclass_row(rows[0], fund_id=1, sec_id=90000001, market="HK"),
               pt.map_shareclass_row(rows[1], fund_id=1, sec_id=90000002, market="HK"),
               pt.map_shareclass_row(rows[2], fund_id=2, sec_id=90000003, market="US")]
    assert pt.check_landed(funds, classes, rows) == []


def test_check_landed_catches_violations():
    rows = [_row(ISIN="A", Cusip="CUSIPA"), _row(ISIN="B", Cusip="CUSIPB")]
    acc = rows[1]
    acc["Share Type"] = "Accumulation"
    funds = [pt.build_fund_row("HK", "Income Fund", rows, "PI001")]
    funds[0]["FUND_ID"] = 1
    funds[0]["BASE_CURRENCY"] = "JPY"  # 不在份额币种并集 → 违规
    funds[0]["INCEPT_DATE"] = dt.date(1999, 1, 1)  # ≠ min(ISSUE_DATE) → 违规
    classes = [pt.map_shareclass_row(rows[0], fund_id=1, sec_id=90000001, market="HK"),
               pt.map_shareclass_row(rows[1], fund_id=1, sec_id=90000002, market="HK")]
    classes[0]["DIST_POLICY"] = "2"  # Income II 应 '1' 落成 '2' → 违规
    classes[1]["CUSIP"] = None  # CUSIP 是幂等键必填 → 违规(DIST_POLICY 保持正确)
    v = pt.check_landed(funds, classes, rows)
    assert any("BASE_CURRENCY" in x for x in v)
    assert any("INCEPT_DATE" in x for x in v)
    assert any("CUSIP" in x for x in v)
    assert any("DIST_POLICY" in x for x in v)
