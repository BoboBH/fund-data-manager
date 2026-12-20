"""EmDivPipeline 测试: 合成响应体(哨兵码 ZZ 段/哨兵年份 9999), dev 库隔离无真站。

年份哨兵 9999: 与真实回补年份(2000-2030)永无交集, scope/raw 路径/行清理安全。
"""
import json
from decimal import Decimal

import sqlalchemy as sa

from funddm.db.engine import get_engine
from funddm.db.models import t_crawl_batch, t_raw_fetch
from funddm.em.client import EmFetchResult
from funddm.em.div import EmDivPipeline
from funddm.raw_store import RawStore

BASE = "https://fund.eastmoney.com"
YEAR = 9999  # 哨兵年份


def _body(rows, total_pages=1, cur=1):
    return ('var pageinfo = [' + str(total_pages) + ', 100, ' + str(cur) + ']; '
            'var jjfh_data=' + json.dumps(rows, ensure_ascii=False) + ';').encode("utf-8")


def _row(code, rec, ex, amt, pay, flag=""):
    return [code, "哨兵基金" + code, rec, ex, amt, pay, flag]


# 页1: 除息日在远未来(恒新于水位线); 页2: 2020 老日期(恒旧于水位线)
ROWS_P1 = [_row("ZZ0001", "2099-12-25", "2099-12-28", "0.051", "2099-12-29"),
           _row("ZZ0002", "2099-12-22", "2099-12-23", "1.0", "2099-12-24")]
ROWS_P2 = [_row("ZZ0003", "2020-01-02", "2020-01-02", "0.037", "2020-01-06")]


class FakeDivClient:
    """按 (year, page) 返回预制体; 越界取用即断言失败(验证水位线停页)。"""
    def __init__(self, bodies):
        self.bodies = bodies
        self.calls = []

    def get(self, path, params=None):
        key = (int(params["year"]), int(params["page"]))
        self.calls.append((path, dict(params)))
        if key not in self.bodies:
            raise AssertionError(f"unexpected fetch: {key}")
        return EmFetchResult(self.bodies[key], 200, "text/javascript", BASE + path)


class S:
    request_timeout = 30
    backoff_base = 0.0


def _clean(engine):
    with engine.begin() as c:
        c.execute(sa.text("DELETE FROM em_fund_div WHERE FUND_CODE LIKE 'ZZ%'"))
        c.execute(t_crawl_batch.delete().where(
            t_crawl_batch.c.DOMAIN == "em_div_pipeline",
            t_crawl_batch.c.SCOPE_JSON.like("%9999%")))
        c.execute(t_raw_fetch.delete().where(
            t_raw_fetch.c.DOMAIN == "eastmoney",
            t_raw_fetch.c.RAW_PATH.like("%/div/9999/%")))


def test_div_daily_watermark_stops(tmp_path):
    engine = get_engine()
    _clean(engine)
    bodies = {(YEAR, 1): _body(ROWS_P1, total_pages=3),
              (YEAR, 2): _body(ROWS_P2, total_pages=3, cur=2)}
    stats = EmDivPipeline(engine, FakeDivClient(bodies), RawStore(str(tmp_path)), S
                          ).run([YEAR], lookback_days=10)
    assert stats["status"] == "DONE", stats
    assert stats["requests"] == 2  # 页2 全旧于水位线 → 停, 页3 不取
    assert stats["rows"] == 3
    with engine.connect() as c:
        rows = c.execute(sa.text(
            "SELECT FUND_CODE, EX_DATE, RECORD_DATE, PAY_DATE, PER_UNIT_DIV, SOURCE_YEAR "
            "FROM em_fund_div WHERE FUND_CODE LIKE 'ZZ%'")).all()
    by_code = {r[0]: r for r in rows}
    assert str(by_code["ZZ0001"][1]) == "2099-12-28"
    assert by_code["ZZ0001"][4] == Decimal("0.051")  # DECIMAL(20,8) 回读尾零无关, 按值比较
    assert by_code["ZZ0001"][5] == YEAR
    assert str(by_code["ZZ0003"][1]) == "2020-01-02"


