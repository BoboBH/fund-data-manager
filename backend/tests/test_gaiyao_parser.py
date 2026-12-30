"""基金产品资料概要解析器测试。主语料: tests/fixtures/gaiyao_1635650.txt
(真站 PyMuPDF 提取文本, 易方达信用债债券T 概要, uid=1635650) — 观测值锁定。

合成用例覆盖边界: 无销售服务费行→None / 无综合费率→None / 无后缀份额→
CLASS_SEQ=None / 页脚页码行(N / M)剔除不污染段落 / 非概要文本全 None 不抛异常。

第二轮(20 份真站概要语料调优)新增: 经理名双序锚定(名在前/名在日期后)、中文
格式日期与缺日期("-")、费率表三形态(年费率/固定费率/裸百分比, "-"与其他份额
限定名不误捕)、下属基金交易代码标签、业绩比较基准在策略正文出现时不误切。
"""
import pathlib

import pytest

from funddm.eid.gaiyao_parser import parse_gaiyao

FIX = pathlib.Path(__file__).parent / "fixtures" / "gaiyao_1635650.txt"


def test_real_corpus_1635650():
    """真站概要(易方达信用债债券T, 下属基金代码 030524): 观测值逐一锁定。"""
    d = parse_gaiyao(FIX.read_text(encoding="utf-8"))
    # 产品概况键值对
    assert d["MAIN_NAME"] == "易方达信用债债券"
    assert d["MAIN_CODE"] == "000032"
    assert d["CLASS_NAME"] == "易方达信用债债券T"
    assert d["CLASS_CODE"] == "030524"
    assert d["CLASS_SEQ"] == "T"
    assert d["ORGAN_NAME"] == "易方达基金管理有限公司"
    assert d["CUSTODIAN_NAME"] == "中国工商银行股份有限公司"
    assert d["INCEPT_DATE"] == "2013-04-24"
    assert d["FUND_TYPE"] == "债券型"
    assert d["CURRENCY"] == "人民币"
    assert d["OPERATION_MODE"] == "普通开放式"
    assert d["OPEN_FREQ"] == "每个开放日"
    assert d["MANAGER_NAME"] == "纪玲云"
    assert d["MANAGER_START_DATE"] == "2013-09-14"
    assert d["SECURITY_START_DATE"] == "2009-07-09"
    assert d["GAIYAO_DATE"] == "2026-11-27"
    # 费率行
    assert d["MGMT_FEE_RATE"] == 0.21
    assert d["CUSTODY_FEE_RATE"] == 0.10
    assert d["SALES_FEE_RATE"] == 0.20
    assert d["ALL_IN_FEE"] == 0.51
    # 段落块
    assert d["BENCHMARK"] == "中债-优选投资级信用债财富指数"
    assert d["INVESTMENT_OBJECTIVE"].startswith("本基金主要投资于信用债券")
    assert d["INVESTMENT_OBJECTIVE"] == (
        "本基金主要投资于信用债券，力争获得高于业绩比较基准的投资收益。")
    assert d["INVESTMENT_SCOPE"].startswith("本基金的投资范围为具有良好流动性的金融工具")
    assert "信用债券的投资比例不低于非现金基金资产的80%" in d["INVESTMENT_SCOPE"]
    assert len(d["INVESTMENT_SCOPE"]) > 200
    assert "2/4" not in d["INVESTMENT_SCOPE"]  # 页脚页码行已剔除
    assert d["INVESTMENT_STRATEGY"].startswith("1.本基金将密切关注宏观经济走势")
    assert "久期配置" in d["INVESTMENT_STRATEGY"]
    assert d["RISK_PROFILE"].startswith("本基金为债券型基金")
    assert "高于货币市场基金" in d["RISK_PROFILE"]
    assert "注：投资者可阅读" not in d["RISK_PROFILE"]  # 节尾注记不并入


