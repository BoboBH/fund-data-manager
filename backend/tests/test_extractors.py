import pathlib

import fitz

from funddm.eid.extractors import extract_events

FIX = pathlib.Path(__file__).parent / "fixtures"

TITLE_MGR = "博时精选混合型证券投资基金基金经理变更公告"
TEXT_MGR = "经公司研究决定，聘任王五担任本基金基金经理；解聘赵六本基金基金经理职务。"

def test_manager_high():
    rows = extract_events("FC100050", TITLE_MGR, TEXT_MGR)
    assert {(r["MANAGER_NAME"], r["CHANGE_TYPE"], r["CONFIDENCE"]) for r in rows} == {
        ("王五", "新任", "HIGH"), ("赵六", "离任", "HIGH")}

def test_manager_low_fallback():
    rows = extract_events("FC100050", TITLE_MGR, None)
    assert len(rows) == 1 and rows[0]["CONFIDENCE"] == "LOW" and rows[0]["CHANGE_TYPE"] == "其他"

def test_fee():
    text = ("自2026年1月1日起，本基金管理费年费率由1.50%调整为1.20%；"
            "托管费年费率由0.25%调整为0.20%。")
    rows = extract_events("FC140010", "博时精选费率调整公告", text)
    got = {(r["FEE_TYPE"], r["OLD_RATE"], r["NEW_RATE"]) for r in rows}
    assert ("管理费", 1.5, 1.2) in got and ("托管费", 0.25, 0.2) in got
    assert all(r["CONFIDENCE"] == "MEDIUM" for r in rows)

def test_dividend():
    text = "本基金以2026-01-10为权益登记日、2026-01-11为除息日，每10份基金份额派发现金红利0.50元。"
    rows = extract_events("FC130050", "分红公告", text)
    assert rows[0]["DIVIDEND_TYPE"] == "CASH"
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.05  # 每10份0.5元 → 每份0.05
    assert rows[0]["EX_DATE"] == "2026-01-11"

def test_money_dividend_type():
    rows = extract_events("FC130060", "收益支付公告", "每万份收益集中支付。")
    assert rows[0]["DIVIDEND_TYPE"] == "货币收益支付"

def test_split():
    rows = extract_events("FC200040", "基金份额拆分公告", "按2.5:1的比例进行份额拆分，拆分日为2026-02-01。")
    assert rows[0]["ACTION_TYPE"] == "SPLIT" and rows[0]["SPLIT_RATIO"] == 2.5
    assert rows[0]["EFFECT_DATE"] == "2026-02-01"

def test_other_code_no_rows():
    assert extract_events("FC190100", "暂停大额申购公告", None) == []

def test_dividend_cn_dates_three_fields():
    text = ("本基金定于2026年3月5日实施分红：权益登记日为2026年3月4日，"
            "除息日为2026年3月5日，红利发放日为2026年3月6日，"
            "每10份基金份额派发现金红利1.00元。")
    rows = extract_events("FC130050", "分红公告", text)
    r = rows[0]
    assert r["RECORD_DATE"] == "2026-03-04"
    assert r["EX_DATE"] == "2026-03-05"
    assert r["PAY_DATE"] == "2026-03-06"
    assert r["PER_UNIT_AMOUNT"] == 0.1
    assert r["CONFIDENCE"] == "MEDIUM"

def test_dividend_iso_and_reversed_forms():
    text = ("每份基金份额派发现金红利0.12元，2026-04-01为权益登记日，"
            "除息日2026-04-02，红利发放日：2026-04-03。")
    rows = extract_events("FC130050", "分红公告", text)
    r = rows[0]
    assert (r["RECORD_DATE"], r["EX_DATE"], r["PAY_DATE"]) == ("2026-04-01", "2026-04-02", "2026-04-03")

def test_dividend_no_data_low_placeholder():
    rows = extract_events("FC130050", "分红公告", "具体分红方案详见本公司网站。")
    assert len(rows) == 1 and rows[0]["CONFIDENCE"] == "LOW"
    assert rows[0]["DIVIDEND_TYPE"] == "CASH"
    assert rows[0]["PER_UNIT_AMOUNT"] is None and rows[0]["EX_DATE"] is None

def test_split_cn_date():
    rows = extract_events("FC200040", "基金份额拆分公告", "按2:1的比例进行份额拆分，拆分日为2026年2月1日。")
    assert rows[0]["SPLIT_RATIO"] == 2.0 and rows[0]["EFFECT_DATE"] == "2026-02-01"

