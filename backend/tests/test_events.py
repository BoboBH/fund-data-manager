"""parse_recent_events 测试: 无 PDF 场景(标题规则)直打真 dev 库, 断言前均按
ANNOUNCE_DETAIL_ID 定界清理/查询, 不受真站冒烟已入库存量的干扰。"""
import datetime as dt

import sqlalchemy as sa

from funddm.collectors.events import parse_recent_events
from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import t_bulletin, t_event_manager

BULL = {"UPLOAD_INFO_DETAIL_ID": 999001, "UPLOAD_INFO_ID": 888001, "XBRL_INSTANCE_ID": None,
        "FUND_ID": "10781", "FUND_CODE": "863001", "FUND_SHORT_NAME": "测试基金",
        "ORGAN_NAME": "测试管理人", "REPORT_CODE": "FC100050",
        "REPORT_NAME": "测试基金基金经理变更公告", "REPORT_DESC": None, "REPORT_YEAR": None,
        "UPLOAD_DATE": None, "REPORT_SEND_DATE": None, "TABLE_NAME": "PDF",
        "CORRECTIONS_NUM": 0, "PDF_PATH": None, "XBRL_PATH": None, "FETCH_ID": 1}


def test_manager_event_low_confidence_inserted():
    engine = get_engine()
    bull = {**BULL, "UPLOAD_DATE": dt.date.today().isoformat()}  # Date 列, since 过滤在 SQL 层
    with engine.begin() as c:
        c.execute(t_event_manager.delete().where(t_event_manager.c.ANNOUNCE_DETAIL_ID == 999001))
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID == 999001))
        insert_rows(c, t_bulletin, [bull], ["PDF_PATH", "XBRL_PATH"])  # ODKU 列集不可为空

    class C:
        def get(self, path, params=None):
            raise AssertionError("无 PDF 不应发起下载")

    r = parse_recent_events(engine, C(), lookback_days=7)
    assert r["status"] == "DONE" and r["events"] >= 1
    with engine.begin() as c:
        rows = c.execute(sa.text("SELECT MANAGER_NAME, CHANGE_TYPE, CONFIDENCE, ANNOUNCE_DETAIL_ID "
                                 "FROM eid_event_manager WHERE ANNOUNCE_DETAIL_ID=999001")).mappings().all()
    assert rows and rows[0]["CONFIDENCE"] == "LOW" and rows[0]["ANNOUNCE_DETAIL_ID"] == 999001
    # 幂等: 再跑一次不翻倍(先删后插)
    parse_recent_events(engine, C(), lookback_days=7)
    with engine.begin() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM eid_event_manager "
                              "WHERE ANNOUNCE_DETAIL_ID=999001")).scalar()
    assert n == len(rows)
    with engine.begin() as c:  # cleanup: 勿在 dev 库残留假公告(真站 events-parse 会扫到)
        c.execute(t_event_manager.delete().where(t_event_manager.c.ANNOUNCE_DETAIL_ID == 999001))
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID == 999001))


def test_dividend_sentinel_date():
    # FC130050 分红公告,标题/正文(无PDF)都无日期 → EX_DATE 占位 1000-01-01
    engine = get_engine()
    from funddm.db.models import t_event_dividend
    bull = {**BULL, "UPLOAD_INFO_DETAIL_ID": 999002, "UPLOAD_INFO_ID": 888002,
            "REPORT_CODE": "FC130050", "REPORT_NAME": "测试基金分红公告",
            "UPLOAD_DATE": dt.date.today().isoformat()}
    with engine.begin() as c:
        c.execute(t_event_dividend.delete().where(t_event_dividend.c.ANNOUNCE_DETAIL_ID == 999002))
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID == 999002))
        insert_rows(c, t_bulletin, [bull], ["PDF_PATH", "XBRL_PATH"])  # ODKU 列集不可为空

    class C:
        def get(self, path, params=None):
            raise AssertionError("no download expected")

    r = parse_recent_events(engine, C(), lookback_days=7)
    assert r["status"] == "DONE" and r["events"] >= 1
    with engine.begin() as c:
        row = c.execute(sa.text("SELECT EX_DATE, DIVIDEND_TYPE, CONFIDENCE FROM eid_event_dividend "
                                "WHERE ANNOUNCE_DETAIL_ID=999002")).mappings().one()
    assert row["EX_DATE"] == dt.date(1000, 1, 1)  # Date 列回读为 date; 哨兵占位精确到值
    assert row["DIVIDEND_TYPE"] == "CASH"
    with engine.begin() as c:  # cleanup
        c.execute(t_event_dividend.delete().where(t_event_dividend.c.ANNOUNCE_DETAIL_ID == 999002))
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID == 999002))


