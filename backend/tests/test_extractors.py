from funddm.eid.extractors import extract_events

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
    rows = extract_events("FC100050", "基金经理变更公告", "王某某因工作变动离任，赵六不再担任本基金基金经理职务。")
    assert rows[0]["CONFIDENCE"] == "MEDIUM" and rows[0]["MANAGER_NAME"] == "待人工确认"
