"""天天基金网解析纯函数测试: fixtures 为真站实测冻结样本(2026-12-20), 无网络。"""
import datetime as dt
import pathlib
from decimal import Decimal

import pytest

from funddm.em.parsers import (decode_body, extract_array, map_div_row, map_nav_row,
                               parse_div_body, parse_date, parse_nav_body,
                               parse_split_body, map_split_row)

FIX = pathlib.Path(__file__).parent / "fixtures"
NAV_BYTES = (FIX / "em_nav_sample.txt").read_bytes()
DIV_BYTES = (FIX / "em_div_sample.txt").read_bytes()


def test_decode_body_utf8():
    # 冻结样本中无"基金"字样(货币基金名单), 用样本内真实中文名验证 utf-8 中文完好
    assert "汇添富汇鑫货币B" in decode_body(NAV_BYTES)
    assert "暂停申购" in decode_body(NAV_BYTES)


def test_extract_array_skips_strings_with_brackets():
    text = 'var db={x:"a[b]c",datas:[["1","f[g]"]],record:"1"}'
    assert extract_array(text, "datas") == '[["1","f[g]"]]'


def test_extract_array_missing_anchor_raises():
    with pytest.raises(ValueError):
        extract_array("no anchor here", "datas")


def test_parse_nav_body_envelope():
    out = parse_nav_body(NAV_BYTES)
    assert out["record"] == 26294
    assert out["pages"] == 8765
    assert out["showday"] == ["2026-12-18", "2026-12-17"]
    assert len(out["rows"]) == 3
    assert len(out["rows"][0]) >= 11


def test_parse_nav_body_narrow_row_raises():
    with pytest.raises(ValueError):
        parse_nav_body(b'var db={datas:[["007869","a","b"]],record:"1",pages:"1",'
                       b'showday:["2026-12-18","2026-12-17"]}')


def test_parse_div_body():
    out = parse_div_body(DIV_BYTES)
    assert out["total_pages"] == 67
    assert out["per_page"] == 100
    assert out["cur_page"] == 1
    assert len(out["rows"]) == 100
    assert len(out["rows"][0]) >= 7


def test_parse_div_body_without_jjfh_data_is_zero_rows():
    out = parse_div_body(b"var pageinfo = [5, 100, 3];")
    assert out["rows"] == []
    assert out["total_pages"] == 5 and out["cur_page"] == 3


def test_parse_div_body_invalid_raises():
    # 非法参数实测响应(var r = [];)——参数/改版信号, 不许静默当空
    with pytest.raises(ValueError):
        parse_div_body(b"var r = [];")


def test_parse_div_body_narrow_row_raises():
    with pytest.raises(ValueError):
        parse_div_body(b'var pageinfo = [1, 100, 1]; var jjfh_data=[["159919","n","2026-12-25"]];')


def test_parse_date():
    assert parse_date("2026-12-28") == dt.date(2026, 12, 28)
    assert parse_date("") is None
    assert parse_date(None) is None


def test_map_nav_row():
    row = ["007869", "汇添富汇鑫货币B", "HTFHXHBB", "113.7052", "113.7052", "113.7015",
           "113.7015", "0.0037", "0.00", "暂停申购", "开放赎回", "", "4", "0", "1",
           "", "0", "0.00%", "", "", ""]
    r = map_nav_row(row, ["2026-12-18", "2026-12-17"], dt.date(2026, 12, 20))
    assert r["FUND_CODE"] == "007869"
    assert r["FUND_NAME"] == "汇添富汇鑫货币B"
    assert r["UNIT_NAV"] == Decimal("113.7052")
    assert r["ACC_NAV"] == Decimal("113.7052")
    assert r["PRE_UNIT_NAV"] == Decimal("113.7015")
    assert r["PRE_ACC_NAV"] == Decimal("113.7015")
    assert r["SUBS_STATUS"] == "暂停申购"
    assert r["REDEEM_STATUS"] == "开放赎回"
    assert r["VAL_DATE"] == dt.date(2026, 12, 18)
    assert r["PULL_DATE"] == dt.date(2026, 12, 20)
    # 用户指定: 日增长值/日增长率(data[7]/data[8])不入库
    assert "NAV_CHANGE" not in r and "NAV_CHANGE_PCT" not in r