def test_div_odku_idempotent(tmp_path):
    engine = get_engine()
    _clean(engine)
    bodies = {(YEAR, 1): _body(ROWS_P1, total_pages=3),
              (YEAR, 2): _body(ROWS_P2, total_pages=3, cur=2)}
    pipe = EmDivPipeline(engine, FakeDivClient(bodies), RawStore(str(tmp_path)), S)
    pipe.run([YEAR], lookback_days=10)
    pipe.run([YEAR], lookback_days=10)  # 同 scope 批次复用, 重跑不增殖
    with engine.connect() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM em_fund_div "
                              "WHERE FUND_CODE LIKE 'ZZ%'")).scalar()
        ncat = c.execute(sa.text("SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                                 "WHERE RAW_PATH LIKE '%/div/9999/%'")).scalar()
    assert n == 3
    assert ncat == 2


def test_div_backfill_no_watermark(tmp_path):
    engine = get_engine()
    _clean(engine)
    bodies = {(YEAR, 1): _body(ROWS_P1, total_pages=2),
              (YEAR, 2): _body(ROWS_P2, total_pages=2, cur=2)}
    stats = EmDivPipeline(engine, FakeDivClient(bodies), RawStore(str(tmp_path)), S
                          ).run([YEAR], lookback_days=0)  # 回补模式: 无水位线, 翻到页尾
    assert stats["status"] == "DONE"
    assert stats["requests"] == 2
    assert stats["rows"] == 3


def test_div_year_without_data_done_zero(tmp_path):
    engine = get_engine()
    _clean(engine)
    # 该年无数据: jjfh_data 缺省 → 0 行 DONE
    stats = EmDivPipeline(engine, FakeDivClient({(YEAR, 1): b"var pageinfo = [1, 100, 1];"}),
                          RawStore(str(tmp_path)), S).run([YEAR], lookback_days=0)
    assert stats["status"] == "DONE"
    assert stats["rows"] == 0


def test_div_page2_fail_isolated(tmp_path):
    engine = get_engine()
    _clean(engine)

    class Flaky(FakeDivClient):
        def get(self, path, params=None):
            if int(params["page"]) == 2:
                raise RuntimeError("fake network failure")
            return super().get(path, params)

    bodies = {(YEAR, 1): _body(ROWS_P1, total_pages=3),
              (YEAR, 2): _body(ROWS_P2, total_pages=3, cur=2)}
    stats = EmDivPipeline(engine, Flaky(bodies), RawStore(str(tmp_path)), S
                          ).run([YEAR], lookback_days=0)
    assert stats["status"] == "FAILED"
    assert stats["pages_failed"] == ["9999/p2"]
    with engine.connect() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM em_fund_div "
                              "WHERE FUND_CODE LIKE 'ZZ%'")).scalar()
        err = c.execute(sa.text("SELECT ERROR_MSG FROM eid_crawl_batch "
                                "WHERE DOMAIN='em_div_pipeline' "
                                "AND SCOPE_JSON LIKE '%\"years\": [9999]%'")).scalar()
    assert n == 2            # 页1已入库不回滚
    assert err and "pages failed" in err


def test_div_year1_fail_year2_continues(tmp_path):
    engine = get_engine()
    _clean(engine)
    # years 传反序验证 sorted(实际处理序 9998→9999): 9998 无任何预制体 → 年首页1
    # 取用即 AssertionError → 记账转下一年; 9999 单页(total_pages=1)页1 成功收年。
    stats = EmDivPipeline(engine,
                          FakeDivClient({(9999, 1): _body(ROWS_P1, total_pages=1)}),
                          RawStore(str(tmp_path)), S).run([9999, 9998], lookback_days=0)
    assert stats["status"] == "FAILED"
    assert stats["pages_failed"] == ["9998/p1"]           # 9999 成功, 9998 首页炸
    assert stats["rows"] == 2                             # 9999 页1 已入库
