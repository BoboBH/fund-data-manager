"""fund_rpt 解析规则单元测试——每个用例注明【场景】与【基金代码】(项目规范 2026-12-25)。

规则更新流程: 改 funddm/eid/fund_rpt_xbrl.py / pipelines/fund_rpt.py 后跑本文件,
绿了才算完成; 真数据验证跑哪只基金由用户指定, 不自动全量重跑。

fixtures = tests/fixtures/fund_rpt/fr_*.html, 全部为真实 EID XBRL 实例展示页归档件
(零外呼)。场景×基金对照:
  fr_166025_q2  中欧远见两年定期开放混合  Q2  季报多类fin(全名类别)/perf后缀类别/股票A股版式
  fr_166025_hy  中欧远见两年定期开放混合  HY  中报类别标题式fin(列序+1)/无后缀perf
  fr_166025_fy  中欧远见两年定期开放混合  FY  年报年份组×类别(取首组)/单类''perf
  fr_110022_q2  易方达消费行业股票        Q2  季报单类fin(报告期→'')/7Y+10Y阶段/单类无下属码
  fr_110022_fy  易方达消费行业股票        FY  年报单类年份列('2025年'→基金级'')
  fr_000032_fy  易方达信用债债券          FY  债券+ABS持仓/回购抵押券关节/其他各项资产构成关节
  fr_000032_q4  易方达信用债债券          Q4  季报三类全名/其他资产构成关节(季报版标题)
  fr_005215_fy  南方全天候策略混合(FOF)   FY  FOF持有基金8列(是/否尾列右扫数值)/五类代码映射
  fr_288101_hy  华夏货币市场基金          HY  货基净值收益率标题/份额gate(中报不捕)/同业存单持仓
  fr_028272_q3  中金中证REITs全收益指数   Q3  REITs项目持仓/金额碎片拒收/积极+指数双行业表
  fr_512690_q3  鹏华中证酒ETF             Q3  ETF单类/7Y阶段/积极+指数双行业表
  fr_486001_fy  工银瑞信中国机会全球配置  FY  QDII权益9列(公司名称中文锚)/GICS双语裁英文/累计买卖关节
  fr_002656_fy  南方创业板ETF联接         FY  五类A/C/E/I/Y代码映射/联接基金股票持仓
"""
from functools import lru_cache
from pathlib import Path

import pytest

from funddm.eid.fund_rpt_xbrl import (_fin_header, _fin_key, _fin_label,
                                      _num, _pct, _rpt_type, parse_instance)
from funddm.pipelines.fund_rpt import _period_start

FX = Path(__file__).parent / "fixtures" / "fund_rpt"


@lru_cache(maxsize=None)
def load(name: str):
    """fixture → parse_instance 结果(每文件只解析一次, 全文件共享)。"""
    return parse_instance((FX / name).read_text(encoding="utf-8", errors="replace"))


# ============================================================================
# 纯函数单元测试(无 fixture)
# ============================================================================