def test_manager_honorific_lazy():
    text = "聘任张三先生担任本基金基金经理；解聘李四女士的本基金基金经理职务。"
    rows = extract_events("FC100050", "基金经理变更公告", text)
    assert {(r["MANAGER_NAME"], r["CHANGE_TYPE"]) for r in rows} == {("张三", "新任"), ("李四", "离任")}
    text3 = "聘任欧阳明日担任本基金基金经理；解聘欧阳明日先生的基金经理职务。"
    rows3 = extract_events("FC100050", "基金经理变更公告", text3)
    assert {(r["MANAGER_NAME"], r["CHANGE_TYPE"]) for r in rows3} == {("欧阳明日", "新任"), ("欧阳明日", "离任")}

def test_digit_garbage_no_valueerror():
    rows = extract_events("FC140010", "费率调整公告", "管理费率由1.5.0%调整为1.2%。")
    assert rows == [{"FEE_TYPE": "其他", "OLD_RATE": None, "NEW_RATE": None, "CONFIDENCE": "LOW"}]
    rows2 = extract_events("FC200040", "基金份额拆分公告", "按1.5.0：1的比例进行份额拆分。")
    assert rows2[0]["ACTION_TYPE"] == "OTHER" and rows2[0]["CONFIDENCE"] == "LOW"

def test_fee_no_match_low_placeholder():
    rows = extract_events("FC140010", "费率调整公告", "本公司管理的其他基金费率情况一并说明。")
    assert len(rows) == 1 and rows[0]["FEE_TYPE"] == "其他" and rows[0]["CONFIDENCE"] == "LOW"
    assert rows[0]["OLD_RATE"] is None and rows[0]["NEW_RATE"] is None
    assert extract_events("FC140010", "基金日常申购赎回业务公告", "开放日常申购业务。") == []

def test_mgr_unknown_blocklist():
    # 真实语料调优升级(2026-12): 姓名前置+原因从句的离任句式("X因Y离任")可解析出
    # 姓名即 HIGH 逐姓名行 —— 旧版此处落 MEDIUM 待人工确认(原因从句干扰捕获)
    rows = extract_events("FC100050", "基金经理变更公告", "王某某因工作变动离任，赵六不再担任本基金基金经理职务。")
    assert {(r["MANAGER_NAME"], r["CHANGE_TYPE"], r["CONFIDENCE"]) for r in rows} == {
        ("王某某", "离任", "HIGH"), ("赵六", "离任", "HIGH")}


def test_mgr_table_layout_real_corpus():
    # 真实语料表格版式(增聘型 FC100050 主流, 归档 1434943/1616049 实测):
    # 标签行+值行相邻, 共同管理经理是留任者不是新任, 任职日期=变更生效日
    text = ("基金经理变更类型\n增聘基金经理\n新任基金经理姓名\n柳世庆\n"
            "共同管理本基金的其他基金经理姓名\n成雨轩\n2.新任基金经理的相关信息\n"
            "任职日期\n2026-02-10\n证券从业年限\n18 年")
    rows = extract_events("FC100050", "中欧远见两年定期开放混合型证券投资基金基金经理变更公告", text)
    assert {(r["MANAGER_NAME"], r["CHANGE_TYPE"], r["CONFIDENCE"]) for r in rows} == {
        ("柳世庆", "新任", "HIGH")}
    assert rows[0]["CHANGE_DATE"] == "2026-02-10"


# ---- 真实语料调优(2026-12 归档公告实测): PyMuPDF 文本空白原样保留 ----
# 表格单元格: 标签独占一行、值在相邻行; 日期/金额内部含空格("2026 年12 月14 日")
REAL_TABLE_DATES = (
    "权益登记日  \n2026 年12 月14 日 \n除息日  \n2026 年12 月14 日 \n"
    "现金红利发放日  \n2026 年12 月15 日 \n分红对象  \n全体持有人。"
)


def test_compact_table_cell_dates():
    # 标签与值分处相邻单元格 → 去空白 compact 后相邻可匹配
    rows = extract_events("FC130050", "收益分配公告", REAL_TABLE_DATES)
    r = rows[0]
    assert (r["RECORD_DATE"], r["EX_DATE"], r["PAY_DATE"]) == ("2026-12-14", "2026-12-14", "2026-12-15")
    assert r["CONFIDENCE"] == "MEDIUM"


def test_pay_date_fallback_honglikuan():
    # 真实语料: 无"红利发放日"标签, 只有划款句(日期内空格) → 红利款将于X兜底
    rows = extract_events("FC130050", "收益分配公告",
                          "2、现金红利款将于2026 年12 月16 日自本基金托管账户划出。")
    r = rows[0]
    assert r["PAY_DATE"] == "2026-12-16"
    assert r["RECORD_DATE"] is None and r["EX_DATE"] is None
    assert r["CONFIDENCE"] == "MEDIUM"


