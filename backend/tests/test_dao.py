import pytest
from sqlalchemy import func, select
from funddm.db.engine import get_engine
from funddm.db.models import t_fund_nav, t_crawl_batch
from funddm.db.dao import insert_rows, get_or_create_batch, update_batch_cursor, finish_batch

# 隔离纪律(2026-12-20 事故后收紧): 键一律用 ZZ 哨兵值 — 历史 bug: 用真实基金键
# EID_FUND_ID='88'(050004 博时精选混合)做删除/插入, 每跑一次 pytest 即清空该基金
# 真实净值行。哨兵键与真站键空间(数字 < 10 万)无碰撞。
NAV = [{"EID_FUND_ID": "ZZF88", "FUND_CODE": "ZZ0004", "CLASS_CODE": "2030-1030",
        "VALUATION_DATE": "2026-12-16", "SHARE_NAV": 1.234, "TOTAL_NAV": 5.678,
        "ASSET_NAV": None, "GAIN_PER": 0.5, "GAIN_PER_WAN": None,
        "SEVEN_DAY_YIELD": None, "UPLOAD_DATE": "2026-12-16", "FETCH_ID": 1}]

@pytest.fixture()
def conn():
    engine = get_engine()
    with engine.begin() as c:
        yield c

def test_upsert_idempotent(conn):
    conn.execute(t_fund_nav.delete().where(t_fund_nav.c.EID_FUND_ID == "ZZF88"))  # 条件删除,仅测试键
    rows = [{**NAV[0]}]  # 不改动模块级 NAV
    insert_rows(conn, t_fund_nav, rows, update_cols=["SHARE_NAV", "TOTAL_NAV", "FETCH_ID"])
    rows[0]["SHARE_NAV"] = 9.999
    insert_rows(conn, t_fund_nav, rows, update_cols=["SHARE_NAV", "TOTAL_NAV", "FETCH_ID"])
    rows = conn.execute(select(t_fund_nav.c.SHARE_NAV).where(t_fund_nav.c.EID_FUND_ID == "ZZF88")).fetchall()
    assert len(rows) == 1 and float(rows[0][0]) == 9.999

def test_batch_lifecycle(conn):
    conn.execute(t_crawl_batch.delete().where(t_crawl_batch.c.SCOPE_JSON.like('%"mode": "test"%')))
    b = get_or_create_batch(conn, "test", {"mode": "test"})
    assert b["STATUS"] == "RUNNING"
    b2 = get_or_create_batch(conn, "test", {"mode": "test"})  # 同 scope 复用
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

def test_failed_batch_resumed(conn):
    conn.execute(t_crawl_batch.delete().where(t_crawl_batch.c.SCOPE_JSON.like('%"mode": "resume_test"%')))
    b = get_or_create_batch(conn, "test", {"mode": "resume_test"})
    update_batch_cursor(conn, b["BATCH_ID"], {"page": 5}, rows_done=150, requests_done=2)
    finish_batch(conn, b["BATCH_ID"], "FAILED", error="boom")
    b3 = get_or_create_batch(conn, "test", {"mode": "resume_test"})  # FAILED → 显式续采
    assert b3["BATCH_ID"] == b["BATCH_ID"] and b3["STATUS"] == "RUNNING"
    assert b3["CURSOR_JSON"] == '{"page": 5}' and b3["ERROR_MSG"] is None

def test_done_batch_reactivated_reset(conn):
    conn.execute(t_crawl_batch.delete().where(t_crawl_batch.c.SCOPE_JSON.like('%"mode": "retest"%')))
    b = get_or_create_batch(conn, "test", {"mode": "retest"})
    update_batch_cursor(conn, b["BATCH_ID"], {"page": 9}, rows_done=90, requests_done=9)
    finish_batch(conn, b["BATCH_ID"], "DONE")
    b2 = get_or_create_batch(conn, "test", {"mode": "retest"})  # DONE → ODKU 重激活同一行并清零簿记
    assert b2["BATCH_ID"] == b["BATCH_ID"] and b2["STATUS"] == "RUNNING"
    assert b2["CURSOR_JSON"] is None
    row = conn.execute(select(t_crawl_batch.c.FINISHED_AT, t_crawl_batch.c.ERROR_MSG,
                              t_crawl_batch.c.ROWS_DONE, t_crawl_batch.c.REQUESTS_DONE).where(
        t_crawl_batch.c.BATCH_ID == b["BATCH_ID"])).mappings().one()
    assert row["FINISHED_AT"] is None and row["ERROR_MSG"] is None
    assert row["ROWS_DONE"] == 0 and row["REQUESTS_DONE"] == 0