class TestPureHelpers:
    def test_num(self):
        """【场景】金额/净值/占比/占位各形态数值化。"""
        assert _num("-151,599.70") == __import__("decimal").Decimal("-151599.70")
        assert _num("9.21 %") == __import__("decimal").Decimal("9.21")
        assert _num("-") is None and _num("--") is None and _num("") is None
        assert _num("注：文字") is None

    def test_pct_guard(self):
        """【场景】占比错位护栏: 金额串位(>200%)弃值。"""
        from decimal import Decimal
        assert _pct(None) is None
        assert _pct(Decimal("6.13")) == Decimal("6.13")
        assert _pct(Decimal("10551832.63")) is None

    def test_fin_key_mapping(self):
        """【场景】fin 项目行→字段映射: 编号式/无编号式/注释长行排除。"""
        assert _fin_key("1.本期已实现收益") == "profit_realized"
        assert _fin_key("本期已实现收益") == "profit_realized"          # 中/年报无编号式
        assert _fin_key("2.本期利润") == "profit_period"
        assert _fin_key("3.加权平均基金份额本期利润") == "avg_profit_per_share"
        assert _fin_key("4.期末基金资产净值") == "tna_class"
        assert _fin_key("5.期末基金份额净值") == "nav_end"
        assert _fin_key("注：1.所述基金业绩指标不包括持有人认购或交易基金的各项费用") is None
        assert _fin_key("1、本期已实现收益指基金本期利息收入、投资收益、其他收入（不含公允价值变动收益）扣除相关费用和信用减值损失后的余额") is None  # 注释长行
        assert _fin_key("本期基金份额净值增长率") is None                # 增长率≠份额净值
        assert _fin_key("期末可供分配利润") is None                      # 无对应列

    def test_fin_label_variants(self):
        """【场景】fin 表头单元格标签四版式: 主基金/期间占位/类别全名/标题格。"""
        assert _fin_label("主基金(元)") == ""
        assert _fin_label("报告期（2026-04-01 至 2026-06-30）") == ""
        assert _fin_label("报告期末(2026年06月30日)") == ""
        assert _fin_label("中欧远见两年定期开放混合A(元) 2026-04-01 - 2026-06-30") \
            == "中欧远见两年定期开放混合A"
        assert _fin_label("主要财务指标") is None
        assert _fin_label("期间数据和指标") is None
        assert _fin_label("单位：人民币元") is None

    def test_fin_header_four_layouts(self):
        """【场景】fin 表头四版式列映射归一:
        季报多类(166025 Q2)/季报单类(110022 Q2)/中报类别标题(166025 HY)/
        年报年份组只取首组(166025 FY)。"""
        # 季报多类: ['主要财务指标','主基金(元)','…A(元) 期间','…C(元) 期间']
        assert _fin_header(["主要财务指标", "主基金(元)",
                            "中欧远见两年定期开放混合A(元) 2026-04-01 - 2026-06-30",
                            "中欧远见两年定期开放混合C(元) 2026-04-01 - 2026-06-30"]) == [
            (1, ""), (2, "中欧远见两年定期开放混合A"), (3, "中欧远见两年定期开放混合C")]
        # 季报单类: 值列=1 → 基金级''
        assert _fin_header(["主要财务指标", "报告期（2026-04-01 至 2026-06-30）"]) == [(1, "")]
        # 中报类别标题式: 无项目列, 列序=格序+1
        assert _fin_header(["中欧远见两年定期开放混合", "中欧远见两年定期开放混合A",
                            "中欧远见两年定期开放混合C"]) == [
            (1, ""), (2, "A"), (3, "C")]
        # 年报年份组×类别: 只留首组(period_end 年)
        assert _fin_header(["中欧远见两年定期开放混合", "中欧远见两年定期开放混合A",
                            "中欧远见两年定期开放混合C", "中欧远见两年定期开放混合",
                            "中欧远见两年定期开放混合A"]) == [
            (1, ""), (2, "A"), (3, "C")]

    def test_rpt_type(self):
        """【场景】标题→报告类型: 季度/中期/年度/日期月份兜底。"""
        assert _rpt_type("", "X基金2026年第2季度报告") == "Q2"
        assert _rpt_type("", "X基金2026年中期报告") == "HY"
        assert _rpt_type("", "X基金2025年年度报告") == "FY"
        assert _rpt_type("2026-06-30", "X基金报告") == "Q2"      # 月份兜底
        assert _rpt_type("2026-12-31", "X基金报告") == "Q4"

    def test_period_start(self):
        """【场景】pipeline 期间起点按季/半年/年推导; FY=当年首日(年报报告期
        为当年全年, 曾误写上年首日)。"""
        assert _period_start("2026-06-30", "Q2") == "2026-04-01"
        assert _period_start("2025-12-31", "Q4") == "2025-10-01"
        assert _period_start("2026-06-30", "HY") == "2026-01-01"
        assert _period_start("2025-12-31", "FY") == "2025-01-01"


# ============================================================================
# statement 元信息
# ============================================================================

