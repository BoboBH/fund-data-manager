"""分红 XBRL 实例解析器测试: fixture = 真实归档实例页(CN_50310000_016481_FC130050_20260001)。

单例实证背景(2026-12-20): 公告 1476808(兴全恒信债券 016481, 现金分红) PDF 解析
PER_UNIT_AMOUNT=NULL; 用户提供的 XBRL HTML 页面结构化给出分级方案
(A 0.3500 / C 0.3300 元/10份) → 证明 XBRL 优先路线。
"""
import pathlib

from funddm.eid.xbrl_dividend_parser import (looks_like_dividend_xbrl,
                                             parse_dividend_xbrl)

FIX = pathlib.Path(__file__).parent / "fixtures" / "dividend_xbrl_016481.html"


def _text():
    return FIX.read_text(encoding="utf-8", errors="replace")


def test_marker_detection():
    assert looks_like_dividend_xbrl(_text())
    assert not looks_like_dividend_xbrl("<html><body>页面找不到</body></html>")


def test_parse_real_instance():
    parsed = parse_dividend_xbrl(_text())
    assert parsed is not None
    assert parsed["CONFIDENCE"] == "HIGH"
    assert parsed["MAIN_FUND_CODE"] == "016481"
    assert parsed["DIVIDEND_TYPE"] == "CASH"
    assert parsed["RECORD_DATE"] == "2026-01-29"
    assert parsed["EX_DATE"] == "2026-01-29"  # 场内标注混合文本取最后 ISO 日期
    assert parsed["PAY_DATE"] == "2026-01-30"
    assert parsed["BASE_DATE"] == "2026-01-19"
    classes = {c["FUND_CODE"]: c for c in parsed["classes"]}
    # 分级方案 A/C 两类, 元/10份 → 每份 = 值/10 由落地层换算
    assert set(classes) == {"016481", "016482"}
    assert classes["016481"]["PER_10"] == 0.35
    assert classes["016482"]["PER_10"] == 0.33
    assert "兴全恒信债券A" in classes["016481"]["SHORT_NAME"]
    assert "兴全恒信债券C" in classes["016482"]["SHORT_NAME"]


def test_single_class_fund_falls_back_to_main_code():
    """单类基金无'下属分级'三行 → 用 基金主代码 + 单值方案行。"""
    html = """<table>
    <tr><td>基金主代码</td><td>012345</td></tr>
    <tr><td>本次分红方案（单位：人民币元/10份基金份额）</td><td>0.2000</td></tr>
    <tr><td>权益登记日</td><td>2026-03-05</td></tr>
    <tr><td>除息日</td><td>2026-03-06</td></tr>
    <tr><td>现金红利发放日</td><td>2026-03-07</td></tr>
    </table>"""
    parsed = parse_dividend_xbrl(html)
    assert parsed is not None
    assert [c["FUND_CODE"] for c in parsed["classes"]] == ["012345"]
    assert parsed["classes"][0]["PER_10"] == 0.2
    assert parsed["RECORD_DATE"] == "2026-03-05"


def test_unit_distribution_rejected():
    """份额再投资型(份/10份)非现金分红 → None(调用方回退 PDF 解析)。"""
    html = """<table>
    <tr><td>基金主代码</td><td>012345</td></tr>
    <tr><td>本次分红方案（单位：份/10份基金份额）</td><td>0.2000</td></tr>
    </table>"""
    assert parse_dividend_xbrl(html) is None