def test_insert_rows_chunking(conn):
    conn.execute(t_fund_nav.delete().where(t_fund_nav.c.EID_FUND_ID == "ZZF88"))  # 条件删除,仅测试键
    n = 501  # 500 + 1, 覆盖 chunk 边界
    base = {"EID_FUND_ID": "ZZF88", "FUND_CODE": "ZZ0004", "SHARE_NAV": 1.0,
            "TOTAL_NAV": 1.0, "ASSET_NAV": None, "GAIN_PER": 0.1, "GAIN_PER_WAN": None,
            "SEVEN_DAY_YIELD": None, "UPLOAD_DATE": None, "FETCH_ID": 1}
    rows = [{**base, "CLASS_CODE": f"2030-{i:04d}", "VALUATION_DATE": "2026-12-16"}
            for i in range(n)]
    del rows[0]["GAIN_PER"]  # 键集不齐 → 归一化应补 None, 而非静默丢列/报错
    insert_rows(conn, t_fund_nav, rows, update_cols=["SHARE_NAV", "FETCH_ID"])
    cnt = conn.execute(select(func.count()).select_from(t_fund_nav).where(
        t_fund_nav.c.EID_FUND_ID == "ZZF88")).scalar()
    assert cnt == n
    g1 = conn.execute(select(t_fund_nav.c.GAIN_PER).where(
        t_fund_nav.c.EID_FUND_ID == "ZZF88", t_fund_nav.c.CLASS_CODE == "2030-0001")).scalar()
    assert g1 is not None and float(g1) == 0.1  # 归一化: 同 chunk 后续行的键不得被静默丢弃
    for r in rows:
        r["SHARE_NAV"] = 7.5
    insert_rows(conn, t_fund_nav, rows, update_cols=["SHARE_NAV", "FETCH_ID"])
    mn, mx = conn.execute(select(func.min(t_fund_nav.c.SHARE_NAV),
                                 func.max(t_fund_nav.c.SHARE_NAV)).where(
        t_fund_nav.c.EID_FUND_ID == "ZZF88")).one()
    assert float(mn) == float(mx) == 7.5  # 全部 501 行(含第二个 chunk 首行)均被 ODKU 更新
    conn.execute(t_fund_nav.delete().where(t_fund_nav.c.EID_FUND_ID == "ZZF88"))  # 条件清理,保持 dev 库整洁


def test_upsert_row_missing_update_col_key(conn):
    """update_cols 提及但 row 缺键 → 安全网就地补 None: INSERT 列表含该列,
    ODKU 别名可解析(修复前 Unknown column 'new.SEVEN_DAY_YIELD' 1054 报错),
    行落库且该列为 NULL。"""
    conn.execute(t_fund_nav.delete().where(t_fund_nav.c.EID_FUND_ID == "ZZF88"))  # 条件删除,仅测试键
    row = {"EID_FUND_ID": "ZZF88", "FUND_CODE": "ZZ0004", "CLASS_CODE": "2030-1030",
           "VALUATION_DATE": "2026-12-17", "SHARE_NAV": 1.234, "TOTAL_NAV": 5.678,
           "UPLOAD_DATE": "2026-12-17", "FETCH_ID": 1}  # 故意缺 SEVEN_DAY_YIELD 键
    insert_rows(conn, t_fund_nav, [row], update_cols=["SHARE_NAV", "SEVEN_DAY_YIELD"])
    got = conn.execute(select(t_fund_nav.c.SEVEN_DAY_YIELD).where(
        t_fund_nav.c.EID_FUND_ID == "ZZF88")).fetchall()
    assert len(got) == 1 and got[0][0] is None  # 行在库, update 缺键列落 NULL
    conn.execute(t_fund_nav.delete().where(t_fund_nav.c.EID_FUND_ID == "ZZF88"))  # 条件清理,仅测试键
