"""EmSplitPipeline 测试: 合成响应体(哨兵码 ZZ 段/哨兵年份 9999), dev 库隔离无真站。

年份哨兵 9999: 与真实回补年份(2000-2030)永无交集, scope/raw 路径/行清理安全。
"""
import json

import sqlalchemy as sa

from funddm.db.engine import get_engine
from funddm.db.models import t_crawl_batch, t_raw_fetch
from funddm.em.client import EmFetchResult
from funddm.em.split import EmSplitPipeline
from funddm.raw_store import RawStore

BASE = "https://fund.eastmoney.com"
YEAR = 9999  # 哨兵年份


def _body(rows, total_pages=1, cur=1):
    return ('var pageinfo = [' + str(total_pages) + ', 100, ' + str(cur) + ']; '
            'var jjcf_data=' + json.dumps(rows, ensure_ascii=False) + ';').encode("utf-8")


def _row(code, name, date, stype, ratio, extra=""):
    return [code, name, date, stype, ratio, extra]


# 页1: 拆分日在远未来(恒新于水位线); 页2: 2020 老日期(恒旧于水位线)
ROWS_P1 = [_row("ZZ0001", "哨兵基金A", "2099-12-20", "份额分拆", 2.0),
           _row("ZZ0002", "哨兵基金B", "2099-12-18", "份额折算", "暂未披露", "5")]
ROWS_P2 = [_row("ZZ0003", "哨兵基金C", "2020-01-02", "份额分拆", 3.0)]


class FakeSplitClient:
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
        c.execute(sa.text("DELETE FROM em_fund_split WHERE FUND_CODE LIKE 'ZZ%'"))
        c.execute(t_crawl_batch.delete().where(
            t_crawl_batch.c.DOMAIN == "em_split_pipeline",
            t_crawl_batch.c.SCOPE_JSON.like("%9999%")))
        c.execute(t_raw_fetch.delete().where(
            t_raw_fetch.c.DOMAIN == "eastmoney",
            t_raw_fetch.c.RAW_PATH.like("%/split/9999/%")))


def test_split_daily_watermark_stops(tmp_path):
    engine = get_engine()
    _clean(engine)
    bodies = {(YEAR, 1): _body(ROWS_P1, total_pages=3),
              (YEAR, 2): _body(ROWS_P2, total_pages=3, cur=2)}
    stats = EmSplitPipeline(engine, FakeSplitClient(bodies), RawStore(str(tmp_path)), S
                            ).run([YEAR], lookback_days=10)
    assert stats["status"] == "DONE", stats
    assert stats["requests"] == 2  # 页2 全旧于水位线 → 停, 页3 不取
    assert stats["rows"] == 3
    with engine.connect() as c:
        rows = c.execute(sa.text(
            "SELECT FUND_CODE, SPLIT_DATE, SPLIT_TYPE, SPLIT_RATIO, EXTRA_TEXT, SOURCE_YEAR "
            "FROM em_fund_split WHERE FUND_CODE LIKE 'ZZ%'")).all()
    by_code = {r[0]: r for r in rows}
    assert str(by_code["ZZ0001"][1]) == "2099-12-20"
    assert by_code["ZZ0001"][2] == "份额分拆" and float(by_code["ZZ0001"][3]) == 2.0
    assert by_code["ZZ0002"][3] is None and by_code["ZZ0002"][4] == "5"  # 暂未披露→NULL+附加位留痕
    assert by_code["ZZ0003"][5] == YEAR