_TXT_NO_SALES = """
易方达纯债债券型证券投资基金基金产品资料概要更新
编制日期：2026年6月20日
一、产品概况
基金简称
易方达纯债债券
基金代码
123456
下属基金简称
易方达纯债债券A
下属基金代码
123456
基金管理人
易方达基金管理有限公司
基金托管人
中国工商银行股份有限公司
基金合同生效日
2015-01-30
基金类型
债券型
交易币种
人民币
运作方式
普通开放式
开放频率
每个开放日
基金经理
张三
开始担任本基金
基金经理的日期 2016-02-01
证券从业日期
2008-03-01
二、基金投资与净值表现
(一) 投资目标与投资策略
投资目标
本基金主要投资于短期债券。
投资范围
国债、金融债等。
三、投资本基金涉及的费用
（二） 基金运作相关费用
管理费
年费率0.15%
托管费
年费率0.05%
"""


def test_no_sales_fee_and_no_allin():
    """非货基无销售服务费行/无综合费率行 → None; 缺失节标题 → None。"""
    d = parse_gaiyao(_TXT_NO_SALES)
    assert d["MAIN_CODE"] == "123456" and d["CLASS_CODE"] == "123456"
    assert d["CLASS_NAME"] == "易方达纯债债券A" and d["CLASS_SEQ"] == "A"
    assert d["MANAGER_NAME"] == "张三"
    assert d["MANAGER_START_DATE"] == "2016-02-01"
    assert d["SECURITY_START_DATE"] == "2008-03-01"
    assert d["INCEPT_DATE"] == "2015-01-30"
    assert d["GAIYAO_DATE"] == "2026-06-20"
    assert d["MGMT_FEE_RATE"] == 0.15 and d["CUSTODY_FEE_RATE"] == 0.05
    assert d["SALES_FEE_RATE"] is None       # 无销售服务费行
    assert d["ALL_IN_FEE"] is None           # 无综合费率行
    assert d["INVESTMENT_OBJECTIVE"] == "本基金主要投资于短期债券。"
    assert d["INVESTMENT_SCOPE"] == "国债、金融债等。"  # 终止于"三、"节标题
    assert d["BENCHMARK"] is None and d["RISK_PROFILE"] is None
    assert d["INVESTMENT_STRATEGY"] is None


def test_class_seq_no_suffix_and_paren_note():
    """下属简称==主简称 → 份额序列 None; 带(QDII)括注的后缀识别不受干扰。"""
    base = ("基金简称测试基金基金代码999001下属基金简称{cls}下属基金代码999002"
            "基金类型股票型交易币种人民币运作方式普通开放式开放频率每个开放日")
    d = parse_gaiyao(base.format(cls="测试基金"))
    assert d["CLASS_SEQ"] is None
    d = parse_gaiyao(base.format(cls="测试基金(QDII)D"))
    assert d["CLASS_SEQ"] == "D"


def test_page_marker_lines_stripped():
    """页脚页码行(' 2 / 4 ')整行剔除, 不在段落值中留下 2/4 杂质。"""
    txt = ("基金简称测试基金基金代码999003下属基金简称测试基金E下属基金代码999004\n"
           "投资目标\n本基金追求长期稳健收益。\n投资范围\n境内债券等品种,\n"
           " 2 / 4 \n"
           "以及回购与存款。")
    d = parse_gaiyao(txt)
    assert d["INVESTMENT_SCOPE"] == "境内债券等品种,以及回购与存款。"
    assert "2/4" not in d["INVESTMENT_SCOPE"]


def test_garbage_text_all_none():
    """非概要文本: 不抛异常, 全字段 None。"""
    d = parse_gaiyao("完全无关的文本,没有任何标准标签。")
    assert d["MAIN_CODE"] is None and d["MANAGER_NAME"] is None
    assert d["MGMT_FEE_RATE"] is None and d["ALL_IN_FEE"] is None
    assert d["BENCHMARK"] is None and d["INVESTMENT_SCOPE"] is None
    assert d["CLASS_SEQ"] is None and d["GAIYAO_DATE"] is None


def test_empty_text():
    assert parse_gaiyao("")["MAIN_NAME"] is None
    assert parse_gaiyao(None)["FUND_TYPE"] is None


# ------------------------- 第二轮: 真实语料布局变体 -------------------------
# 以下 compact 串均为 20 份真站 PDF 逐字观测(见 corpus_report), 逐一钉死期望值。

