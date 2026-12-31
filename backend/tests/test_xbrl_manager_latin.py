"""拉丁字母基金经理名回归(2026-12-31): 外资系基金以护照拼名披露
(IKEDA KAE / HAN YILING), 原 [一-龥]{2,4} 姓名校验全拒 → IN/OUT 双 NULL。
fixture = 真实归档实例页(增聘025940 / 解聘165511)。"""
import pathlib

from funddm.eid.xbrl_manager_parser import parse_manager_change_xbrl

FIX = pathlib.Path(__file__).parent / "fixtures"


def _t(name):
    return (FIX / name).read_text(encoding="utf-8", errors="replace")


def test_zengpin_latin_in_manager():
    """增聘页: 新任=IKEDA KAE(拉丁) → IN_MANAGERS 命中; 共同管理=俞瑾。"""
    parsed = parse_manager_change_xbrl(_t("23988263.html"))
    assert parsed, "实例页应可解析"
    seg = parsed[0]
    assert seg["IN_MANAGERS"] == "IKEDA KAE", seg
    assert seg["OTHER_MANAGERS"] == "俞瑾"
    assert seg["PARSE_NOTE"].find("type=增聘") >= 0


def test_jiepin_latin_out_manager():
    """解聘页: 离任=HAN YILING(拉丁) → OUT_MANAGERS 命中; 新任列空 → IN None。"""
    parsed = parse_manager_change_xbrl(_t("21520062.html"))
    assert parsed
    seg = parsed[0]
    assert seg["OUT_MANAGERS"] == "HAN YILING", seg
    assert seg["OTHER_MANAGERS"] == "黄稚"
    assert seg["PARSE_NOTE"].find("type=解聘") >= 0


def test_clean_names_latin_and_chinese():
    """_clean_names 直测: 拉丁名/中文名/混合分隔均可; 符号占位 '-' 拒收。"""
    from funddm.eid.manager_change_parser import _clean_names
    assert _clean_names("IKEDA KAE") == ["IKEDA KAE"]
    assert _clean_names("HAN YILING") == ["HAN YILING"]
    assert _clean_names("仇泽民") == ["仇泽民"]
    assert _clean_names("俞瑾、IKEDA KAE") == ["俞瑾", "IKEDA KAE"]
    assert _clean_names("-") == []
    assert _clean_names("基金经理变更") == []  # 黑名单词仍拒
