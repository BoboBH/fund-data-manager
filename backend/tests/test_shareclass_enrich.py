"""shareclass_enrich 测试: 份额表富化(申赎状态/大额限额/费率), dev MySQL, 无 HTTP。

来源(均为本地表派生, client 仅按基线签名保留):
- 申赎状态: eid_bulletin FC190090/FC190100/FC190110 公告, UPLOAD_DATE >= 2026-01-01
  按日期升序重放(后到公告覆盖先前状态), PDF 正文规则提取单日限额; 无 PDF/扫描件
  空文本 → 标题关键词回落(标题不动限额, MAX_PURCHASE 仅来自正文)。
- 费率: eid_event_fee 按 FUND_CODE×FEE_TYPE 取 ANNOUNCE_DETAIL_ID 最大(=最新)
  事件的 NEW_RATE, 仅采 CONFIDENCE HIGH/MEDIUM。

哨兵与清理纪律: 份额行 CODE='ZSC001'~'ZSC003'(非真实 6 位码, 永不撞真实行),
公告行 UPLOAD_INFO_DETAIL_ID=999110~999115, 费率事件 ANNOUNCE_DETAIL_ID=
999201~999205, 前后按上述键条件 DELETE, 不触碰他行。

说明: enrich 是全表重算 — 测试运行会顺带把真实 FC190 公告的申赎状态写入真实
份额行(与生产重跑同口径的幂等派生数据, PDF 未归档时为标题口径); 正式
`shareclass-enrich` 重跑按正文口径覆盖, 不构成污染。
"""
import datetime as dt
from pathlib import Path

import pytest

from funddm.collectors.shareclass_enrich import (
    _extract_max_purchase, _subs_state, shareclass_enrich)
from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import t_bulletin, t_event_fee, t_shareclass

C1, C2, C3 = "ZSC001", "ZSC002", "ZSC003"
CODES = [C1, C2, C3]
BULL_IDS = [999110, 999111, 999112, 999113, 999114, 999115]
FEE_IDS = [999201, 999202, 999203, 999204, 999205]
TODAY = dt.date.today()


def _bull(udid, code, rc, title, udate, pdf_path=None):
    return {"UPLOAD_INFO_DETAIL_ID": udid, "UPLOAD_INFO_ID": 888110 + udid - 999110,
            "XBRL_INSTANCE_ID": None, "FUND_ID": "990100", "FUND_CODE": code,
            "FUND_SHORT_NAME": "测试份额", "ORGAN_NAME": "测试管理人", "REPORT_CODE": rc,
            "REPORT_NAME": title, "REPORT_DESC": None, "REPORT_YEAR": None,
            "UPLOAD_DATE": udate, "REPORT_SEND_DATE": None, "TABLE_NAME": "PDF",
            "CORRECTIONS_NUM": 0, "PDF_PATH": pdf_path, "XBRL_PATH": None, "FETCH_ID": None}


def _fee(udid, code, ftype, old, new, conf):
    return {"ANNOUNCE_DETAIL_ID": udid, "EID_FUND_ID": "990100", "FUND_CODE": code,
            "FUND_SHORT_NAME": "测试份额", "FEE_TYPE": ftype, "OLD_RATE": old,
            "NEW_RATE": new, "EFFECT_DATE": None, "CONFIDENCE": conf, "PARSE_NOTE": None}


def _make_pdf(path: Path, text: str | None) -> None:
    """生成测试用小 PDF(text=None → 空页, 模拟扫描件无文本层)。

    小号字体: 内置 CID 中文字体默认 11pt 下 ~46 字即溢出 A4 页宽被裁切,
    提取端丢尾; fontsize=7 保证整句落页内。"""
    import fitz
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    page = doc.new_page()
    if text:
        page.insert_text((40, 72), text, fontname="china-s", fontsize=7)
    doc.save(str(path))
    doc.close()


def _wipe(engine):
    with engine.begin() as c:
        c.execute(t_event_fee.delete().where(t_event_fee.c.ANNOUNCE_DETAIL_ID.in_(FEE_IDS)))
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_(BULL_IDS)))
        c.execute(t_shareclass.delete().where(t_shareclass.c.CODE.in_(CODES)))


