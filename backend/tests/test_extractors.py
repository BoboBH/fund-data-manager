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