_LAYOUT_B_TAIL = "开放频率每个开放日开始担任本基金基金经理的日期{d1}基金经理{n1}" \
    "证券从业日期{sec}开始担任本基金基金经理的日期{d2}基金经理{n2}证券从业日期{sec2}其他"


def test_manager_layout_b_date_first_dual_cn():
    """布局B·双经理·中文日期(002656/005215 真实序): 经理名在日期标签之后,
    首个经理为现任; "开始担任本基金基金经理的日期"内含"基金经理"子串不得误锚。"""
    txt = ("基金简称测试基金基金代码999010基金类型股票型交易币种人民币运作方式"
           "普通开放式" + _LAYOUT_B_TAIL.format(
               d1="2026年10月30日", n1="仇泽民", sec="2020年7月15日",
               d2="2016年5月20日", n2="孙伟", sec2="2010年2月22日"))
    d = parse_gaiyao(txt)
    assert d["MANAGER_NAME"] == "仇泽民"
    assert d["MANAGER_START_DATE"] == "2026-10-30"
    assert d["SECURITY_START_DATE"] == "2020-07-15"
    assert d["OPEN_FREQ"] == "每个开放日"  # 不并入"开始担任本基金"


def test_manager_layout_b_iso_single():
    """布局B·单经理·ISO日期(288101 真实序): 日期在前经理名在后。"""
    txt = ("基金类型货币市场基金交易币种人民币运作方式普通开放式开放频率每个开放日"
           "开始担任本基金基金经理的日期2016-10-20基金经理周飞证券从业日期2010-07-19"
           "二、基金投资与净值表现")
    d = parse_gaiyao(txt)
    assert d["MANAGER_NAME"] == "周飞"
    assert d["MANAGER_START_DATE"] == "2016-10-20"
    assert d["SECURITY_START_DATE"] == "2010-07-19"
    assert d["OPEN_FREQ"] == "每个开放日"


def test_manager_layout_a_dual_cn_dates():
    """布局A·双经理·中文日期(166025 真实序): 名在前, 首个为现任。"""
    txt = ("开放频率每2年开放一次基金经理柳世庆开始担任本基金基金经理的日期"
           "2026年2月10日证券从业日期2007年8月1日基金经理成雨轩开始担任本基金"
           "基金经理的日期2019年6月1日证券从业日期2014年6月1日其他")
    d = parse_gaiyao(txt)
    assert d["MANAGER_NAME"] == "柳世庆"
    assert d["MANAGER_START_DATE"] == "2026-02-10"
    assert d["SECURITY_START_DATE"] == "2007-08-01"


def test_manager_layout_a_dash_start_date():
    """布局A·任职日期为'-'(028272 真实形态, 未任职): 名照取, 日期 None。"""
    txt = ("开放频率每个开放日基金经理陈序开始担任本基金基金经理的日期-"
           "证券从业日期2021年11月09日注：")
    d = parse_gaiyao(txt)
    assert d["MANAGER_NAME"] == "陈序"
    assert d["MANAGER_START_DATE"] is None
    assert d["SECURITY_START_DATE"] == "2021-11-09"


def test_fees_bare_percent_and_dash_sales():
    """费率表·裸百分比形态(002656 系真实序, 无"年费率"字样); 销售服务费值为
    "-"(该份额不收) → None, 且不得顺位误捕后文审计费用金额。"""
    txt = ("（二）基金运作相关费用以下费用将从基金资产中扣除：费用类别收费方式/"
           "年费率或金额收取方管理费0.15%基金管理人和销售机构托管费0.05%基金托管人"
           "销售服务费-销售机构审计费用60,000.00会计师事务所信息披露费120,000.00"
           "规定披露报刊（三）基金运作综合费用测算基金运作综合费率（年化）0.20%")
    d = parse_gaiyao(txt)
    assert d["MGMT_FEE_RATE"] == 0.15
    assert d["CUSTODY_FEE_RATE"] == 0.05
    assert d["SALES_FEE_RATE"] is None
    assert d["ALL_IN_FEE"] == 0.20