class TestStatement:
    def test_quarter_meta(self):
        """【场景】季报标题/期末日/公告日提取。【基金:166025 Q2】"""
        st = load("fr_166025_q2.html")["statement"]
        assert st["rpt_type"] == "Q2" and st["period_end"] == "2026-06-30"
        assert "中欧远见" in st["title"] and "2026年" in st["title"]

    def test_hy_fy_meta(self):
        """【场景】中期/年度报告类型识别。【基金:166025 HY / 166025 FY】"""
        assert load("fr_166025_hy.html")["statement"]["rpt_type"] == "HY"
        assert load("fr_166025_fy.html")["statement"]["rpt_type"] == "FY"


# ============================================================================
# fin 指标四版式 + 货基版式
# ============================================================================

class TestFinMetric:
    def test_quarter_multiclass_fullname(self):
        """【场景】季报多类 fin 表 [项目|主基金|A|C] → 类别=全名, 两类各自一行。
        【基金:166025 Q2】"""
        m = {x["class_code"]: x for x in load("fr_166025_q2.html")["metric"]}
        assert set(m) == {"", "中欧远见两年定期开放混合A",
                          "中欧远见两年定期开放混合C"}   # '' = 主基金级(TA/TNA)
        assert str(m["中欧远见两年定期开放混合A"]["profit_period"]) == "-49350021.01"
        assert str(m["中欧远见两年定期开放混合C"]["profit_period"]) == "-3948249.23"
        assert str(m["中欧远见两年定期开放混合A"]["tna_class"]) == "923395388.54"
        assert str(m["中欧远见两年定期开放混合A"]["nav_end"]) == "0.6701"
        # A/C 值不互相覆盖(曾因 class_code 坍缩成 '' ODKU 碰撞)
        assert m["中欧远见两年定期开放混合A"]["profit_period"] \
            != m["中欧远见两年定期开放混合C"]["profit_period"]

    def test_quarter_singleclass_fundlevel(self):
        """【场景】季报单类 fin 表 [项目|报告期(..)] → 基金级 ''(值列=1)。
        【基金:110022 Q2】"""
        m = load("fr_110022_q2.html")["metric"]
        assert len(m) == 1 and m[0]["class_code"] == ""
        assert str(m[0]["profit_period"]) == "-1725408454.17"
        assert str(m[0]["tna_class"]) == "9705960892.17"
        assert str(m[0]["nav_end"]) == "2.658"

    def test_hy_class_title_offset(self):
        """【场景】中报类别标题式 [基金名|基金名A|基金名C] 数据列序=格序+1,
        期间块+期末块同列映射。【基金:166025 HY】"""
        m = {x["class_code"]: x for x in load("fr_166025_hy.html")["metric"]}
        assert set(m) == {"", "A", "C"}                             # ''=主基金级
        assert str(m["A"]["profit_period"]) == "-92046004.21"      # 期间数据
        assert str(m["A"]["tna_class"]) == "923395388.54"          # 期末数据同列映射
        assert str(m["C"]["nav_end"]) == "0.6391"

    def test_fy_year_group_first_only(self):
        """【场景】年报年份组×类别(2025/2024/2023) 只取首组=period_end 年,
        往年组不入(防串期)。【基金:166025 FY / 110022 FY】"""
        m = {x["class_code"]: x for x in load("fr_166025_fy.html")["metric"]}
        assert set(m) == {"", "A", "C"}                    # 只 2025 组 + 主基金级''
        assert str(m["A"]["profit_realized"]) == "-72809167.85"
        assert str(m["C"]["profit_realized"]) == "-6131846.73"
        assert str(m["A"]["tna_class"]) == "1015441392.75"
        m2 = load("fr_110022_fy.html")["metric"]
        assert len(m2) == 1 and m2[0]["class_code"] == ""           # 单类年份列→''
        assert str(m2[0]["tna_class"]) == "15000939251.32"

    def test_note_lines_no_phantom(self):
        """【场景】指标表注释长行(注：…指基金…)不产幽灵行(曾致 HY/FY 全 NULL 行)。
        【基金:110022 FY / 288101 HY / 486001 FY】"""
        fund_keys = ("holder_count", "inst_pct", "ta", "tna", "mat_end", "dev_high")
        for f in ("fr_110022_fy.html", "fr_288101_hy.html", "fr_486001_fy.html"):
            for x in load(f)["metric"]:
                vals = [x.get(k) for k in ("profit_realized", "profit_period",
                                           "tna_class", "nav_end")] \
                    + [x.get(k) for k in fund_keys if x["class_code"] == ""]
                assert any(v is not None for v in vals), f"{f} 存在全空幽灵行"

    def test_moneyfund_nav_return_title(self):
        """【场景】货基标题「基金份额净值收益率及其与…比较」页面指标正常解析
        (标题词不同但 fin 版式同中报类别标题式)。【基金:288101 HY】"""
        m = {x["class_code"]: x for x in load("fr_288101_hy.html")["metric"]}
        assert set(m) == {"", "A", "B"}                    # ''=主基金级
        assert str(m["A"]["profit_period"]) == "15201041.79"
        assert str(m["B"]["tna_class"]) == "49032891849.70"


