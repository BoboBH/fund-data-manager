"""基金产品资料概要解析器测试。主语料: tests/fixtures/gaiyao_1635650.txt
(真站 PyMuPDF 提取文本, 易方达信用债债券T 概要, uid=1635650) — 观测值锁定。

合成用例覆盖边界: 无销售服务费行→None / 无综合费率→None / 无后缀份额→
CLASS_SEQ=None / 页脚页码行(N / M)剔除不污染段落 / 非概要文本全 None 不抛异常。
"""
import pathlib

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