def _seed_shareclass(engine):
    with engine.begin() as c:
        insert_rows(c, t_shareclass, [
            {"CODE": code, "EID_FUND_ID": "9901%02d" % (i + 1), "CLASS_CODE": "2030-1030",
             "NAME": "测试份额%s" % code[-1]}
            for i, code in enumerate(CODES)], ["NAME"])


@pytest.fixture
def clean_db():
    engine = get_engine()
    _wipe(engine)
    yield engine
    _wipe(engine)


def test_fee_latest_event_wins(clean_db):
    """费率: 每 FUND_CODE×FEE_TYPE 取 ANNOUNCE_DETAIL_ID 最大事件 NEW_RATE;
    LOW 置信度行不采; ENRICH_DATE 置当日。dev 库真实费率事件均为 LOW →
    fee_updated 恰由哨兵行贡献。"""
    engine = clean_db
    with engine.begin() as c:
        insert_rows(c, t_event_fee, [
            _fee(999201, C1, "管理费", 1.5, 1.2, "MEDIUM"),   # 较早 → 被 999202 覆盖
            _fee(999202, C1, "管理费", 1.2, 1.5, "MEDIUM"),   # 最新 → 生效
            _fee(999203, C1, "托管费", None, 0.25, "HIGH"),
            _fee(999204, C1, "销售服务费", None, 0.4, "LOW"),   # LOW → 不采
            _fee(999205, C1, "管理费", 1.5, 9.99, "LOW"),   # 更晚但 LOW → 不采
        ], ["OLD_RATE", "NEW_RATE", "EFFECT_DATE", "CONFIDENCE", "PARSE_NOTE"])
        _seed_shareclass(engine)

    r = shareclass_enrich(engine, client=None, data_root=".")
    assert r["status"] == "DONE" and r["error"] is None
    assert r["fee_updated"] >= 1

    with engine.begin() as c:
        row = c.execute(t_shareclass.select().where(t_shareclass.c.CODE == C1)).mappings().one()
    assert float(row["MGMT_FEE_RATE"]) == 1.5      # 最新 MEDIUM 事件胜出
    assert float(row["CUSTODY_FEE_RATE"]) == 0.25
    assert row["SALES_FEE_RATE"] is None           # 仅 LOW 行 → NULL
    assert row["MIN_PURCHASE"] is None             # 招募书二期解析, 恒 NULL
    assert row["ENRICH_DATE"] == TODAY


def test_subs_chronology_title_only(clean_db):
    """申赎: 无 PDF → 标题关键词口径; 多公告按日期升序重放, 后到覆盖先前状态。"""
    engine = clean_db
    with engine.begin() as c:
        insert_rows(c, t_bulletin, [
            # ZSC002: 仅一次暂停大额(无 PDF) → STOP_LARGE, 限额 NULL(标题不动限额)
            _bull(999111, C2, "FC190100", "测试份额ZSC002暂停大额申购业务的公告", "2026-03-05"),
            # ZSC003: 开放(02-01) → 暂停大额(03-01) → 恢复(03-10) → 终态 OPEN+清限额
            _bull(999114, C3, "FC190090", "测试份额ZSC003开放日常申购、赎回业务的公告", "2026-02-01"),
            _bull(999112, C3, "FC190100", "测试份额ZSC003暂停大额申购业务的公告", "2026-03-01"),
            _bull(999113, C3, "FC190110", "测试份额ZSC003恢复大额申购业务的公告", "2026-03-10"),
        ], ["PDF_PATH", "XBRL_PATH"])
        _seed_shareclass(engine)

    r = shareclass_enrich(engine, client=None, data_root=".")
    assert r["status"] == "DONE" and r["subs_updated"] >= 2

    with engine.begin() as c:
        rows = c.execute(t_shareclass.select().where(
            t_shareclass.c.CODE.in_([C2, C3]))).mappings().all()
    by = {row["CODE"]: row for row in rows}
    assert by[C2]["SUBS_STATUS"] == "STOP_LARGE"
    assert by[C2]["SUBS_STATUS_DATE"] == dt.date(2026, 3, 5)
    assert by[C2]["MAX_PURCHASE"] is None
    assert by[C3]["SUBS_STATUS"] == "OPEN"          # 恢复公告(03-10)覆盖暂停(03-01)
    assert by[C3]["SUBS_STATUS_DATE"] == dt.date(2026, 3, 10)
    assert by[C3]["MAX_PURCHASE"] is None           # 恢复清空限额
    for row in rows:
        assert row["ENRICH_DATE"] == TODAY
        assert row["MGMT_FEE_RATE"] is None         # 无费率事件 → 费率列不动