# ============================================================================
# 下属基金交易代码映射(shareclass fund_code)
# ============================================================================

class TestClassFundCodes:
    def test_multiclass_fullname_and_suffix(self):
        """【场景】产品概况「下属N级基金的基金简称/交易代码」成对行按列位对齐,
        全称键+后缀键双覆盖。【基金:166025 Q2(季报) / 166025 FY(年报)】"""
        for f in ("fr_166025_q2.html", "fr_166025_fy.html"):
            cfc = load(f)["statement"]["class_fund_codes"]
            assert cfc["中欧远见两年定期开放混合A"] == "166025"
            assert cfc["中欧远见两年定期开放混合C"] == "007101"
            assert cfc["A"] == "166025" and cfc["C"] == "007101"

    def test_three_and_five_classes(self):
        """【场景】三类/五类基金逐一映射。【基金:000032 FY / 002656 FY】"""
        cfc = load("fr_000032_fy.html")["statement"]["class_fund_codes"]
        assert (cfc["A"], cfc["C"], cfc["D"]) == ("000032", "000033", "020082")
        cfc5 = load("fr_002656_fy.html")["statement"]["class_fund_codes"]
        assert (cfc5["A"], cfc5["C"], cfc5["E"], cfc5["I"], cfc5["Y"]) \
            == ("002656", "004343", "010183", "021032", "022912")

    def test_moneyfund_and_singleclass(self):
        """【场景】货基 B 类也有代码; 单类基金无下属行 → 空映射(pipeline 回退
        本基金代码)。【基金:288101 HY / 110022 Q2】"""
        cfc = load("fr_288101_hy.html")["statement"]["class_fund_codes"]
        assert cfc["A"] == "288101" and cfc["B"] == "288201"
        assert load("fr_110022_q2.html")["statement"]["class_fund_codes"] == {}


# ============================================================================
# perf 净值表现
# ============================================================================

class TestPerf:
    def test_suffix_class_labels(self):
        """【场景】A股类别后缀标题行('…收益率的比较中欧远见…A')→ 类别=全名;
        累计净值'变动'图表节标题不产行。【基金:166025 Q2】"""
        r = load("fr_166025_q2.html")["perf"]
        classes = {x["class_code"] for x in r}
        assert classes == {"中欧远见两年定期开放混合A", "中欧远见两年定期开放混合C"}
        assert all("变动" not in x["class_code"] for x in r)
        assert {"3M", "6M", "1Y", "3Y", "INCE"} <= {x["stage"] for x in r}

    def test_fundlevel_and_long_stages(self):
        """【场景】无后缀标题(货基/QDII/年报单类)→ 基金级 ''; 货基长限阶段
        7Y/10Y 入表。【基金:288101 HY / 110022 Q2】"""
        assert {x["class_code"] for x in load("fr_288101_hy.html")["perf"]} == {""}
        stages = {x["stage"] for x in load("fr_288101_hy.html")["perf"]}
        assert {"3M", "6M", "1Y", "3Y", "5Y", "7Y", "10Y", "INCE"} <= stages
        assert "10Y" in {x["stage"] for x in load("fr_110022_q2.html")["perf"]}

    def test_dedup_first_table_wins(self):
        """【场景】货基无标签双表(A/B 不可分)同类别×阶段首现去重, 不重复成行。
        【基金:288101 HY】"""
        r = load("fr_288101_hy.html")["perf"]
        keys = [(x["class_code"], x["stage"]) for x in r]
        assert len(keys) == len(set(keys))
        assert len(r) == 8                                          # 8 阶段各一行


