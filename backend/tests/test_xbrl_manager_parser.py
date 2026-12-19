"""XBRL 结构化 HTML 经理变更解析测试: 真实语料 fixture + 合成变体(纯函数, 无 IO)。

fixture manager_change_xbrl_002656.html = 真站归档件(2026-12-19 证据探针实测,
002656 南方创业板ETF联接 增聘公告的 XBRL 实例视图, URL
/xbrl/REPORT/HTML/2026/FC100050/CN_50020000_002656_FC100050_20260001/...,
25192B, HTTP 200)。解析输出按 fixture 原文 pin 死(三列模型):
IN=仇泽民 / OTHER(共同管理)=孙伟 / OUT=None, 变更类型=增聘, 任职日期=2026-10-30。

XBRL 表格结构(实证): 公告基本信息表为 label→value 对(每 <tr class="dd"> 两
<td>, 标签在 td[0], 值在 td[1], '-'=空值); 新任基金经理的相关信息 节另有
新任基金经理姓名+任职日期 行; 其中:管理过公募基金的名称及期间 子表为 4~5 列
明细行(基金主代码/基金名称/任职日期/离任日期), 不得误当 label:value 对。
"""
import pathlib
import re

import pytest

from funddm.eid.xbrl_manager_parser import parse_manager_change_xbrl

FIX = pathlib.Path(__file__).parent / "fixtures"
HTML_002656 = (FIX / "manager_change_xbrl_002656.html").read_text(encoding="utf-8")


def _page(labels: list[tuple[str, str]], section_dates: list[tuple[str, str]] = (),
          detail_rows: bool = False) -> str:
    """按实证结构合成 XBRL 页: labels 为公告基本信息 label:value 对,
    section_dates 为角色信息节(任职日期/离任日期)行, detail_rows 加 4 列
    管理过公募基金明细(验证不被误当 label:value)。"""
    tr = "".join(
        f'<tr class="dd"><td align="left"><p>{k}</p></td>'
        f"<td align=\"left\"><p>\n\t{v}\n</p></td></tr>"
        for k, v in labels)
    tr += "".join(
        f'<tr class="dd"><td align="left"><p>{k}</p></td>'
        f"<td colspan=\"4\" align=\"left\"><p>{v}</p></td></tr>"
        for k, v in section_dates)
    if detail_rows:
        tr += ('<tr class="dd"><td rowspan="3"><p>其中：管理过公募基金的名称及期间</p></td>'
               "<td><p>基金主代码</p></td><td><p>基金名称</p></td>"
               "<td><p>任职日期</p></td><td><p>离任日期</p></td></tr>"
               '<tr class="dd"><td><p>512900</p></td><td><p>某ETF基金</p></td>'
               "<td><p>2026-01-01</p></td><td><p>-</p></td></tr>")
    return ("<html><head><title>XBRL</title></head><body>"
            f'<table class="bb" width="100%"><tbody>{tr}</tbody></table>'
            "</body></html>")


# ============================ 真实语料哨兵(002656) ============================

def test_real_fixture_002656_pinned():
    """真实 XBRL 件(002656 南方创业板ETF联接增聘): 三列模型逐键 pin。"""
    rows = parse_manager_change_xbrl(HTML_002656)
    assert len(rows) == 1
    r = rows[0]
    assert r["IN_MANAGERS"] == "仇泽民"
    assert r["OUT_MANAGERS"] is None
    assert r["OTHER_MANAGERS"] == "孙伟"          # 共同管理本基金的其他基金经理
    assert r["CHANGE_DATE"] == "2026-10-30"
    assert r["CONFIDENCE"] == "HIGH"
    assert "type=增聘" in r["PARSE_NOTE"]
    assert "date=任职日期" in r["PARSE_NOTE"]
    assert "共同管理=孙伟" in r["PARSE_NOTE"]
    assert "in=表式" in r["PARSE_NOTE"]


def test_real_fixture_is_stable_source():
    """fixture 完整性哨兵: 结构化表格与关键锚点仍在(防 fixture 被误改)。"""
    for anchor in ("基金经理变更类型", "新任基金经理姓名", "离任基金经理姓名",
                   "共同管理本基金的其他基金经理姓名", "任职日期", "002656",
                   "仇泽民", "孙伟", "增聘基金经理", "2026-10-30"):
        assert anchor in HTML_002656, f"fixture 缺锚点 {anchor}"
    assert len(re.findall(r"<table", HTML_002656)) == 16


# ============================ 合成变体 ============================

