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
    assert row["EX_DATE"] is not None and row["DIVIDEND_TYPE"] == "CASH"
    with engine.begin() as c:  # cleanup
        c.execute(t_event_dividend.delete().where(t_event_dividend.c.ANNOUNCE_DETAIL_ID == 999002))
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID == 999002))