# ============================================================================
# holding 持仓
# ============================================================================

class TestHolding:
    def test_a_share_equity_shape(self):
        """【场景】A股股票持仓 [序号|代码|名称|数量|市值|占比]。
        【基金:166025 Q2 / 512690 Q3】"""
        for f, n in (("fr_166025_q2.html", 10), ("fr_512690_q3.html", 15)):
            eq = [x for x in load(f)["holding"] if x["asset_type"] == "股票"]
            assert len(eq) == n
            assert eq[0]["symbol"] == "600519" and "贵州茅台" in eq[0]["name"]
            assert all(x["mkt_value"] is not None and x["pct_tna"] is not None
                       for x in eq)

    def test_bond_and_abs(self):
        """【场景】债券基金前五大债券+ABS明细 6 列 [序号|代码|名称|数量|市值|占比]。
        【基金:000032 FY】"""
        b = [x for x in load("fr_000032_fy.html")["holding"] if x["asset_type"] == "债券"]
        assert len(b) == 12                                         # 前五+ABS7
        assert b[0]["symbol"] == "250025" and b[0]["name"] == "25附息国债25"
        assert str(b[0]["mkt_value"]) == "746563767.12"
        assert all("," not in (x["symbol"] or "") for x in b)       # 无金额碎片

    def test_qdii_nine_col(self):
        """【场景】QDII 权益持仓 9 列 [序号|英文|中文|ISIN|市场|国家|数量|公允|占比],
        锚='公司名称（中文）'; 本期累计买入/卖出表(仅英文列)不入。
        【基金:486001 FY】"""
        eq = [x for x in load("fr_486001_fy.html")["holding"] if x["asset_type"] == "股票"]
        assert 80 <= len(eq) <= 100                                 # 持仓明细 93
        assert eq[0]["name"] == "腾讯控股有限公司"                   # name=中文名
        assert eq[0]["symbol"].startswith("Tencent")                # symbol=英文名
        assert str(eq[0]["mkt_value"]) == "30561092.70"
        nulls = sum(1 for x in eq if x["mkt_value"] is None or x["pct_tna"] is None)
        assert nulls <= 1                                           # 仅源'-'行

    def test_fof_fund_trailing_flag(self):
        """【场景】FOF 持有基金明细 8 列, 尾列'是/否'(关联方) → 从右向左收集
        数值格, 占比/市值不串位(曾把占比 9.88 当市值)。【基金:005215 FY】"""
        fund = [x for x in load("fr_005215_fy.html")["holding"]
                if x["symbol"] == "007416"]
        assert fund, "持有基金行缺失"
        x = fund[0]
        assert "南方致远混合C" in x["name"]
        assert str(x["mkt_value"]) == "68061192.36"                 # 市值(非占比)
        assert str(x["pct_tna"]) == "9.88"                          # 占比(非 None)

    def test_repo_collateral_excluded(self):
        """【场景】附注「期末债券正回购交易中作为抵押的债券」表(表头含
        '债券代码'+'回购到期日')不入持仓——曾致 52 行错位污染。
        【基金:000032 FY】"""
        for x in load("fr_000032_fy.html")["holding"]:
            assert not (x["name"] and len(x["name"]) == 10
                        and x["name"][4] == "-" and x["name"][:4].isdigit())
        assert all(x["name"] != "2026-01-05" for x in load("fr_000032_fy.html")["holding"])

    def test_other_assets_excluded(self):
        """【场景】其他资产构成不入持仓(用户 2026-12-24 指定); 标题两变体
        '其他资产构成'(季报)/'期末其他各项资产构成'(年报)都关节。
        【基金:000032 Q4 / 000032 FY】"""
        bad = {"存出保证金", "应收清算款", "应收股利", "应收利息", "应收申购款",
               "其他应收款", "待摊费用", "其他", "合计"}
        for f in ("fr_000032_q4.html", "fr_000032_fy.html"):
            names = {x["name"] for x in load(f)["holding"]}
            assert not names & bad, f"{f} 其他资产/合计漏入持仓"

    def test_amount_fragment_rejected(self):
        """【场景】嵌套表拍平金额碎片行(symbol 格为逗号金额)拒收。
        【基金:028272 Q3 / 512690 Q3】"""
        for f in ("fr_028272_q3.html", "fr_512690_q3.html", "fr_005215_fy.html"):
            assert all("," not in (x["symbol"] or "")
                       for x in load(f)["holding"]), f"{f} 金额碎片行未拒收"

    def test_global_invariants(self):
        """【场景】全 fixture 不变量: 持仓只允许 股票/债券 两类; symbol/name
        非空; 非QDII mkt/pct 无空值(QDII 仅源'-'行豁免)。【基金:全部13张】"""
        for p in sorted(FX.glob("fr_*.html")):
            r = load(p.name)
            for x in r["holding"]:
                assert x["asset_type"] in ("股票", "债券"), f"{p.name} {x['asset_type']}"
                assert x["symbol"] and x["name"], f"{p.name} 空 symbol/name"
            if p.name != "fr_486001_fy.html":                       # QDII 豁免源'-'行
                assert all(x["mkt_value"] is not None and x["pct_tna"] is not None
                           for x in r["holding"]), f"{p.name} mkt/pct 空值"


