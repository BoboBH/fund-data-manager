"""EID 季报 XBRL 实例展示页 HTML 解析器(2026-12-22)。

输入: instance_html_view.do 的 XBRL 实例展示页(基金季报的结构化 HTML, 表格
存在嵌套——bs4 全局行遍历规避正则截断)。
输出: dict 供 eid_fund_rpt_* 五表装数:
  statement: {rpt_type, period_start, period_end, announce_date, title}
  metric:    [{class_code, profit_realized, profit_period, avg_profit_per_share,
              tna_class, nav_end}]                              类别×一行
  perf:      [{class_code, stage, nav_ret, nav_std, bench_ret, bench_std}]
  alloc:     [{asset_class, item_name, amount, pct_asset, pct_tna}]
             asset_class: 1=大类资产/2=行业/4=债券品种
  holding:   [{asset_type, symbol, name, rank, mkt_value, pct_tna}]
             asset_type: 股票(前十)/债券(前五)/应收(其他资产构成)

解析策略: bs4 全局提取 <tr> 行(单元格剥标签), 顺序遍历行列表——按【表头行
锚点】切换当前节(资产组合/行业/债券品种/持仓/份额变动), 按【内容匹配】取
财务指标(类别列)与净值表现(类别分节)。诚实记录: 数值/名称保留披露原文
(逗号金额→Decimal), 缺项为 None。
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

from bs4 import BeautifulSoup

STAGE_MAP = [
    ("过去三个月", "3M"), ("过去六个月", "6M"), ("过去一年", "1Y"),
    ("过去三年", "3Y"), ("过去五年", "5Y"), ("自基金合同生效", "INCE"),
]
_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _num(s: str | None):
    """'-151,599.70'/'0.0045'→Decimal; '--'/'-'/空→None。"""
    if not s:
        return None
    s = s.strip().replace(",", "").replace("%", "")
    if not s or s in ("--", "-", "—"):
        return None
    try:
        return Decimal(s)
    except Exception:  # noqa: BLE001
        return None


def _clean(cell) -> str:
    return re.sub(r"\s+", " ", cell.get_text().replace("&nbsp;", " ")).strip()


def parse_rows(html: str) -> list[list[str]]:
    """HTML → 全文档 <tr> 行列表[单元格文本]（bs4 处理嵌套表格）。"""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for tr in soup.find_all("tr"):
        row = [_clean(c) for c in tr.find_all(["td", "th"])]
        if any(row):
            out.append(row)
    return out


def _rpt_type(period_end, title: str) -> str:
    q = re.search(r"第(\d)季度", title or "")
    if q:
        return f"Q{q.group(1)}"
    if "中期" in (title or ""):
        return "HY"   # 中期报告(半年度)
    if "年度" in (title or ""):
        return "FY"   # 年度报告
    m = _DATE_RE.search(period_end or "")
    if not m:
        return ""
    return {3: "Q1", 6: "Q2", 9: "Q3", 12: "Q4"}.get(int(m.group(2)), "")


def parse_instance(html: str) -> dict | None:
    """XBRL 实例展示页 HTML → 五表结构化 dict; 无法识别返回 None。"""
    rows = parse_rows(html)
    if not rows:
        return None
    flat_all = " ".join(c for row in rows for c in row)

    # ---- 主表: 标题/期末日/公告日 ----
    title = announce = period_end = ""
    # 货币市场基金等品种全称不含"证券投资基金"(2026-12-22 货基实例实证) → 泛化匹配
    m = re.search(r"([^|\n]{10,80}?基金[^|\n]{2,30}?报告)", flat_all)
    if m:
        title = m.group(1).strip()
    m2 = re.search(r"(\d{4}-\d{2}-\d{2})", flat_all)
    if m2:
        announce = m2.group(1)
    m3 = re.search(r"(\d{4}-\d{2}-\d{2})(?=\s*\|?\s*基金管理人)", flat_all)
    if not m3:
        m3 = re.search(r"报告期末[：:]?\s*(\d{4}-\d{2}-\d{2})", flat_all)
    if m3:
        period_end = m3.group(1)
    if not title or not period_end:
        return None

    statement = {
        "rpt_type": _rpt_type(period_end, title),
        "period_start": None,  # 季报正文不披露报告期起始, 装数层按季推导
        "period_end": period_end,
        "announce_date": announce,
        "title": title[:200],
    }

    # ---- 顺序遍历行: 表头锚点切节, 数据行按节分发 ----
    metric: dict[str, dict] = {}
    perf: list[dict] = []
    alloc: list[dict] = []
    holding: list[dict] = []
    section = None
    fin_cols: list[tuple[int, str]] = []
    share_cols: list[tuple[int, str]] = []
    hold_type = None
    hold_rank = 0
    cur_class = "主基金"
    hk = False

    def _mkcol(row: list[str]) -> list[tuple[int, str]]:
        """表头行 → [(列序, 类别标签)]: 跳过首列(项目名), 剔除日期区间与(元)。"""
        out = []
        for i, h in enumerate(row):
            if i == 0 or "主基金" in h or "合计" in h:
                continue
            label = re.sub(r"\d{4}-\d{2}-\d{2}\s*-\s*\d{4}-\d{2}-\d{2}", "", h)
            label = re.sub(r"\d{4}-\d{2}-\d{2}", "", label)
            label = re.sub(r"\s+", " ", label.replace("(元)", "").replace("（元）", "")).strip(" -　")
            if label:
                out.append((i, label[:20]))
        return out

    for row in rows:
        joined = " ".join(row)
        head = row[0] if row else ""

        # ---- 表头/分节行(按优先级) ----
        if "主要财务指标" in joined and "本期已实现收益" not in joined:
            section, fin_cols = "fin", _mkcol(row)
            continue
        if "占基金总资产" in joined and "序号" in joined:
            section = "asset"
            continue
        if "行业类别" in joined:
            section, hk = "industry", "港股通" in joined
            continue
        if "债券品种" in joined:
            section = "bondtype"
            continue
        if "股票名称" in joined:
            section, hold_type, hold_rank = "holding", "股票", 0
            continue
        if "债券代码" in joined:
            section, hold_type, hold_rank = "holding", "债券", 0
            continue
        if "其他资产构成" in joined:
            section, hold_type, hold_rank = "holding", "应收", 0
            continue
        if "份额" in joined and "项目" in row[0] and len(row) > 2:
            # 份额变动表头行(首列='项目'); 数据行(期初/申购/赎回/期末开头)不重置
            section = "share"
            share_cols = [(i, h) for i, h in _mkcol(row)
                          if not re.fullmatch(r"[\d,.\-\s]*", h)]
            continue
        pm = re.search(r"的比较\s*([一-龥A-Za-z0-9]{2,30}?)(?=\s*：|\s|$)", joined)
        if pm and "净值增长率" in joined:
            cur_class = (pm.group(1).strip()[:20]) or "主基金"
            section = "perf"
            continue

        # ---- 数据行分发 ----
        if section == "fin" and row[0] and row[0][:1].isdigit() and any(
                k in row[0] for k in ("收益", "利润", "净值")):
            # 数字编号开头(1.本期已实现收益/2.本期利润/...); 排除"注：2、本期已实现
            # 收益指..."等注释长行(其数字列恰为 None, 会覆盖真值)
            for col, label in fin_cols:
                v = _num(row[col]) if col < len(row) else None
                if v is None:
                    continue
                if re.fullmatch(r"[\d,.\-\s]*", label or ""):
                    continue  # 纯数字/符号串 = 值碎片(页码/金额残段), 非类别标签
                m = metric.setdefault(label, {"class_code": label})
                if "已实现收益" in row[0]:
                    m["profit_realized"] = v
                elif "本期利润" in row[0] and "加权" not in row[0]:
                    m["profit_period"] = v
                elif "加权平均" in row[0]:
                    m["avg_profit_per_share"] = v
                elif "资产净值" in row[0]:
                    m["tna_class"] = v
                elif "份额净值" in row[0]:
                    m["nav_end"] = v
            continue
        if section == "asset" and head.isdigit() and len(row) >= 3 \
                and "其中" not in joined:
            alloc.append({"asset_class": "1", "item_name": row[1][:100],
                          "amount": _num(row[2]), "pct_asset": _num(row[3]),
                          "pct_tna": None})
            continue
        if section == "industry" and len(row) >= 3 and head != "A" or (
                section == "industry" and head == "A" and len(row) >= 4):
            name = head if (len(head) == 1 and head.isalpha()) else head
            amount = _num(row[2]) if len(row) > 2 else None
            pct = _num(row[3]) if len(row) > 3 else None
            if name and not name.startswith("行业类别"):
                alloc.append({"asset_class": "2",
                              "item_name": (("[港股通] " if hk else "") + name)[:100],
                              "amount": amount, "pct_asset": None, "pct_tna": pct})
            continue
        if section == "bondtype" and head.isdigit() and len(row) >= 4 \
                and row[1] and "品种" not in row[1]:
            alloc.append({"asset_class": "4", "item_name": row[1][:100],
                          "amount": _num(row[2]), "pct_asset": None,
                          "pct_tna": _num(row[3])})
            continue
        if section == "holding" and head.isdigit() and len(row) >= 3:
            hold_rank += 1
            if hold_type == "应收":
                holding.append({"asset_type": hold_type, "symbol": "",
                                "name": row[1][:200], "rank": hold_rank,
                                "quantity": None, "mkt_value": _num(row[2]),
                                "pct_tna": None})
            else:
                # 从右锚定数值(列数随品种/面值列变化): 占比=最末, 市值=次末
                pct = _num(row[-1])
                mkt = _num(row[-2]) if len(row) > 2 else None
                if pct is not None and abs(pct) > 1000:
                    pct, mkt = None, None   # 错位护栏: 巨值=列错位, 弃
                holding.append({"asset_type": hold_type, "symbol": row[1][:50],
                                "name": row[2][:200], "rank": hold_rank,
                                "quantity": _num(row[3]) if len(row) > 3 else None,
                                "mkt_value": mkt, "pct_tna": pct})
            continue
        if section == "share" and (row[0].startswith(("期初基金份额", "本期申购",
            "本期赎回", "期末基金份额")) or "本期申购" in row[0] or "本期赎回" in row[0]):
            for col, label in share_cols:
                v = _num(row[col]) if col < len(row) else None
                if v is None:
                    continue
                if re.fullmatch(r"[\d,.\-\s]*", label or ""):
                    continue  # 纯数字/符号串 = 值碎片(页码/金额残段), 非类别标签
                m = metric.setdefault(label, {"class_code": label})
                if "期初" in row[0]:
                    m["shares_begin"] = v
                elif "申购" in row[0]:
                    m["shares_purch"] = v
                elif "赎回" in row[0]:
                    m["shares_redem"] = v
                elif "期末" in row[0]:
                    m["shares_end"] = v
            continue
        if section == "perf" and row[0]:
            stage = None
            for cn, st in STAGE_MAP:
                if head.startswith(cn):
                    stage = st
                    break
            if stage:
                nums = [_num(c) for c in row[1:5]] + [None] * 4
                perf.append({"class_code": cur_class, "stage": stage,
                             "nav_ret": nums[0], "nav_std": nums[1],
                             "bench_ret": nums[2], "bench_std": nums[3]})
            continue

    return {"statement": statement,
            "metric": [dict(sorted(m.items())) for m in metric.values()],
            "perf": perf, "alloc": alloc, "holding": holding}
