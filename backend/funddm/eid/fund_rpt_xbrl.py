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
             asset_type: 股票(前十/QDII持仓)/债券(前五+ABS) — 应收/其他资产
             构成不入表(2026-12-24 用户指定)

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
    ("过去两年", "2Y"), ("过去三年", "3Y"), ("过去五年", "5Y"),
    ("过去七年", "7Y"), ("过去十年", "10Y"), ("自基金合同生效", "INCE"),
]
_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _fin_label(h: str) -> str | None:
    """fin 表头单元格 → 类别标签; None=标题性单元格(跳过); ''=主基金/期间占位。"""
    label = re.sub(r"\d{4}-\d{2}-\d{2}\s*(?:-|至|~)\s*\d{4}-\d{2}-\d{2}", "", h)
    label = re.sub(r"\d{4}-\d{2}-\d{2}", "", label)
    label = re.sub(r"\d{4}年\d{1,2}月\d{1,2}日", "", label)
    label = label.replace("(元)", "").replace("（元）", "")
    label = re.sub(r"\s+", " ", label).strip(" -　（）()")
    if not label or any(t in label for t in
                        ("主要财务指标", "数据和指标", "净值表现", "单位")):
        return None
    label = label.replace("报告期", "").strip(" -　（）()至末")
    if not label or label == "主基金":
        return ""
    return label[:20]


def _fin_header(row: list[str]) -> list[tuple[int, str]]:
    """fin 表头候选行 → [(列序, 类别)]。四版式归一:
    季报多类 ['主要财务指标','主基金(元)','..A(元) 期间..'] (项目列, 列序=格序);
    季报单类 ['主要财务指标','报告期(..)'] (值列=1 → 基金级'');
    中/年报类别标题 ['基金名','基金名A','基金名C'] (无项目列, 列序=格序+1;
    年报多年份组只留首组 = period_end 年, 组序即最近年在前, 2026-12-23 实证)。"""
    if len(row) < 2 or not row[0]:
        return []
    off = 1 if (row[1].startswith(row[0]) and row[1] != row[0]) else 0
    out: list[tuple[int, str]] = []
    for j, h in enumerate(row):
        if off == 0:
            if j == 0:
                continue                      # 项目表头格
            lab = _fin_label(h)
            if lab is None:
                continue
            if re.fullmatch(r"\d{4}年", lab):
                # 年报单类版式: 年份列即年份组 → 首列(最近年=period_end年)=基金级'',
                # 其余年份列为往年组, 弃(列序与首组同构, 保留会串期)
                if any(c == "" for _, c in out):
                    continue
                lab = ""
        else:
            if j == 0:
                out.append((1, ""))           # 基金名格 = 主列('')
                continue
            if not h.startswith(row[0]) or h == row[0]:
                break                         # 第二年份组基金名格 → 只留首组
            lab = (h[len(row[0]):].replace("(元)", "")
                   .replace("（元）", "").strip(" -　")) or ""
        out.append((j + off, lab))
    return out


def _fin_key(name: str) -> str | None:
    """fin 项目行首格 → metric 字段; 非项目行(注释/其他表) → None。"""
    if len(name) > 16:
        return None                           # 注释长行(数字列恰为真值, 必须排除)
    if "已实现收益" in name:
        return "profit_realized"
    if "加权平均基金份额本期利润" in name:
        return "avg_profit_per_share"
    if "本期利润" in name:
        return "profit_period"
    if "期末基金资产净值" in name:
        return "tna_class"
    if "期末基金份额净值" in name:
        return "nav_end"
    return None