def test_pdf_text_max_purchase(clean_db, tmp_path):
    """PDF 正文口径: 万元→元(×10000); 扫描件空文本回落标题(限额 NULL)。"""
    engine = clean_db
    root = tmp_path / "raw"
    _make_pdf(root / "document_pdf" / "999115.pdf",
              "根据基金合同及有关规定，本基金自2026年4月2日起暂停大额申购，"
              "单日单个基金账户累计申购金额不得超过10万元。")
    _make_pdf(root / "document_pdf" / "999112.pdf", None)  # 空页(扫描件模拟)
    with engine.begin() as c:
        insert_rows(c, t_bulletin, [
            _bull(999115, C2, "FC190100", "测试份额ZSC002调整大额申购业务的公告", "2026-04-01",
                  pdf_path="document_pdf/999115.pdf"),  # 正文含暂停大额句+限额
            _bull(999112, C3, "FC190100", "测试份额ZSC003暂停大额申购业务的公告", "2026-03-01",
                  pdf_path="document_pdf/999112.pdf"),
        ], ["PDF_PATH", "XBRL_PATH"])
        _seed_shareclass(engine)

    r = shareclass_enrich(engine, client=None, data_root=str(root))
    assert r["status"] == "DONE"

    with engine.begin() as c:
        rows = c.execute(t_shareclass.select().where(
            t_shareclass.c.CODE.in_([C2, C3]))).mappings().all()
    by = {row["CODE"]: row for row in rows}
    # 标题"调整大额"语义不明, 但正文明确"暂停...不得超过10万元" → 正文关键词定状态+限额
    assert by[C2]["SUBS_STATUS"] == "STOP_LARGE"
    assert float(by[C2]["MAX_PURCHASE"]) == 100000.0
    assert by[C2]["SUBS_STATUS_DATE"] == dt.date(2026, 4, 1)
    # 空文本 PDF → 标题回落: 状态 STOP_LARGE, 限额 NULL
    assert by[C3]["SUBS_STATUS"] == "STOP_LARGE"
    assert by[C3]["MAX_PURCHASE"] is None


def test_code_not_in_shareclass_ignored(clean_db):
    """FUND_CODE 不在份额表 → 不更新不报错; 申购费/赎回费类型不映射费率列。"""
    engine = clean_db
    with engine.begin() as c:
        insert_rows(c, t_bulletin, [
            _bull(999110, "ZZZ999", "FC190100", "测试份额Z999暂停大额申购业务的公告", "2026-03-05"),
        ], ["PDF_PATH", "XBRL_PATH"])
        insert_rows(c, t_event_fee, [
            _fee(999201, "ZZZ999", "申购费", 1.5, 1.0, "HIGH"),   # 类型不映射 + 代码不在表
        ], ["OLD_RATE", "NEW_RATE", "EFFECT_DATE", "CONFIDENCE", "PARSE_NOTE"])
        _seed_shareclass(engine)

    r = shareclass_enrich(engine, client=None, data_root=".")
    assert r["status"] == "DONE" and r["error"] is None
    with engine.begin() as c:  # 哨兵份额行无任何来源 → 富化列全 NULL
        row = c.execute(t_shareclass.select().where(t_shareclass.c.CODE == C1)).mappings().one()
    assert row["SUBS_STATUS"] is None and row["MGMT_FEE_RATE"] is None
    assert row["ENRICH_DATE"] is None