def test_map_nav_row_blank_to_none():
    row = ["ZZ0001", "", "", "", "", "", "", "", "", "", ""] + [""] * 10
    r = map_nav_row(row, ["2026-12-18", ""], dt.date(2026, 12, 20))
    assert r["FUND_NAME"] is None
    assert r["UNIT_NAV"] is None and r["ACC_NAV"] is None
    assert r["PRE_UNIT_NAV"] is None and r["PRE_ACC_NAV"] is None
    assert r["SUBS_STATUS"] is None and r["REDEEM_STATUS"] is None


def test_map_div_row():
    row = ["159919", "沪深300ETF嘉实", "2026-12-25", "2026-12-28", "0.051", "2026-12-29", ""]
    r = map_div_row(row, 2026)
    assert r["FUND_CODE"] == "159919"
    assert r["RECORD_DATE"] == dt.date(2026, 12, 25)
    assert r["EX_DATE"] == dt.date(2026, 12, 28)
    assert r["PER_UNIT_DIV"] == Decimal("0.051")
    assert r["PAY_DATE"] == dt.date(2026, 12, 29)
    assert r["SOURCE_YEAR"] == 2026


def test_map_div_row_blank_dates_and_amount():
    row = ["ZZ0001", "", "", "2026-12-28", "", "", ""]
    r = map_div_row(row, None)
    assert r["RECORD_DATE"] is None and r["PAY_DATE"] is None
    assert r["PER_UNIT_DIV"] is None and r["SOURCE_YEAR"] is None


def test_map_div_row_blank_ex_date_raises():
    # EX_DATE 是 UK 支柱, 源恒有值; 空值必须炸页不静默
    with pytest.raises(ValueError):
        map_div_row(["ZZ0001", "n", "2026-12-25", "", "0.051", "", ""], 2026)


# ---- dt=9 拆分/份额折算解析(2026-12-21 实测样本冻结) ----

SPLIT_BYTES = (FIX / "em_split_sample.txt").read_bytes()


def test_parse_split_body():
    out = parse_split_body(SPLIT_BYTES)
    assert out["rows"] and len(out["rows"][0]) == 6
    assert out["total_pages"] >= 1 and out["cur_page"] == 1
    # 真站实测行存在: 000277 博时双月薪债券A 份额折算, 比例暂未披露, 附加位'5'
    assert ["000277", "博时双月薪债券A", "2026-12-03", "份额折算", "暂未披露", "5"] in out["rows"]


def test_parse_split_body_without_jjcf_data_is_zero_rows():
    out = parse_split_body(b"var pageinfo = [5, 100, 3];")
    assert out["rows"] == [] and out["total_pages"] == 5


def test_parse_split_body_invalid_raises():
    with pytest.raises(ValueError):
        parse_split_body(b"var r = [];")  # 非法参数实测响应, 不静默当空


def test_parse_split_body_narrow_row_raises():
    body = b'var pageinfo = [1, 100, 1]; var jjcf_data=[["000001","n","2026-01-01"]];'
    with pytest.raises(ValueError):
        parse_split_body(body)


def test_map_split_row():
    # 份额分拆: 数值比例=1份拆N份
    r = map_split_row(["512220", "TMTETF景顺", "2026-11-05", "份额分拆", 3.0, ""], 2026)
    assert r["FUND_CODE"] == "512220"
    assert r["SPLIT_DATE"] == dt.date(2026, 11, 5)
    assert r["SPLIT_TYPE"] == "份额分拆"
    assert r["SPLIT_RATIO"] == Decimal("3.0")
    assert r["EXTRA_TEXT"] is None
    assert r["SOURCE_YEAR"] == 2026


def test_map_split_row_pending_ratio_keeps_extra():
    # 份额折算: 比例暂未披露→None, 附加位'5'原样留痕
    r = map_split_row(["000277", "博时双月薪债券A", "2026-12-03", "份额折算", "暂未披露", "5"], 2026)
    assert r["SPLIT_RATIO"] is None
    assert r["EXTRA_TEXT"] == "5"


def test_map_split_row_blank_date_raises():
    # SPLIT_DATE 是 UK 支柱, 空值必须炸页不静默
    with pytest.raises(ValueError):
        map_split_row(["ZZ0001", "n", "", "份额分拆", 2.0, ""], 2026)