def _pct(v):
    """占比列护栏: 缺失/错位(>200% 即为金额串位) → None。"""
    if v is None or abs(v) > 200:
        return None
    return v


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
    # 份额变动捕获仅限季报页: 中/年报份额表为逐类别分块+期间列版式, 列位不对齐,
    # 按表头映射取值必错位(000032 HY A/C 值同串实证) → 宁缺毋错
    is_quarter = str(statement["rpt_type"]).startswith("Q")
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
    sub_names: list[str] = []   # 产品概况"下属N级基金的基金简称"行
    sub_codes: list[str] = []   # "下属N级基金的交易代码"行(与简称列位对齐)
    mat_kind = None             # 货基期限表变体: 'mat'=剩余期限 / 'smd'=剩余存续期
    fund_level: dict = {}       # 主基金级字段(持有人结构/货基特色/TA/TNA) → '' 行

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
        # 财务报表附注大表(未分配利润/净资产变动表等)含"本期利润"等项目行,
        # 若 fin 节未关会串值 → 强制关节
        if section == "fin" and any(t in joined for t in
                                    ("未分配利润", "净资产变动表", "实收基金")):
            section = None
        # 大类资产表后紧跟的独立表(债券回购融资情况等) 3 列行会踩 asset 分发的
        # 占比列 → 显式关 asset 节(288101 FY/HY IndexError 实证)
        if section == "asset" and "回购融资" in joined:
            section = None
        # QDII 权益持仓后的「本期累计买入/卖出」表同为公司名版式, 不关会把
        # 买卖金额当期末市值(486001 FY 实证); 附注区的停牌/回购抵押券/流通受限
        # 表头含'股票名称'/'债券代码'锚词, 不关会被误捕且列错位(000032 FY
        # NAME=回购到期日 117 行污染实证)
        if section == "holding" and any(t in joined for t in
                ("累计买入", "累计卖出", "停牌日期", "回购到期日",
                 "流通受限部分的公允价值")):
            section = None
        if any(t in joined for t in ("主要财务指标", "数据和指标")) \
                and "本期已实现收益" not in joined:
            section = "fin"
            cols = _fin_header(row)
            if cols:
                fin_cols = cols
            continue
        if section == "fin" and len(row) >= 2 and row[0] and row[1] != row[0] \
                and row[1].startswith(row[0]):
            # 中/年报类别标题行(基金名/基金名A/基金名C) → 重设列映射
            fin_cols = _fin_header(row)
            continue
        if "占基金总资产" in joined and "序号" in joined:
            section = "asset"
            continue
        # 年报/中报持有人结构表: [份额级别|户数|户均|机构份额|机构占比|个人份额|个人占比]
        # 只取合计行=主基金级(000032 FY 实证 7 列; 级别行不入表——份额类别细分暂不建模)
        if len(row) <= 2 and "持有人户数及持有人结构" in joined:
            section = "holder"
            continue
        if section == "holder" and row[0] == "合计" and len(row) >= 7:
            fund_level["holder_count"] = _num(row[1])
            fund_level["inst_pct"] = _pct(_num(row[4]))
            fund_level["retail_pct"] = _pct(_num(row[6]))
            section = None
            continue
        # 货基特色: 平均剩余期限/存续期基本情况表(2格键值行, 288101 实证)与
        # 影子定价偏离度表(2格键值行) → 主基金级字段
        if len(row) <= 2 and "平均剩余期限基本情况" in joined:
            section, mat_kind = "mat", "mat"
            continue
        if len(row) <= 2 and "平均剩余存续期" in joined and "基本情况" in joined:
            section, mat_kind = "mat", "smd"
            continue
        if section == "mat" and len(row) == 2 and mat_kind in ("mat", "smd"):
            pre = "smd" if mat_kind == "smd" else "mat"
            txt, v = row[0], _num(row[1])
            if v is not None:
                if "报告期末" in txt:
                    fund_level[f"{pre}_end"] = v
                elif "最高值" in txt:
                    fund_level[f"{pre}_max"] = v
                elif "最低值" in txt:
                    fund_level[f"{pre}_min"] = v
            continue
        if len(row) <= 2 and "影子定价" in joined and "偏离" in joined:
            section = "dev"
            continue
        if section == "dev" and len(row) == 2:
            txt = row[0]
            if "偏离度的最高值" in txt:
                fund_level["dev_high"] = _num(row[1])
            elif "偏离度的最低值" in txt:
                fund_level["dev_low"] = _num(row[1])
            elif "简单平均值" in txt:
                fund_level["dev_avg"] = _num(row[1])
            elif "0.5" in txt and "次数" in txt:
                mm = re.search(r"(\d+)\s*次", row[1])
                fund_level["dev_gt05_count"] = int(mm.group(1)) if mm else None
            continue
        if "行业类别" in joined:
            section, hk = "industry", "港股通" in joined
            continue
        if "债券品种" in joined:
            section = "bondtype"
            continue
        if "基金代码" in joined and "基金名称" in joined and len(row) <= 10:
            # FOF/REITs-ETF 基金持仓表 [序号|基金代码|基金名称|运作方式|份额|
            # 公允|占比(,关联方是/否)] —— 曾靠前置表 stale section 偶然捕获,
            # 流通受限关节修复后断流 → 显式锚定(005215/028272 实证); asset_type
            # 沿用'股票'(场内基金份额, schema 二分类内)
            section, hold_type, hold_rank = "holding", "股票", 0
            continue
        if "股票名称" in joined and not any(t in joined for t in
                ("停牌", "累计买入", "累计卖出", "流通受限")):
            section, hold_type, hold_rank = "holding", "股票", 0
            continue
        if "债券代码" in joined and not any(t in joined for t in
                ("回购到期日", "累计买入", "累计卖出", "流通受限")):
            section, hold_type, hold_rank = "holding", "债券", 0
            continue
        if "公司名称" in joined and "（中文）" in joined:
            # QDII 权益持仓 [序号|英文公司名|中文公司名|ISIN|市场|国家|数量|公允|占比]
            # — A股版式锚('股票名称')抓不到; 锚'公司名称（中文）'避开只有英文列的
            # 买入/卖出表(486001 FY/HY 实证)
            section, hold_type, hold_rank = "holding", "股票", 0
            continue
        if "资产构成" in joined:
            # 存出保证金/应收清算款/应收利息等非债非股资产(用户 2026-12-24 指定
            # 不入持仓表) → 只关节, 不捕行; 标题有'其他资产构成'与年报版
            # '期末其他各项资产构成'两种变体, 用公共词'资产构成'覆盖
            section = None
            continue
        if "份额" in joined and "项目" in row[0] and len(row) > 2:
            # 份额变动表头行(首列='项目'); 数据行(期初/申购/赎回/期末开头)不重置
            section = "share"
            share_cols = [(i, h) for i, h in _mkcol(row)
                          if not re.fullmatch(r"[\d,.\-\s]*", h)]
            continue
        if len(row) >= 2 and row[0] and "下属" in row[0] and "基金简称" in row[0]:
            sub_names = [c for c in row[1:] if c]
            continue
        if len(row) >= 2 and row[0] and "下属" in row[0] and "交易代码" in row[0]:
            sub_codes = [c for c in row[1:] if c]
            continue
        if len(row) <= 2 and row[0] and ("净值增长率" in row[0] or "净值收益率" in row[0]) \
                and "比较基准" in row[0]:
            # 净值表现表标题行(≤2格): 类别后缀式('…收益率的比较中欧远见…A', A股
            # 多类各一行)取后缀为类别; 无后缀(货基/QDII/通用导语) → 基金级('');
            # 含'变动'为累计净值图表节标题, 跳过(不切节)。数据表头行(≥3格含
            # 阶段/①②列)天然被 len 排除
            if "变动" not in joined:
                sm = re.search(r"收益率的比较\s*([一-龥A-Za-z0-9（）]{2,20})$", row[0])
                cur_class = sm.group(1)[:20] if sm else ""
                section = "perf"
            continue

        # ---- 数据行分发 ----
        if section == "fin" and row and row[0]:
            # 项目行: '1.本期已实现收益'(季报编号式)或'本期已实现收益'(中/年报
            # 无编号式); 注释长行(注：1.本期已实现收益指...)由 _fin_key 长度护栏排除
            key = _fin_key(re.sub(r"^\s*\d+\s*[\.、．]\s*", "", row[0]))
            if key is not None:
                for col, label in fin_cols:
                    v = _num(row[col]) if col < len(row) else None
                    if v is None:
                        continue
                    if label and re.fullmatch(r"[\d,.\-\s]*", label):
                        continue  # 纯数字/符号串 = 值碎片(页码/金额残段); 空串=基金级放行
                    m = metric.setdefault(label, {"class_code": label})
                    m[key] = v
                continue
        if section == "asset" and head.isdigit() and len(row) >= 3 \
                and "其中" not in joined:
            if row[1] == "合计":
                fund_level["ta"] = _num(row[2])           # 资产总值合计 → metric.TA
            alloc.append({"asset_class": "1", "item_name": row[1][:100],
                          "amount": _num(row[2]),
                          "pct_asset": _pct(_num(row[3]) if len(row) > 3 else None),
                          "pct_tna": None})
            continue
        if section == "industry" and len(row) >= 3 and head != "A" or (
                section == "industry" and head == "A" and len(row) >= 3):
            if len(row) == 3 and _num(row[1]) is not None:
                # QDII 3列 [行业名, 公允价值, 占净值比] (486001 HY 实证)
                name, amount, pct = head, _num(row[1]), _pct(_num(row[2]))
            elif len(head) == 1 and head.isalpha() and _num(row[1]) is None:
                # 证监会分类码与中文名分列 ['A','农、林、牧、渔业',值,比]
                # → 取中文名(item_name 一律中文行业标识, 2026-12-24 用户指定)
                name, amount = row[1], _num(row[2])
                pct = _pct(_num(row[3]) if len(row) > 3 else None)
            else:
                name = head
                amount = _num(row[2]) if len(row) > 2 else None
                pct = _pct(_num(row[3]) if len(row) > 3 else None)
            if name:
                # 中英双语裁英文('保健 Health Care'→'保健'); 剔标题串/合计
                name = re.split(r"[A-Za-z]", name, maxsplit=1)[0].strip()
            if name and not name.startswith("行业类别") \
                    and not re.fullmatch(r"[\d\s]*", name) \
                    and len(name) <= 16 and name not in ("合计", "总计") \
                    and "投资明细" not in name and "投资组合" not in name:
                alloc.append({"asset_class": "2",
                              "item_name": (("[港股通] " if hk else "") + name)[:100],
                              "amount": amount, "pct_asset": None, "pct_tna": pct})
            continue
        if section == "bondtype" and head.isdigit() and len(row) >= 4 \
                and row[1] and "品种" not in row[1]:
            alloc.append({"asset_class": "4", "item_name": row[1][:100],
                          "amount": _num(row[2]), "pct_asset": None,
                          "pct_tna": _pct(_num(row[3]))})
            continue
        if section == "holding" and head.isdigit() and len(row) >= 3 \
                and row[1] not in ("合计", "总计") \
                and not re.search(r"\d{1,3}(,\d{3})+\.\d{2}$", row[1]):
            # 金额碎片行(嵌套表拍平残段, symbol 格为逗号金额) → 弃
            hold_rank += 1
            # 从右向左收集数值格(跳过'是/否'关联方尾列/文字列): 占比=最右数值,
            # 市值=次右, 数量=再次(存在才填)。兼容: 债券6列/股票9列(QDII)/
            # FOF持有基金8列(尾列是/否)/REITs项目列
            nums = [j for j in range(len(row) - 1, 2, -1) if _num(row[j]) is not None]
            pct = _pct(_num(row[nums[0]])) if nums else None
            mkt = _num(row[nums[1]]) if len(nums) > 1 else None
            qty = _num(row[nums[2]]) if len(nums) > 2 else None
            holding.append({"asset_type": hold_type, "symbol": row[1][:50],
                            "name": row[2][:200], "rank": hold_rank,
                            "quantity": qty, "mkt_value": mkt, "pct_tna": pct})
            continue
        if section == "share" and is_quarter and (
                row[0].startswith(("期初基金份额", "本期申购",
            "本期赎回", "期末基金份额")) or "本期申购" in row[0] or "本期赎回" in row[0]):
            for col, label in share_cols:
                v = _num(row[col]) if col < len(row) else None
                if v is None:
                    continue
                if not label or len(label) < 2 or re.search(
                        r"本期|期间|项目|报告期|可比|合计|\d{4}年", label) \
                        or re.fullmatch(r"[\d,.\-\s]*", label):
                    # 期间占位/标题残片/单字符碎片 ≠ 份额类别(类别标签为全类别名,
                    # 'A'单字符只见于中/年报类别标题式, 其份额表列位不对齐不入)
                    continue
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
                # 同类别×阶段只收首现(货基等无后缀双表 A/B 不可分, 取首表=先披露类别)
                if any(p["class_code"] == cur_class and p["stage"] == stage
                       for p in perf):
                    continue
                nums = [_num(c) for c in row[1:5]] + [None] * 4
                perf.append({"class_code": cur_class, "stage": stage,
                             "nav_ret": nums[0], "nav_std": nums[1],
                             "bench_ret": nums[2], "bench_std": nums[3]})
            continue

    # ---- holding 完全同值行去重: 同一标的在两张披露表(如前十名/受限说明)中
    # 逐字相同 → 只留首现(028272 REITs 双表同值双行实证) ----
    _seen: set = set()
    _dedup = []
    for x in holding:
        key = (x["asset_type"], x["symbol"], x["name"], str(x["quantity"]),
               str(x["mkt_value"]), str(x["pct_tna"]))
        if key not in _seen:
            _seen.add(key)
            _dedup.append(x)
    holding = _dedup

    # ---- alloc 双空行剔除: amount 与 pct_tna 皆空 = 披露'-'的未持有项
    # (贵金属投资/衍生品/无值行业行等), 无分析价值(用户 2026-12-27 指定) ----
    alloc = [a for a in alloc if a.get("amount") is not None
             or a.get("pct_tna") is not None]

    # ---- 主基金级字段合入 '' 行: 持有人结构/货基特色(MAT/SMD/DEV)/TA/TNA;
    # TNA=各类份额期末资产净值合计; 多类基金原无 '' 行, 此处专建(schema 预留
    # CLASS_CODE=''=主基金级合计/年报主基金字段) ----
    tnas = [m["tna_class"] for m in metric.values() if m.get("tna_class") is not None]
    if tnas:
        fund_level["tna"] = sum(tnas)
    if fund_level:
        m0 = metric.setdefault("", {"class_code": ""})
        m0.update({k: v for k, v in fund_level.items() if v is not None})

    # ---- 份额类别→交易代码映射: "下属N级基金"简称/代码成对行按列位对齐,
    # 类别键=完整简称+类别后缀(中/年报 metric 类别为后缀'A'/'C') ----
    class_fund_codes: dict[str, str] = {}
    if sub_names and sub_codes:
        pref = sub_names[0]
        for n in sub_names[1:]:
            while pref and not n.startswith(pref):
                pref = pref[:-1]
        for n, cd in zip(sub_names, sub_codes):
            class_fund_codes[n] = cd
            suf = n[len(pref):].strip()
            if suf:
                class_fund_codes[suf] = cd
    statement["class_fund_codes"] = class_fund_codes

    return {"statement": statement,
            "metric": [dict(sorted(m.items())) for m in metric.values()],
            "perf": perf, "alloc": alloc, "holding": holding}