def test_poison_announcement_skipped_window_continues():
    """毒公告排首(FUND_ID=None → EID_FUND_ID NOT NULL 违例)不头阻塞窗口:
    status 仍 DONE, failed 台账记 (udid, 摘要), 后续好公告照常入库。
    (毒公告的 DELETE 与 INSERT 同事务 → 回滚后不残留半行; 公告索引行本身
     已入库不回滚 — 与真站链路一致, 公告行由 bulletin-daily 负责。)"""
    engine = get_engine()
    from funddm.db.models import t_event_dividend
    poison = {**BULL, "UPLOAD_INFO_DETAIL_ID": 999003, "UPLOAD_INFO_ID": 888003,
              "FUND_ID": None, "REPORT_CODE": "FC130050",
              "REPORT_NAME": "测试基金分红公告(毒)", "UPLOAD_DATE": dt.date.today().isoformat()}
    good = {**BULL, "UPLOAD_INFO_DETAIL_ID": 999004, "UPLOAD_INFO_ID": 888004,
            "REPORT_NAME": "测试基金基金经理变更公告B", "UPLOAD_DATE": dt.date.today().isoformat()}
    with engine.begin() as c:  # 预清理: 毒公告的索引行会持久入库, 上轮残留必须先清
        c.execute(t_event_dividend.delete().where(t_event_dividend.c.ANNOUNCE_DETAIL_ID == 999003))
        c.execute(t_event_manager.delete().where(t_event_manager.c.ANNOUNCE_DETAIL_ID == 999004))
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_([999003, 999004])))
        insert_rows(c, t_bulletin, [poison, good], ["PDF_PATH", "XBRL_PATH"])

    class C:
        def get(self, path, params=None):
            raise AssertionError("no download expected")

    r = parse_recent_events(engine, C(), lookback_days=7)
    assert r["status"] == "DONE" and r["events"] >= 1
    assert len(r["failed"]) == 1
    uid, msg = r["failed"][0]
    assert uid == 999003 and msg and "EID_FUND_ID" in msg  # NOT NULL 违例摘要留痕
    with engine.begin() as c:
        m = c.execute(sa.text("SELECT CONFIDENCE FROM eid_event_manager "
                              "WHERE ANNOUNCE_DETAIL_ID=999004")).mappings().all()
        d = c.execute(sa.text("SELECT COUNT(*) FROM eid_event_dividend "
                              "WHERE ANNOUNCE_DETAIL_ID=999003")).scalar()
    assert m and m[0]["CONFIDENCE"] == "LOW"  # 好公告(毒公告之后)正常入库
    assert d == 0  # 毒公告事件行回滚无残留
    with engine.begin() as c:  # cleanup(含毒公告的 dividend 行与索引行)
        c.execute(t_event_dividend.delete().where(t_event_dividend.c.ANNOUNCE_DETAIL_ID == 999003))
        c.execute(t_event_manager.delete().where(t_event_manager.c.ANNOUNCE_DETAIL_ID == 999004))
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_([999003, 999004])))