# ============================================================================
# alloc 行业/大类/债券品种
# ============================================================================

class TestAlloc:
    def test_industry_csrc_split_codes(self):
        """【场景】证监会分类码与中文名分列 ['A','农、林、牧、渔业',值,比]
        → item_name=中文行业(曾只存字母码)。【基金:110022 Q2 / 000032 FY】"""
        names = [x["item_name"] for x in load("fr_110022_q2.html")["alloc"]
                 if x["asset_class"] == "2"]
        assert len(names) == 6                      # 未持有行业('-'双空)已按规则剔除
        assert names[0] == "农、林、牧、渔业" and "制造业" in names
        assert not any(len(n) == 1 and n.isalpha() for n in names)  # 无字母码残留
        assert "综合" not in names                    # 未持有的综合行业('-')已剔除

    def test_industry_qdii_gics_chinese(self):
        """【场景】QDII 3列 [行业名|公允|占比] + GICS 中英双语裁英文
        ('保健 Health Care'→'保健')。【基金:486001 FY】"""
        names = [x["item_name"] for x in load("fr_486001_fy.html")["alloc"]
                 if x["asset_class"] == "2"]
        assert "通信服务" in names and "保健" in names              # 裁英文后
        assert not any(any(ch.isascii() and ch.isalpha() for ch in n)
                       for n in names)
        ind = {x["item_name"]: x for x in load("fr_486001_fy.html")["alloc"]
               if x["asset_class"] == "2"}
        assert str(ind["通信服务"]["amount"]) == "52053701.95"      # 金额/占比归位
        assert str(ind["通信服务"]["pct_tna"]) == "11.48"

    def test_industry_titles_and_totals_excluded(self):
        """【场景】股票明细表标题串('报告期末…投资明细')与合计行不入行业。
        【基金:166025 Q2 / 002656 FY】"""
        for f in ("fr_166025_q2.html", "fr_002656_fy.html", "fr_028272_q3.html"):
            names = [x["item_name"] for x in load(f)["alloc"]
                     if x["asset_class"] == "2"]
            assert all("投资明细" not in n and "投资组合" not in n and n != "合计"
                       and len(n) <= 16 for n in names), f"{f} 标题/合计串入行业"

    def test_industry_dual_tables_reits_etf(self):
        """【场景】积极投资+指数投资两张行业表都捕获(同名行业 ODKU 合并为
        落库层行为)。【基金:512690 Q3 / 028272 Q3】"""
        n = len([x for x in load("fr_512690_q3.html")["alloc"]
                 if x["asset_class"] == "2"])
        assert n == 3                       # '-'双空剔除后仅持有行业(制造/采矿)

    def test_moneyfund_no_industry(self):
        """【场景】货基无行业表 → asset_class=2 零行。【基金:288101 HY】"""
        assert not [x for x in load("fr_288101_hy.html")["alloc"]
                    if x["asset_class"] == "2"]

    def test_asset_and_bondtype(self):
        """【场景】大类资产表(asset_class=1)与债券品种表(asset_class=4)。
        【基金:000032 FY / 288101 HY】"""
        a1 = [x for x in load("fr_000032_fy.html")["alloc"] if x["asset_class"] == "1"]
        assert any("固定收益投资" in x["item_name"] for x in a1)
        assert any(x["item_name"] == "合计" for x in a1)            # 大类合计行保留
        a4 = [x for x in load("fr_288101_hy.html")["alloc"] if x["asset_class"] == "4"]
        assert len(a4) == 2 and a4[0]["item_name"]      # 同业存单有值品种('-'已剔除)

    def test_repo_financing_section_closed(self):
        """【场景】大类资产后「债券回购融资情况」3 列行不串 asset 节
        (288101 FY 曾 IndexError)。【基金:000032 Q4】"""
        names = [x["item_name"] for x in load("fr_000032_q4.html")["alloc"]
                 if x["asset_class"] == "1"]
        assert not any("回购融资" in n for n in names)