def test_split_odku_idempotent(tmp_path):
    engine = get_engine()
    _clean(engine)
    bodies = {(YEAR, 1): _body(ROWS_P1, total_pages=3),
              (YEAR, 2): _body(ROWS_P2, total_pages=3, cur=2)}
    pipe = EmSplitPipeline(engine, FakeSplitClient(bodies), RawStore(str(tmp_path)), S)
    pipe.run([YEAR], lookback_days=10)
    pipe.run([YEAR], lookback_days=10)  # 同 scope 批次复用, 重跑不增殖
    with engine.connect() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM em_fund_split "
                              "WHERE FUND_CODE LIKE 'ZZ%'")).scalar()
        ncat = c.execute(sa.text("SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                                 "WHERE RAW_PATH LIKE '%/split/9999/%'")).scalar()
    assert n == 3
    assert ncat == 2


def test_split_backfill_no_watermark(tmp_path):
    engine = get_engine()
    _clean(engine)
    bodies = {(YEAR, 1): _body(ROWS_P1, total_pages=2),
              (YEAR, 2): _body(ROWS_P2, total_pages=2, cur=2)}
    stats = EmSplitPipeline(engine, FakeSplitClient(bodies), RawStore(str(tmp_path)), S
                            ).run([YEAR], lookback_days=0)  # 回补模式: 无水位线, 翻到页尾
    assert stats["status"] == "DONE"
    assert stats["requests"] == 2
    assert stats["rows"] == 3


def test_split_year_without_data_done_zero(tmp_path):
    engine = get_engine()
    _clean(engine)
    # 该年无数据: jjcf_data 缺省 → 0 行 DONE
    stats = EmSplitPipeline(engine, FakeSplitClient({(YEAR, 1): b"var pageinfo = [1, 100, 1];"}),
                            RawStore(str(tmp_path)), S).run([YEAR], lookback_days=0)
    assert stats["status"] == "DONE"
    assert stats["rows"] == 0


def test_split_page2_fail_isolated(tmp_path):
    engine = get_engine()
    _clean(engine)

    class Flaky(FakeSplitClient):
        def get(self, path, params=None):
            if int(params["page"]) == 2:
                raise RuntimeError("fake network failure")
            return super().get(path, params)

    bodies = {(YEAR, 1): _body(ROWS_P1, total_pages=3),
              (YEAR, 2): _body(ROWS_P2, total_pages=3, cur=2)}
    stats = EmSplitPipeline(engine, Flaky(bodies), RawStore(str(tmp_path)), S
                            ).run([YEAR], lookback_days=0)
    assert stats["status"] == "FAILED"
    assert stats["pages_failed"] == ["9999/p2"]
    with engine.connect() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM em_fund_split "
                              "WHERE FUND_CODE LIKE 'ZZ%'")).scalar()
        err = c.execute(sa.text("SELECT ERROR_MSG FROM eid_crawl_batch "
                                "WHERE DOMAIN='em_split_pipeline' "
                                "AND SCOPE_JSON LIKE '%\"years\": [9999]%'")).scalar()
    assert n == 2            # 页1已入库不回滚
    assert err and "pages failed" in err


def test_split_same_uk_odku_overwrites(tmp_path):
    # 同基金同日同类型重跑: 比例从暂未披露→披露, ODKU 以最新覆盖
    engine = get_engine()
    _clean(engine)
    bodies1 = {(YEAR, 1): _body([_row("ZZ0001", "哨兵基金A", "2099-12-20", "份额分拆", "暂未披露")])}
    bodies2 = {(YEAR, 1): _body([_row("ZZ0001", "哨兵基金A", "2099-12-20", "份额分拆", 2.5)])}
    EmSplitPipeline(engine, FakeSplitClient(bodies1), RawStore(str(tmp_path)), S).run([YEAR])
    EmSplitPipeline(engine, FakeSplitClient(bodies2), RawStore(str(tmp_path)), S).run([YEAR])
    with engine.connect() as c:
        r = c.execute(sa.text("SELECT SPLIT_RATIO FROM em_fund_split "
                              "WHERE FUND_CODE='ZZ0001'")).scalar()
    assert float(r) == 2.5


def test_split_backfill_all_no_year(tmp_path, monkeypatch):
    """全量回补(无 year 过滤): 源端完整视图单遍爬取, SOURCE_YEAR 从拆分日推导。
    2026-12-22 对账实证: 按年爬取的 year 过滤与拆分日不完全对齐(缺 96 行
    分级基金折算/分拆), 无 year 视图为权威完整集。"""
    engine = get_engine()
    _clean(engine)
    p1 = {"iTotalDisplayRecords": 3, "aaData": [
        _row("ZZ0001", "哨兵基金A", "2020-01-02", "份额分拆", 2.0),
        _row("ZZ0002", "哨兵基金B", "2021-03-05", "份额折算", "暂未披露", "5")]}
    p2 = {"iTotalDisplayRecords": 3, "aaData": [
        _row("ZZ0003", "哨兵基金C", "2019-07-07", "份额分拆", 3.0)]}
    # pageinfo: 2 页 × 100 行/页; 无 year 参数
    def _bodyb(rows, page):
        return ('var pageinfo = [2, 100, ' + str(page) + ']; '
                'var jjcf_data=' + json.dumps(rows, ensure_ascii=False) + ';').encode("utf-8")

    bodies = [_bodyb(p1["aaData"], 1), _bodyb(p2["aaData"], 2)]

    class FakeAllClient:
        def __init__(self, bodies):
            self.bodies = bodies
            self.calls = []

        def get(self, path, params=None):
            self.calls.append(dict(params))
            page = int(params["page"])
            return EmFetchResult(self.bodies[page - 1], 200, "text/javascript", BASE + path)

    fc = FakeAllClient(bodies)
    from funddm.em.split import em_split_backfill_all
    stats = em_split_backfill_all(engine, fc, RawStore(str(tmp_path)), S)
    assert stats["status"] == "DONE", stats
    assert stats["rows"] == 3 and stats["requests"] == 2
    assert fc.calls[0]["year"] == "" and fc.calls[1]["page"] == "2"
    with engine.connect() as c:
        rows = c.execute(sa.text("SELECT FUND_CODE, SOURCE_YEAR FROM em_fund_split "
                                 "WHERE FUND_CODE LIKE 'ZZ%' ORDER BY FUND_CODE")).all()
    assert [(r[0], r[1]) for r in rows] == [("ZZ0001", 2020), ("ZZ0002", 2021), ("ZZ0003", 2019)]