def test_reinvest_confirm_date_not_extracted():
    # 真实语料: 红利再投资确认日期不是分红字段 → 不得误提取为 RECORD/EX/PAY
    rows = extract_events("FC130050", "收益分配公告",
                          "本公司将于2026 年12 月15 日对红利再投资所产生的基金份额进行确认。")
    r = rows[0]
    assert r["RECORD_DATE"] is None and r["EX_DATE"] is None and r["PAY_DATE"] is None
    assert r["PER_UNIT_AMOUNT"] is None and r["CONFIDENCE"] == "LOW"


def test_compact_amount_families():
    # 每10份...所分配金额(真实语料句式, 金额内空格)
    rows = extract_events("FC130050", "收益分配公告", "金额或每10 份基金份额所分配金额0.5380 元等与本次分红相关事项不符的")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.0538
    # 每1份派发
    rows1 = extract_events("FC130050", "收益分配公告", "每份基金份额派发现金红利0.03 元。")
    assert rows1[0]["PER_UNIT_AMOUNT"] == 0.03
    # 每10份 与 每1份 并存 → per-N 优先
    rows2 = extract_events("FC130050", "收益分配公告",
                           "每10 份基金份额所分配金额0.5380 元。每份基金份额派发现金红利0.0538 元。")
    assert rows2[0]["PER_UNIT_AMOUNT"] == 0.0538


def test_compact_plan_cell_amount():
    # 真实分红公告表格: "本次分红方案（单位：元/10份基金份额）0.1070" → 每份 0.0107
    rows = extract_events("FC130050", "收益分配公告",
                          "本次分红方案（单位：元/10份基金份额） \n0.1070有关年度分红次数的说明")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.0107


def test_reit_total_allocation():
    # 公募REIT: 只披露总额(逗号分组), 无每份金额 → PER_UNIT_AMOUNT 保持 None + PARSE_NOTE 标注
    text = "行收益分配。本次拟分配人民币40,450,000.00 元，占截止基准日公募REITs 可供分配金额的比例。"
    rows = extract_events("FC130050", "收益分配公告", text)
    assert len(rows) == 1
    r = rows[0]
    assert r["PER_UNIT_AMOUNT"] is None
    assert "REIT总额分配" in r["PARSE_NOTE"]
    assert r["CONFIDENCE"] == "MEDIUM"


def test_manager_and_fee_compact():
    # 聘任/解聘 与 费率调整 在真实 PDF 里含空格/换行 → compact 后照常命中
    rows = extract_events("FC100050", "基金经理变更公告",
                          "经公司研究决定，聘 任 王 五 担任本基金基金经理；解 聘 赵 六 职务。")
    assert {(r["MANAGER_NAME"], r["CHANGE_TYPE"], r["CONFIDENCE"]) for r in rows} == {
        ("王五", "新任", "HIGH"), ("赵六", "离任", "HIGH")}
    fee_rows = extract_events("FC140010", "费率调整公告",
                              "本基金管理费年费率由 1.50%调整为\n1.20%；托管费年费率由0.25%调整为0.20%。")
    assert {(r["FEE_TYPE"], r["OLD_RATE"], r["NEW_RATE"]) for r in fee_rows} == {
        ("管理费", 1.5, 1.2), ("托管费", 0.25, 0.2)}


def test_real_pdf_dividend_extraction():
    """真实归档 PDF 哨兵(兴证全球分红公告 1644428): 表格日期跨行+金额在
    "分红方案(单位:元/10份基金份额)" 单元格 — 锚定 compact 匹配不回退。"""
    with fitz.open(str(FIX / "dividend_real.pdf")) as doc:
        text = "".join(pg.get_text() for pg in doc)
    rows = extract_events("FC130050", "收益分配公告", text)
    assert len(rows) == 1
    r = rows[0]
    assert r["DIVIDEND_TYPE"] == "CASH"
    assert r["RECORD_DATE"] == "2026-12-14"
    assert r["EX_DATE"] == "2026-12-14"
    assert r["PAY_DATE"] == "2026-12-15"
    assert r["PER_UNIT_AMOUNT"] == 0.0107
    assert r["CONFIDENCE"] == "MEDIUM"


# ---- 分红金额宽松阶梯(2026-12-21 实证 405 份空金额公告失败形态) ----

def test_plan_renbizhi_prefix():
    # 真实语料: "单位:"与"元/"之间有"人民币"(1487395 中欧红利智选) — 旧 _DIV_PLAN 卡死
    rows = extract_events("FC130050", "分红公告",
                          "本次下属分类基金分红方案（单位：人民币元/10份基金份额）0.1500.149")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.015  # 0.150/10

def test_plan_reit_suffix():
    # 真实语料: 份额后缀是"公募REITs份额"(1522643 华夏华电清洁能源REIT)
    rows = extract_events("FC130050", "收益分配公告",
                          "本次公募REITs分红方案（单位：元/10份公募REITs份额）1.0699")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.10699