def test_fees_fixed_rate_form():
    """费率表·固定费率形态(288101 货币基金真实序)。"""
    txt = ("费用类别收费方式/年费率或金额收费方管理费固定费率0.15%基金管理人、"
           "销售机构托管费固定费率0.04%基金托管人销售服务费固定费率0.25%销售机构"
           "审计费用年费用金额（元）75,000.00")
    d = parse_gaiyao(txt)
    assert d["MGMT_FEE_RATE"] == 0.15
    assert d["CUSTODY_FEE_RATE"] == 0.04
    assert d["SALES_FEE_RATE"] == 0.25


def test_fees_notes_do_not_misfire():
    """正文注记里的"管理费/销售服务费"字样后无费率值 → 不误捕(全 None)。"""
    txt = ("注：①本基金交易证券、基金等产生的费用和税负，按实际发生额从基金资产"
           "扣除。②管理费、托管费为最新合同费率。④销售服务费为最新合同费率，不含"
           "费率优惠。基金管理费率、托管费率、销售服务费率（若有）为基金现行费率。"
           "本基金A类基金份额不收取销售服务费。")
    d = parse_gaiyao(txt)
    assert d["MGMT_FEE_RATE"] is None
    assert d["CUSTODY_FEE_RATE"] is None
    assert d["SALES_FEE_RATE"] is None
    assert d["ALL_IN_FEE"] is None


def test_sales_fee_other_class_qualified_not_captured():
    """销售服务费行值为其他份额限定名(166025 真实序: "销售服务费中欧远见两年
    定期开放混合C0.60%")——该费率属 C 份额, 本份额(A)行不捕 → None。"""
    txt = ("费用类别收费方式/年费率或金额收取方管理费1.20%基金管理人和销售机构"
           "托管费0.20%基金托管人销售服务费中欧远见两年定期开放混合C0.60%销售机构")
    d = parse_gaiyao(txt)
    assert d["MGMT_FEE_RATE"] == 1.20
    assert d["CUSTODY_FEE_RATE"] == 0.20
    assert d["SALES_FEE_RATE"] is None


def test_class_code_trading_code_label():
    """下属基金交易代码标签(028272/166025 真实形态): 交易代码即类代码;
    166025 双下属块取第一块(A)。"""
    d = parse_gaiyao("下属基金简称中金中证REITs全收益指数C下属基金交易代码028273"
                     "基金管理人中金基金管理有限公司")
    assert d["CLASS_NAME"] == "中金中证REITs全收益指数C"
    assert d["CLASS_CODE"] == "028273" and d["CLASS_SEQ"] == "C"
    d = parse_gaiyao("基金简称中欧远见两年定期开放混合基金代码166025"
                     "下属基金简称中欧远见两年定期开放混合A下属基金交易代码166025"
                     "下属基金简称中欧远见两年定期开放混合C下属基金交易代码007101")
    assert d["CLASS_NAME"] == "中欧远见两年定期开放混合A"
    assert d["CLASS_CODE"] == "166025" and d["CLASS_SEQ"] == "A"


def test_benchmark_running_mention_in_strategy():
    """业绩比较基准在主要投资策略正文出现("与业绩比较基准之间的日均跟踪偏离度")
    不得误切 —— 章节标题锚定取句号后独立标签(028272/002656 真实序)。"""
    txt = ("主要投资策略本基金为指数基金，力争在控制本基金净值增长率与业绩比较基准"
           "之间的日均跟踪偏离度的绝对值不超过0.35%、年跟踪误差不超过4%的基础上，"
           "追求获得超越标的指数的回报。业绩比较基准中证REITs全收益指数收益率×95%"
           "+活期存款基准利率×5%风险收益特征本基金为REITs指数基金。")
    d = parse_gaiyao(txt)
    assert d["BENCHMARK"] == "中证REITs全收益指数收益率×95%+活期存款基准利率×5%"
    assert d["RISK_PROFILE"].startswith("本基金为REITs指数基金")


# ------------------------- 第二轮: 真实语料 PDF 哨兵 -------------------------
# 3 份真站概要 PDF 直拷入 fixtures(002656 布局B经理+裸百分比费率 / 288101 货基
# 固定费率 / 028272 交易代码标签+缺任职日期), fitz 提取 → parse_gaiyao 逐一锁定,
# 值均与 PDF 原文及 eastmoney 现任经理互证。

