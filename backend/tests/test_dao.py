import pytest
from sqlalchemy import select
from funddm.db.engine import get_engine
from funddm.db.models import t_fund_nav, t_crawl_batch
from funddm.db.dao import insert_rows, get_or_create_batch, update_batch_cursor, finish_batch

NAV = [{"EID_FUND_ID": "88", "FUND_CODE": "050004", "CLASS_CODE": "2030-1030",
        "VALUATION_DATE": "2026-12-16", "SHARE_NAV": 1.234, "TOTAL_NAV": 5.678,
        "ASSET_NAV": None, "GAIN_PER": 0.5, "GAIN_PER_WAN": None,
        "SEVEN_DAY_YIELD": None, "UPLOAD_DATE": "2026-12-16", "FETCH_ID": 1}]

@pytest.fixture()
def conn():
    engine = get_engine()
    with engine.begin() as c:
        yield c

def test_upsert_idempotent(conn):
    conn.execute(t_fund_nav.delete().where(t_fund_nav.c.EID_FUND_ID == "88"))  # 条件删除,仅测试键
    insert_rows(conn, t_fund_nav, NAV, update_cols=["SHARE_NAV", "TOTAL_NAV", "FETCH_ID"])
    NAV[0]["SHARE_NAV"] = 9.999
    insert_rows(conn, t_fund_nav, NAV, update_cols=["SHARE_NAV", "TOTAL_NAV", "FETCH_ID"])
    rows = conn.execute(select(t_fund_nav.c.SHARE_NAV).where(t_fund_nav.c.EID_FUND_ID == "88")).fetchall()
    assert len(rows) == 1 and float(rows[0][0]) == 9.999

def test_batch_lifecycle(conn):
    conn.execute(t_crawl_batch.delete().where(t_crawl_batch.c.SCOPE_JSON.like('%"mode": "test"%')))
    b = get_or_create_batch(conn, "nav_snapshot", {"mode": "test"})
    assert b["STATUS"] == "RUNNING"
    b2 = get_or_create_batch(conn, "nav_snapshot", {"mode": "test"})  # 同 scope 复用
    assert b2["BATCH_ID"] == b["BATCH_ID"]
    update_batch_cursor(conn, b["BATCH_ID"], {"start": 300}, rows_done=300, requests_done=1)
    row = conn.execute(select(t_crawl_batch.c.CURSOR_JSON, t_crawl_batch.c.ROWS_DONE,
                              t_crawl_batch.c.REQUESTS_DONE).where(
        t_crawl_batch.c.BATCH_ID == b["BATCH_ID"])).mappings().one()
    assert row["CURSOR_JSON"] == '{"start": 300}' and row["ROWS_DONE"] == 300 and row["REQUESTS_DONE"] == 1
    finish_batch(conn, b["BATCH_ID"], "DONE")
    st = conn.execute(select(t_crawl_batch.c.STATUS).where(
        t_crawl_batch.c.BATCH_ID == b["BATCH_ID"])).scalar()
    assert st == "DONE"