def test_out_layout_with_leave_date():
    """解聘版式: 离任基金经理姓名+离任日期 → OUT 行, 日期取离任日期规则。"""
    html = _page([("基金经理变更类型", "解聘基金经理"),
                  ("离任基金经理姓名", "赵六"),
                  ("新任基金经理姓名", "-")],
                 [("离任基金经理姓名", "赵六"), ("离任日期", "2026-03-01")])
    (r,) = parse_manager_change_xbrl(html)
    assert (r["OUT_MANAGERS"], r["IN_MANAGERS"], r["OTHER_MANAGERS"]) == ("赵六", None, None)
    assert (r["CHANGE_DATE"], r["CONFIDENCE"]) == ("2026-03-01", "HIGH")
    assert "out=表式" in r["PARSE_NOTE"] and "type=解聘" in r["PARSE_NOTE"]
    assert "date=离任日期" in r["PARSE_NOTE"]


def test_multi_manager_and_date_formats():
    """多经理顿号/中文日期归一 ISO: 值单元格 张三、李四 + 任职日期 2026年3月1日。"""
    html = _page([("新任基金经理姓名", "张三、李四")],
                 [("任职日期", "2026年3月1日")])
    (r,) = parse_manager_change_xbrl(html)
    assert (r["IN_MANAGERS"], r["CHANGE_DATE"]) == ("张三、李四", "2026-03-01")


def test_dash_and_empty_values_are_none():
    """'-' 与空白值单元格 = 无值 → None(增聘公告的离任列常见 '-')。"""
    html = _page([("基金经理变更类型", "增聘基金经理"),
                  ("新任基金经理姓名", "-"),
                  ("共同管理本基金的其他基金经理姓名", "   ")])
    assert parse_manager_change_xbrl(html) == []   # 三列全空 → 无经理行


def test_label_variants():
    """标签变体: 新任基金经理(无'姓名')/原任基金经理姓名/其他基金经理姓名 均识别。"""
    html = _page([("基金经理变更类型", "变更基金经理"),
                  ("新任基金经理", "王五"),
                  ("原任基金经理姓名", "赵六"),
                  ("其他基金经理姓名", "钱七")])
    (r,) = parse_manager_change_xbrl(html)
    assert (r["IN_MANAGERS"], r["OUT_MANAGERS"], r["OTHER_MANAGERS"]) == ("王五", "赵六", "钱七")


def test_detail_subtable_rows_not_misparsed():
    """管理过公募基金 4~5 列明细行不得被当 label:value(日期/姓名不被污染)。"""
    html = _page([("基金经理变更类型", "增聘基金经理"),
                  ("新任基金经理姓名", "王五")],
                 [("任职日期", "2026-06-01")], detail_rows=True)
    (r,) = parse_manager_change_xbrl(html)
    assert (r["IN_MANAGERS"], r["CHANGE_DATE"]) == ("王五", "2026-06-01")
    assert "2026-01-01" not in (r["PARSE_NOTE"] or "")


def test_two_segments_both_returned():
    """同页两段变更(两处 基金经理变更类型)→ 两行全部返回(调用方决定落地策略)。"""
    html = _page([("基金经理变更类型", "增聘基金经理"), ("新任基金经理姓名", "张三")],
                 [("任职日期", "2026-06-01")])
    html += _page([("基金经理变更类型", "解聘基金经理"), ("离任基金经理姓名", "赵六")],
                  [("离任日期", "2026-08-01")])
    rows = parse_manager_change_xbrl(html)
    assert [(r["IN_MANAGERS"], r["OUT_MANAGERS"], r["CHANGE_DATE"]) for r in rows] == [
        ("张三", None, "2026-06-01"), (None, "赵六", "2026-08-01")]


def test_effect_date_label_priority():
    """生效日期标签优先于任职日期(与 PDF 解析器日期优先级一致)。"""
    html = _page([("新任基金经理姓名", "王五"), ("生效日期", "2026-07-01")],
                 [("任职日期", "2026-06-01")])
    (r,) = parse_manager_change_xbrl(html)
    assert (r["CHANGE_DATE"], "date=生效日期" in r["PARSE_NOTE"]) == ("2026-07-01", True)


def test_no_manager_labels_returns_empty():
    """无经理标签(其他类型 XBRL/纯净值页)→ 空列表, 调用方回退 PDF 解析。"""
    assert parse_manager_change_xbrl(_page([("基金名称", "某基金")])) == []
    assert parse_manager_change_xbrl("") == []
    assert parse_manager_change_xbrl("<html><body>not xbrl</body></html>") == []
    assert parse_manager_change_xbrl("<table><tr><td><p>新任基金经理姓名</p>"
                                     "<td><p>待人工确认</p></tr></table>") == []


def test_malformed_html_tolerated():
    """坏 HTML(未闭合标签/裸 <td>)不抛异常: 容错解析出能认出的部分或空。"""
    bad = '<table><tbody><tr class="dd"><td><p>新任基金经理姓名<p><td><p>王五'
    rows = parse_manager_change_xbrl(bad)
    assert rows == [] or rows[0]["IN_MANAGERS"] == "王五"


@pytest.mark.parametrize("bad", [None, 123, b"<html/>"])
def test_non_str_input_returns_empty(bad):
    """非 str 输入(防御)→ 空列表不抛异常。"""
    assert parse_manager_change_xbrl(bad) == []