_PDF_FIXTURES = {
    # 南方创业板ETF联接A(002656): 布局B·双经理·中文日期; A类无销售服务费("-")
    "gaiyao_002656A_1616895.pdf": dict(
        MAIN_NAME="南方创业板ETF联接A", MAIN_CODE="002656",
        CLASS_NAME=None, CLASS_CODE=None, CLASS_SEQ=None,
        ORGAN_NAME="南方基金管理股份有限公司", CUSTODIAN_NAME="中国银行股份有限公司",
        MANAGER_NAME="仇泽民", MANAGER_START_DATE="2026-10-30",
        SECURITY_START_DATE="2020-07-15", OPEN_FREQ="每个开放日",
        GAIYAO_DATE="2026-11-04", MGMT_FEE_RATE=0.15, CUSTODY_FEE_RATE=0.05,
        SALES_FEE_RATE=None, ALL_IN_FEE=0.20,
        BENCHMARK="本基金的标的指数为创业板指数。创业板指数收益率×95%"
                  "+银行人民币活期存款利率（税后）×5%。"),
    # 华夏货币A(288101): 布局B·单经理·ISO日期; 固定费率形态
    "gaiyao_288101A_1496569.pdf": dict(
        MAIN_NAME="华夏货币", MAIN_CODE="288101",
        CLASS_NAME="华夏货币A", CLASS_CODE="288101", CLASS_SEQ="A",
        ORGAN_NAME="华夏基金管理有限公司", CUSTODIAN_NAME="招商银行股份有限公司",
        MANAGER_NAME="周飞", MANAGER_START_DATE="2016-10-20",
        SECURITY_START_DATE="2010-07-19", OPEN_FREQ="每个开放日",
        GAIYAO_DATE="2026-05-28", MGMT_FEE_RATE=0.15, CUSTODY_FEE_RATE=0.04,
        SALES_FEE_RATE=0.25, ALL_IN_FEE=0.44,
        BENCHMARK="本基金以中国人民银行公布的一年期定期存款税后收益率作为业绩比较基准。"),
    # 中金中证REITs全收益指数C(028272): 布局A经理+任职日期"-"; 下属基金交易代码
    "gaiyao_028272C_1513680.pdf": dict(
        MAIN_NAME="中金中证REITs全收益指数", MAIN_CODE="028272",
        CLASS_NAME="中金中证REITs全收益指数C", CLASS_CODE="028273", CLASS_SEQ="C",
        ORGAN_NAME="中金基金管理有限公司", CUSTODIAN_NAME="交通银行股份有限公司",
        MANAGER_NAME="陈序", MANAGER_START_DATE=None,
        SECURITY_START_DATE="2021-11-09", OPEN_FREQ="每个开放日",
        GAIYAO_DATE="2026-06-22", MGMT_FEE_RATE=0.50, CUSTODY_FEE_RATE=0.10,
        SALES_FEE_RATE=0.20, ALL_IN_FEE=None,
        BENCHMARK="中证REITs全收益指数收益率×95%+活期存款基准利率×5%"),
}


@pytest.mark.parametrize("fname,pins", sorted(_PDF_FIXTURES.items()))
def test_real_corpus_pdfs(fname, pins):
    """真站概要 PDF 哨兵(第二轮语料): fitz 提取 → 解析值逐一锁定。"""
    import fitz
    with fitz.open(str(FIX.parent / fname)) as doc:
        text = "\n".join(page.get_text() for page in doc)
    d = parse_gaiyao(text)
    for key, want in pins.items():
        assert d[key] == want, f"{fname}.{key}: {d[key]!r} != {want!r}"
    # 段落块非空且无页码杂质(页脚整行剔除)
    assert d["INVESTMENT_SCOPE"] and len(d["INVESTMENT_SCOPE"]) > 100
    assert d["RISK_PROFILE"]
    assert "2/4" not in (d["INVESTMENT_SCOPE"] or "")


# ---- 上市交易所解析(2026-12-25, 563130 概要实证) ---------------------------