def test_subs_only_keeps_foreign_fees(clean_db):
    """申赎重放不洗掉无费率事件代码的既有费率: 费率列与 gaiyao-refresh(概要解析)
    共有, 只有费率事件源的代码才写费率列 —— 申赎命中但无事件的代码, 既有
    MGMT/SALES_FEE_RATE(如概要解析值)保持原样, 仅申赎列与 ENRICH_DATE 刷新。"""
    engine = clean_db
    with engine.begin() as c:
        insert_rows(c, t_shareclass, [
            {"CODE": C1, "EID_FUND_ID": "990101", "CLASS_CODE": "-", "NAME": "测试A",
             "MGMT_FEE_RATE": 0.35, "CUSTODY_FEE_RATE": 0.10, "SALES_FEE_RATE": 0.20},
        ], ["NAME", "MGMT_FEE_RATE", "CUSTODY_FEE_RATE", "SALES_FEE_RATE"])
        insert_rows(c, t_bulletin, [
            _bull(999111, C1, "FC190100", "测试份额ZSC001暂停大额申购业务的公告", "2026-03-05"),
        ], ["PDF_PATH", "XBRL_PATH"])

    r = shareclass_enrich(engine, client=None, data_root=".")
    assert r["status"] == "DONE" and r["subs_updated"] >= 1 and r["fee_updated"] == 0

    with engine.begin() as c:
        row = c.execute(t_shareclass.select().where(t_shareclass.c.CODE == C1)).mappings().one()
    assert row["SUBS_STATUS"] == "STOP_LARGE" and row["ENRICH_DATE"] == TODAY
    assert float(row["MGMT_FEE_RATE"]) == 0.35          # 概要解析费率不被清空
    assert float(row["CUSTODY_FEE_RATE"]) == 0.10
    assert float(row["SALES_FEE_RATE"]) == 0.20


def test_state_rules_units():
    """纯规则单元: 万元/元两模式、逗号分组、标题语义门禁(调整/开放赎回不动状态)。"""
    # 限额提取(compact 文本)
    assert _extract_max_purchase("单日单个基金账户累计申购金额不得超过10万元") == 100000.0
    assert _extract_max_purchase("累计申购金额不得超过1,000万元") == 10000000.0
    assert _extract_max_purchase("单日单个基金账户累计申购金额不超过50万元") == 500000.0
    assert _extract_max_purchase("单日单个基金账户累计申购金额不得超过50000元") == 50000.0
    assert _extract_max_purchase("暂无限额表述") is None
    # 状态语义: (status, max) 元组或 None(不动状态)
    assert _subs_state("FC190100", "暂停大额申购公告", "") == ("STOP_LARGE", None)
    assert _subs_state("FC190100", "暂停申购业务的公告", "") == ("STOP", None)  # 全停
    assert _subs_state("FC190100", "恢复大额申购业务的公告", "") == ("OPEN", None)
    assert _subs_state("FC190100", "调整大额申购业务的公告", "") is None  # 方向不明不冒标
    assert _subs_state("FC190110", "恢复申购业务的公告", "") == ("OPEN", None)
    assert _subs_state("FC190090", "开放日常申购、赎回业务的公告", "") == ("OPEN", None)
    assert _subs_state("FC190090", "开放赎回及转换转出业务的公告", "") is None  # 纯赎回开放
    # 正文关键词优先于标题(标题"调整", 正文"暂停")
    assert _subs_state("FC190100", "调整大额申购业务的公告", "本基金暂停大额申购") == ("STOP_LARGE", None)


def test_models_mirror_covers_shareclass():
    """镜像锁: 0006 ALTER 8 列与 models 双侧登记(追加在 TIMESTAMP 审计列后,
    与物理列序一致)。"""
    from tests.test_models_mirror import _parse_tables
    expected = ["ID", "CODE", "EID_FUND_ID", "CLASS_CODE", "NAME", "SHARE_SEQ",
                "EXCHANGE", "INCEPTION_DATE", "TIME_ADD", "TIME_UPDATE",
                "MGMT_FEE_RATE", "CUSTODY_FEE_RATE", "SALES_FEE_RATE", "SUBS_STATUS",
                "SUBS_STATUS_DATE", "MAX_PURCHASE", "MIN_PURCHASE", "ENRICH_DATE"]
    assert _parse_tables()["eid_fund_shareclass_info"] == expected
    assert [c.name for c in t_shareclass.columns] == expected