def test_fee_event_effect_date_none():
    """FC140010 费率公告: extract_events 不产出生效日 → 组装时补 EFFECT_DATE=None。
    修复前该键缺失使 INSERT 列表缺列, ODKU 别名 new.EFFECT_DATE 无法解析(实证 1054),
    整公告入库失败; 修复后行正常落库。标题含"费率" → LOW 占位行 FEE_TYPE=其他。"""
    engine = get_engine()
    from funddm.db.models import t_event_fee
    bull = {**BULL, "UPLOAD_INFO_DETAIL_ID": 999005, "UPLOAD_INFO_ID": 888005,
            "REPORT_CODE": "FC140010", "REPORT_NAME": "测试基金费率调整公告",
            "UPLOAD_DATE": dt.date.today().isoformat()}
    with engine.begin() as c:
        c.execute(t_event_fee.delete().where(t_event_fee.c.ANNOUNCE_DETAIL_ID == 999005))
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID == 999005))
        insert_rows(c, t_bulletin, [bull], ["PDF_PATH", "XBRL_PATH"])  # ODKU 列集不可为空

    class C:
        def get(self, path, params=None):
            raise AssertionError("no download expected")

    r = parse_recent_events(engine, C(), lookback_days=7)
    assert r["status"] == "DONE" and r["events"] >= 1
    with engine.begin() as c:
        row = c.execute(sa.text("SELECT FEE_TYPE, CONFIDENCE, EFFECT_DATE FROM eid_event_fee "
                                "WHERE ANNOUNCE_DETAIL_ID=999005")).mappings().one()
    assert row["FEE_TYPE"] == "其他" and row["CONFIDENCE"] == "LOW"
    assert row["EFFECT_DATE"] is None  # 行在库且生效日为 NULL — 修复成立的直接证据
    with engine.begin() as c:  # cleanup: 勿在 dev 库残留假公告(真站 events-parse 会扫到)
        c.execute(t_event_fee.delete().where(t_event_fee.c.ANNOUNCE_DETAIL_ID == 999005))
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID == 999005))


def test_reit_total_note_lands_in_db(monkeypatch):
    """REIT 总额分配(真实语料句式): 提取器不给 PER_UNIT_AMOUNT, 只给 PARSE_NOTE 注释
    (REIT总额分配 total=...元) — 组装层必须保留提取器注释(title 注释拼接), 否则
    总额信息入库即丢。无日期 → EX_DATE 落哨兵占位 1000-01-01。PDF 文本桩替代真实下载。"""
    import funddm.collectors.events as ev_mod
    from funddm.db.models import t_event_dividend
    reit_text = ("行收益分配。本次拟分配人民币40,450,000.00 元，占截止基准日"
                 "公募REITs 可供分配金额的比例。")
    monkeypatch.setattr(ev_mod, "_pdf_text", lambda *a, **k: reit_text)
    engine = get_engine()
    bull = {**BULL, "UPLOAD_INFO_DETAIL_ID": 999006, "UPLOAD_INFO_ID": 888006,
            "REPORT_CODE": "FC130050", "REPORT_NAME": "测试REIT收益分配公告",
            "PDF_PATH": "stub.pdf", "UPLOAD_DATE": dt.date.today().isoformat()}
    with engine.begin() as c:
        c.execute(t_event_dividend.delete().where(t_event_dividend.c.ANNOUNCE_DETAIL_ID == 999006))
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID == 999006))
        insert_rows(c, t_bulletin, [bull], ["PDF_PATH", "XBRL_PATH"])

    class C:
        def get(self, path, params=None):
            raise AssertionError("no download expected")

    r = parse_recent_events(engine, C(), lookback_days=7)
    assert r["status"] == "DONE" and r["events"] >= 1
    with engine.begin() as c:
        row = c.execute(sa.text("SELECT PER_UNIT_AMOUNT, EX_DATE, CONFIDENCE, PARSE_NOTE "
                                "FROM eid_event_dividend WHERE ANNOUNCE_DETAIL_ID=999006")).mappings().one()
    assert row["PER_UNIT_AMOUNT"] is None  # 总额绝不冒充每份金额(每份需份额数, ETL侧计算)
    assert row["CONFIDENCE"] == "MEDIUM"
    assert "REIT总额分配 total=40450000.0元" in row["PARSE_NOTE"]
    assert "title=测试REIT收益分配公告" in row["PARSE_NOTE"]  # 原有 title 注释保留
    assert row["EX_DATE"] == dt.date(1000, 1, 1)  # 无日期 → 哨兵占位
    with engine.begin() as c:  # cleanup: 勿在 dev 库残留假公告(真站 events-parse 会扫到)
        c.execute(t_event_dividend.delete().where(t_event_dividend.c.ANNOUNCE_DETAIL_ID == 999006))
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID == 999006))