# ============================================================================
# 份额变动仅季报 gate
# ============================================================================

class TestShareGate:
    def test_share_quarter_only(self):
        """【场景】份额变动仅季报页捕获; 中报/年报份额表(逐类别分块列位不对齐)
        不捕 → metric 行无 shares_* 值。【基金:288101 HY / 110022 FY vs 110022 Q2】"""
        for f in ("fr_288101_hy.html", "fr_110022_fy.html", "fr_166025_fy.html",
                  "fr_166025_hy.html"):
            for m in load(f)["metric"]:
                assert all(m.get(k) is None for k in
                           ("shares_begin", "shares_end", "shares_purch",
                            "shares_redem")), f"{f} 中/年报混入份额值"


# ============================================================================
# 全 fixture 全局守卫(防大范围规则更新改坏版式)
# ============================================================================

class TestGlobalGuards:
    def test_no_title_fragments_anywhere(self):
        """【场景】任何 metric/perf/alloc 标签都不含标题碎片词(改规则后跑全量
        fixture 即可回归)。【基金:全部13张】"""
        bad_words = ("增长率及其", "净值表现", "投资明细", "主要财务指标和")
        for p in sorted(FX.glob("fr_*.html")):
            r = load(p.name)
            labels = [m["class_code"] for m in r["metric"]] \
                + [x["class_code"] for x in r["perf"]] \
                + [x["item_name"] for x in r["alloc"] if x["asset_class"] == "2"]
            for lab in labels:
                for w in bad_words:
                    assert w not in lab, f"{p.name} 标签碎片: {lab}"

    def test_metric_classes_match_cfc(self):
        """【场景】多类基金的 metric 类别键必须能在 class_fund_codes 映射中
        解析出交易代码(否则 FUND_CODE 落空串)。【基金:全部多类 fixture】"""
        for p in sorted(FX.glob("fr_*.html")):
            r = load(p.name)
            cfc = r["statement"]["class_fund_codes"]
            for m in r["metric"]:
                cc = m["class_code"]
                if cc:                                              # '' 基金级回退本码
                    assert cc in cfc, f"{p.name} 类别 '{cc}' 无交易代码映射"


# ============================================================================
# 主基金级字段(大范围规则更新 2026-12-25): 持有人结构/货基特色/TA/TNA → '' 行
# ============================================================================