class TestExchange:
    """EXCHANGE: 概要「上市交易所」标签 → SSE/SZSE/BSE; 场外无块 → None。"""

    def test_etf_sse(self):
        """【场景】ETF 概要含上市信息块, 上市日期未披露('-')(563130 概要原文版式:
        …基金合同生效日 上市交易所 上海证券交易所 上市日期 - 基金类型…)。
        【基金: 563130】"""
        text = ("基金管理人财通证券资产管理有限公司基金托管人中国农业银行股份有限"
                "公司基金合同生效日上市交易所上海证券交易所上市日期-基金类型股票型"
                "交易币种人民币运作方式普通开放式开放频率每个开放日")
        d = parse_gaiyao(text)
        assert d["EXCHANGE"] == "SSE"
        assert d["OPERATION_MODE"] == "普通开放式"      # 相邻标签解析互不干扰
        assert d["FUND_TYPE"] == "股票型"

    def test_etf_szse(self):
        """【场景】深交所上市 ETF。【合成版式】"""
        text = ("基金合同生效日上市交易所深圳证券交易所上市日期2027-01-08基金类型"
                "股票型交易币种人民币运作方式交易型开放式开放频率-")
        d = parse_gaiyao(text)
        assert d["EXCHANGE"] == "SZSE"

    def test_bse(self):
        """【场景】北交所上市。【合成版式】"""
        text = "基金合同生效日上市交易所北京证券交易所上市日期-基金类型混合型交易币种人民币"
        assert parse_gaiyao(text)["EXCHANGE"] == "BSE"

    def test_offshore_fund_no_block(self):
        """【场景】场外基金概要无上市信息块 → None(既有真站语料回归)。
        【基金: 000032 语料 1635650】"""
        d = parse_gaiyao(FIX.read_text(encoding="utf-8"))
        assert d["EXCHANGE"] is None
        assert d["OPERATION_MODE"] == "普通开放式"      # 既有解析不受影响


class TestManagerLayoutC:
    """布局C: 新基金概要经理块标签前置、值后置(563130 实证)。"""

    def test_name_after_security_date_label(self):
        """【场景】经理块 '基金经理 开始担任本基金基金经理的日期 证券从业日期
        王剑 2015年11月27日'(紧凑后标签连排, 名+日期在标签串之后) → 经理名=
        王剑; A/B 版式 证券从业日期 后承日期值不受影响。【基金: 563130】"""
        text = ("基金管理人财通证券资产管理有限公司基金托管人中国农业银行股份有限"
                "公司基金合同生效日上市交易所上海证券交易所上市日期-基金类型股票型"
                "交易币种人民币运作方式普通开放式开放频率每个开放日基金经理"
                "开始担任本基金基金经理的日期证券从业日期王剑2015年11月27日"
                "二、基金投资与净值表现投资目标紧密跟踪标的指数。")
        d = parse_gaiyao(text)
        assert d["MANAGER_NAME"] == "王剑"
        assert d["EXCHANGE"] == "SSE"                       # 同页版式共存
        assert d["OPEN_FREQ"] == "每个开放日"                # 相邻标签不互扰

    def test_layout_ab_unaffected(self):
        """【场景】布局A/B 的 证券从业日期 后承日期值, 布局C 锚不误捕。【真站语料】"""
        d = parse_gaiyao(FIX.read_text(encoding="utf-8"))
        assert d["MANAGER_NAME"] == "纪玲云"                 # 布局A 既有锚仍生效
        assert d["SECURITY_START_DATE"] == "2009-07-09"