def test_plan_fenpei_wording():
    # 真实语料: 措辞是"分配方案"非"分红方案"(1628780 方正富邦禾利)
    rows = extract_events("FC130050", "分红公告",
                          "本次下属基金分配方案（单位：元/10份基金份额）0.3680.337")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.0368

def test_plan_dash_placeholder_ascii():
    # 真实语料: 值单元格"--"占位后才是有值类别(1511007 新华安享惠金)
    rows = extract_events("FC130050", "分红公告",
                          "本次下属分级基金分红方案（单位：元/10份基金份额）--0.101")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.0101

def test_plan_dash_placeholder_ascii_single():
    # 真实语料: 单个"-"占位(1572407 交银双轮动)
    rows = extract_events("FC130050", "分红公告",
                          "本次下属分级基金分红方案（单位：元/10份基金份额）-0.0700")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.007

def test_plan_dash_placeholder_fullwidth():
    # 真实语料: 全角"－－"占位(1571846 富国国有企业债)
    rows = extract_events("FC130050", "分红公告",
                          "本次下属分级基金分红方案（单位：元/10份基金份额）－－0.016")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.0016

def test_plan_value_before_label():
    # 真实语料: 值跑到标签前(1541005 天弘鑫利, PyMuPDF 列序)
    rows = extract_events("FC130050", "分红公告",
                          "准日基金可供分配利润（单位：人民币元）423,840,599.18本次基金分红方案0.040（单位：元/10份基金份额）有关年度分红次数")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.004

def test_plan_net_value_in_window_guarded():
    # 护栏: 前向窗内净值(带"净值"上下文)必须跳过, 不得当方案值
    rows = extract_events("FC130050", "分红公告",
                          "基金份额净值（单位：元）1.0936本次下属基金分配方案（单位：元/10份基金份额）0.1070")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.0107  # 取 0.1070, 非 0.10936

def test_plan_no_anchor_valueless_sentinel():
    # 哨兵(1597992 华泰柏瑞联接形态): 单位短语断裂为"（单位：元"+值, /10份 丢失
    # → N 不可证 → 金额必须 None(宁可空不可错), 也不得抓净值/利润总额
    rows = extract_events("FC130050", "分红公告",
                          "利润（单位：元）33,077,023.57本次下属分级基金分红方案（单位：元0.05000.05000.0500华泰柏瑞中证红利低波动交易型开放式指数证券投资基金联接基金分红公告第4页共4页基金份额净值1.6541元")
    assert rows[0]["PER_UNIT_AMOUNT"] is None

def test_no_plan_low_placeholder_unchanged():
    # 哨兵: 无单位短语无散文金额 → LOW 占位, 金额 None(现行行为不变)
    rows = extract_events("FC130050", "分红公告", "基金份额净值1.0863元，运作正常。")
    assert rows[0]["PER_UNIT_AMOUNT"] is None and rows[0]["CONFIDENCE"] == "LOW"

def test_reit_total_amount_wei_relaxed():
    # 真实语料: "拟分配金额为人民币" — 旧模式要求"拟分配人民币"直连不命中
    text = "本次拟分配金额为人民币53,495,000.00元，占可供分配金额的99.9958%。本基金为公募REITs。"
    rows = extract_events("FC130050", "收益分配公告", text)
    assert rows[0]["PER_UNIT_AMOUNT"] is None  # 仅总额无每份, 不冒充
    assert "REIT总额分配" in rows[0]["PARSE_NOTE"]

def test_l1c_split_unit_n10():
    # 真实语料: N 与值交错断裂 "元/10" + "0.100" + "0.100" + "份"(1632439 海富通悦享)
    rows = extract_events("FC130050", "分红公告",
                          "本次下属分级基金分红方案（单位：元/100.1000.100份基金份额）注：")
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.01


PLAN_FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "dividend_plans"

def test_plan_fixtures_real_corpus():
    # 真实语料 fixture: (udid, 期望每份金额); 1597992 为"宁可空不可错"哨兵
    expected = {1487395: 0.015, 1522643: 0.10699, 1681230: 0.0385, 1628780: 0.0368,
                1511007: 0.0101, 1572407: 0.007, 1571846: 0.0016, 1541005: 0.004,
                1555636: 0.07889, 1544174: 0.002, 1632439: 0.01, 1597992: None}
    for udid, want in expected.items():
        text = (PLAN_FIXTURES / f"{udid}.txt").read_text(encoding="utf-8")
        rows = extract_events("FC130050", "分红公告", text)
        got = rows[0]["PER_UNIT_AMOUNT"]
        assert got == want, f"udid={udid}: want {want}, got {got}"