class TestFundLevelFields:
    def test_holder_structure_annual(self):
        """【场景】年报「期末基金份额持有人户数及持有人结构」表 [份额级别|户数|
        户均|机构份额|机构占比|个人份额|个人占比], 取合计行=主基金级 → '' 行。
        【基金: 000032 FY】"""
        r = load("fr_000032_fy.html")
        m0 = next(m for m in r["metric"] if m["class_code"] == "")
        assert str(m0["holder_count"]) == "1168245"           # 合计户数
        assert str(m0["inst_pct"]) == "47.87"
        assert str(m0["retail_pct"]) == "52.13"

    def test_holder_multiclass_creates_zero_row(self):
        """【场景】多类基金原无 '' 行 → 主基金级字段专建 '' 行(不与 A/C 冲突)。
        【基金: 166025 FY / 288101 HY】"""
        for f, n_metric in (("fr_166025_fy.html", 3), ("fr_288101_hy.html", 3)):
            r = load(f)
            assert len(r["metric"]) == n_metric               # A/C(+B) + '' 行
            assert any(m["class_code"] == "" for m in r["metric"])

    def test_moneyfund_mat_dev(self):
        """【场景】货基「投资组合平均剩余期限基本情况」与影子定价偏离度表
        (2格键值行) → MAT/SMD/DEV 主基金级字段。【基金: 288101 HY】"""
        m0 = next(m for m in load("fr_288101_hy.html")["metric"] if m["class_code"] == "")
        assert str(m0["mat_end"]) == "88"                     # 报告期末剩余期限
        assert str(m0["mat_max"]) == "88" and str(m0["mat_min"]) == "46"
        assert str(m0["dev_high"]) == "0.02"
        assert str(m0["dev_low"]) == "0.00"
        assert str(m0["dev_avg"]) == "0.01"
        assert m0["dev_gt05_count"] == 0                      # 0.5%以上次数

    def test_ta_from_asset_total_and_tna_sum(self):
        """【场景】大类资产表合计行 → metric.TA; TNA=各类期末资产净值合计。
        【基金: 000032 FY(三类) / 110022 Q2(单类季报)】"""
        m0 = next(m for m in load("fr_000032_fy.html")["metric"] if m["class_code"] == "")
        assert str(m0["ta"]) == "17013435395.88"
        assert str(m0["tna"]) == "12186781409.56"             # A+C+D 之和
        q = next(m for m in load("fr_110022_q2.html")["metric"] if m["class_code"] == "")
        assert str(q["ta"]) == "9828013596.75"
        assert str(q["tna"]) == "9705960892.17"               # 单类=tna_class

    def test_quarter_pages_no_holder_mat_dev(self):
        """【场景】季报无持有人结构/货基特色表 → 不误产(仅 TA/TNA 可有)。
        【基金: 512690 Q3 / 028272 Q3】"""
        for f in ("fr_512690_q3.html", "fr_028272_q3.html"):
            m0 = next(m for m in load(f)["metric"] if m["class_code"] == "")
            for k in ("holder_count", "inst_pct", "mat_end", "dev_high"):
                assert k not in m0, f"{f} 季报误产 {k}"


    def test_alloc_both_null_filtered(self):
        """【场景】alloc 行 amount 与 pct_tna 皆空(披露'-'的未持有项: 贵金属
        投资/衍生品/无值行业行)整行剔除——用户 2026-12-27 指定。
        【基金: 000032 FY / 512690 Q3】"""
        for f in ("fr_000032_fy.html", "fr_512690_q3.html", "fr_028272_q3.html"):
            assert not [x for x in load(f)["alloc"]
                        if x["amount"] is None and x["pct_tna"] is None]
        names = [x["item_name"] for x in load("fr_000032_fy.html")["alloc"]
                 if x["asset_class"] == "1"]
        assert "贵金属投资" not in names and "金融衍生品投资" not in names
        assert "固定收益投资" in names and "合计" in names   # 有值行保留


    def test_cumulative_buy_sell_tables_excluded(self):
        """【场景】年报「累计买入/卖出金额超出2%或前20名股票(债券)」表——表头
        含'股票名称'/'债券代码'锚词曾被误开为持仓, 金额行污染(110022 FY 股票
        88行中38行为买入/卖出金额行, 数量全空)。【基金: 110022 FY】"""
        r = load("fr_110022_fy.html")["holding"]
        eq = [x for x in r if x["asset_type"] == "股票"]
        assert len(eq) == 50                                       # 仅所有股票明细表
        assert all(x["quantity"] is not None for x in eq)          # 全部带数量
        names = [x["name"] for x in eq]
        assert len(names) == len(set(names))                       # 无跨表重复
        assert not any(x["name"] == "泸州老窖"
                       and x["quantity"] is None for x in eq)      # 买入行特征