class TestGaiyaoDateIso:
    """编制日期双形态: 中文(2026年11月27日)/ISO(2026-12-01)——曾统一按中文
    版式取组致 IndexError('no such group')批量 FAILED(2026-12-27 修复)。"""

    def test_iso_compile_date(self):
        """【场景】编制日期为 ISO 形态的概要(交银施罗德系新概要)。
        【基金: 020886 概要原文版式】"""
        text = ("基金产品资料概要更新编制日期：2026-12-01送出日期：2026-12-25"
                "基金简称交银施罗德中债0-3年政策性金融债指数债券基金代码020886"
                "基金管理人交银施罗德基金管理有限公司基金托管人交通银行股份有限公司"
                "基金合同生效日2021-03-04基金类型债券型交易币种人民币运作方式普通开放式"
                "开放频率每个开放日投资目标紧密跟踪标的指数。")
        d = parse_gaiyao(text)
        assert d["GAIYAO_DATE"] == "2026-12-01"             # 不再抛 IndexError
        assert d["OPERATION_MODE"] == "普通开放式"           # 其余键值不受影响

    def test_chinese_compile_date_regression(self):
        """【场景】中文形态编制日期回归(原语料)。【基金: 000032 语料 1635650】"""
        d = parse_gaiyao(FIX.read_text(encoding="utf-8"))
        assert d["GAIYAO_DATE"] == "2026-11-27"

    def test_no_compile_date(self):
        """【场景】无编制日期 → None 不抛。【合成】"""
        assert parse_gaiyao("基金简称X基金代码000001")["GAIYAO_DATE"] is None


class TestFeeTiers:
    """销售相关费用阶梯 → FEE_TIERS(eid_fund_shareclass_fee 装数口径)。"""

    def test_redemption_ladder_000032(self):
        """【场景】T份额概要赎回费个人/机构双组×持有期阶梯, 申购费0(注记不产行)。
        【基金: 000032 语料 1635650】"""
        d = parse_gaiyao(FIX.read_text(encoding="utf-8"))
        tiers = [(x["fee_type"], x["investor_type"], x["tier_unit"],
                  x["tier_min"], x["tier_max"], x["rate"]) for x in d["FEE_TIERS"]]
        assert tiers == [
            (2, 1, 1, 0.0, 6.0, 1.5),      # 赎回费 个人 0<N≤6天 1.50%
            (2, 1, 1, 7.0, None, 0.0),     # 赎回费 个人 N≥7天 0
            (2, 2, 1, 0.0, 6.0, 1.5),      # 赎回费 机构 0<N≤6天 1.50%
            (2, 2, 1, 7.0, 29.0, 1.0),     # 赎回费 机构 7≤N≤29天 1.00%
            (2, 2, 1, 30.0, None, 0.0),    # 赎回费 机构 N≥30天 0
        ]

    def test_subscription_amount_ladder(self):
        """【场景】申购费按金额(M)阶梯+固定费用; 赎回费同块并存。【合成版式】"""
        text = ("基金简称X基金代码000001"
                "基金销售相关费用以下费用在认购/申购/赎回基金过程中收取："
                "费用类型份额（S）或金额（M）/持有期限（N）收费方式/费率备注"
                "申购费M<100万元1.50%100万元≤M<300万元1.20%M≥300万元每笔1000元"
                "赎回费0天<N≤7天1.50%N≥7天0.00%"
                "基金运作相关费用管理费年费率0.30%")
        d = parse_gaiyao(text)
        tiers = {(x["fee_type"], x.get("amt_min"), x.get("amt_max"),
                  x.get("rate"), x.get("fixed_amt")) for x in d["FEE_TIERS"]
                 if x["fee_type"] == 1}
        assert (1, None, 1000000.0, 1.5, None) in tiers
        assert (1, 1000000.0, 3000000.0, 1.2, None) in tiers
        assert (1, 3000000.0, None, None, 1000.0) in tiers
        rd = [(x["tier_min"], x["tier_max"], x["rate"]) for x in d["FEE_TIERS"]
              if x["fee_type"] == 2]
        assert (0.0, 7.0, 1.5) in rd and (7.0, None, 0.0) in rd

    def test_excess_income_fee(self):
        """【场景】浮动费率基金超额收益计提(如有)→ FEE_TYPE=3。【合成版式】"""
        text = ("基金销售相关费用赎回费0天<N≤7天0.50%基金运作相关费用管理费"
                "年费率0.50%超额收益费对年化超额收益的20%进行计提")
        d = parse_gaiyao(text)
        assert any(x["fee_type"] == 3 and x["rate"] == 20.0
                   for x in d["FEE_TIERS"])

    def test_no_fee_block(self):
        """【场景】无销售费用块(如纯图片/异常页) → 空列表不抛。【合成】"""
        assert parse_gaiyao("基金简称X基金代码000001")["FEE_TIERS"] == []
