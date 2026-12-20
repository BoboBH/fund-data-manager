"""EmNavPipeline 测试: fake client + fixture 哨兵化, dev 库隔离无真站。

哨兵纪律(test_test_hygiene / dev-db-test-isolation): fixture 真实 6 位基金码
按首见序映射 ZZ0001.. 段后重建响应体; nav 批次日哨兵 2099-01-01 使 scope/
raw 路径/行清理都与真实运行(真实日期)无交集, 清理无 TIME_ADD 依赖也安全。
"""
import json
import pathlib

import sqlalchemy as sa

from funddm.db.engine import get_engine
from funddm.db.models import t_crawl_batch, t_raw_fetch
from funddm.em.client import EmFetchResult
from funddm.em.nav import EmNavPipeline
from funddm.em.parsers import parse_nav_body
from funddm.raw_store import RawStore

BASE = "https://fund.eastmoney.com"
FIXTURE_BYTES = pathlib.Path(__file__).parent.joinpath(
    "fixtures/em_nav_sample.txt").read_bytes()
PULL_DATE = "2099-01-01"  # 哨兵批次日

# fixture 哨兵化: 真实基金码 → ZZ0001.. 段; pages 钳 2(fake client 两页翻完)
_parsed = parse_nav_body(FIXTURE_BYTES)
_seen: dict[str, str] = {}
for _r in _parsed["rows"]:
    if _r[0] not in _seen:
        _seen[_r[0]] = f"ZZ{len(_seen) + 1:04d}"
    _r[0] = _seen[_r[0]]
SENTINEL_CODES = sorted(_seen.values())
SHOWDAY = _parsed["showday"]  # ["2026-12-18","2026-12-17"]


def _body(rows, pages=2):
    return ('var db={datas:' + json.dumps(rows, ensure_ascii=False)
            + ',record:"' + str(len(rows)) + '",pages:"' + str(pages)
            + '",curpage:"1",showday:["' + SHOWDAY[0] + '","' + SHOWDAY[1] + '"]}'
            ).encode("utf-8")


PAGE1 = _body(_parsed["rows"], pages=2)
PAGE_EMPTY = _body([], pages=2)


class FakeNavClient:
    """按页号返回预制体; fail_pages 里的页号抛 RuntimeError(模拟网络失败)。"""
    def __init__(self, bodies, fail_pages=()):
        self.bodies = bodies
        self.fail_pages = set(fail_pages)
        self.calls = []

    def get(self, path, params=None):
        page_no = int(params["page"].split(",")[0])
        self.calls.append((path, dict(params)))
        if page_no in self.fail_pages:
            raise RuntimeError("fake network failure")
        return EmFetchResult(self.bodies.get(page_no, PAGE_EMPTY), 200,
                             "text/javascript", BASE + path)


class S:
    request_timeout = 30
    backoff_base = 0.0


def _clean(engine):
    with engine.begin() as c:
        c.execute(sa.text("DELETE FROM em_fund_nav WHERE FUND_CODE LIKE 'ZZ%' "
                          "AND PULL_DATE='2099-01-01'"))
        c.execute(t_crawl_batch.delete().where(
            t_crawl_batch.c.DOMAIN == "em_nav_pipeline",
            t_crawl_batch.c.SCOPE_JSON.like("%2099-01-01%")))
        c.execute(t_raw_fetch.delete().where(
            t_raw_fetch.c.DOMAIN == "eastmoney",
            t_raw_fetch.c.RAW_PATH.like("%/nav/2099-01-01/%")))


def _mk(tmp_path, engine, bodies, fail_pages=()):
    return EmNavPipeline(engine, FakeNavClient(bodies, fail_pages),
                         RawStore(str(tmp_path)), S)


def test_nav_run_upserts(tmp_path):
    engine = get_engine()
    _clean(engine)
    stats = _mk(tmp_path, engine, {1: PAGE1, 2: PAGE_EMPTY}).run(pull_date=PULL_DATE)
    assert stats["status"] == "DONE", stats
    assert stats["requests"] == 2
    assert stats["rows"] == 3                            # stats 只计主行
    with engine.connect() as c:
        rows = c.execute(sa.text(
            "SELECT FUND_CODE, VAL_DATE, PULL_DATE, UNIT_NAV, SUBS_STATUS, PRE_UNIT_NAV "
            "FROM em_fund_nav WHERE PULL_DATE='2099-01-01'")).all()
    main = {r[0]: r for r in rows if str(r[1]) == SHOWDAY[0]}   # 当日主行
    prev = {r[0]: r for r in rows if str(r[1]) == SHOWDAY[1]}   # 前日列转行
    assert set(main) == set(SENTINEL_CODES) == set(prev)        # 3 主 + 3 前, 两净值日齐
    assert str(main["ZZ0001"][2]) == PULL_DATE
    assert all(r[3] is not None for r in main)                  # 主行 UNIT_NAV 全有值
    # 前日行: UNIT_NAV=主行 PRE_UNIT_NAV; 状态/前日列恒 NULL(源站无前日口径)
    assert prev["ZZ0001"][3] == main["ZZ0001"][5]
    assert all(r[4] is None and r[5] is None for r in prev.values())


def test_nav_run_odku_idempotent(tmp_path):
    engine = get_engine()
    _clean(engine)
    pipe = _mk(tmp_path, engine, {1: PAGE1, 2: PAGE_EMPTY})
    pipe.run(pull_date=PULL_DATE)
    stats2 = pipe.run(pull_date=PULL_DATE)  # 同 scope 批次复用, 行/目录 ODKU 不增殖
    assert stats2["status"] == "DONE"
    with engine.connect() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM em_fund_nav "
                              "WHERE PULL_DATE='2099-01-01'")).scalar()
        ncat = c.execute(sa.text("SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                                 "WHERE RAW_PATH LIKE '%/nav/2099-01-01/%'")).scalar()
    assert n == 6   # 3 主行 + 3 前日行, 双 run ODKU 不增殖
    assert ncat == 2  # 两页各一行


def test_nav_page2_fail_isolated(tmp_path):
    engine = get_engine()
    _clean(engine)
    stats = _mk(tmp_path, engine, {1: PAGE1}, fail_pages=(2,)).run(pull_date=PULL_DATE)
    assert stats["status"] == "FAILED"
    assert stats["pages_failed"] == [2]
    with engine.connect() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM em_fund_nav "
                              "WHERE PULL_DATE='2099-01-01'")).scalar()
        err = c.execute(sa.text("SELECT ERROR_MSG FROM eid_crawl_batch "
                                "WHERE DOMAIN='em_nav_pipeline' "
                                "AND SCOPE_JSON LIKE '%2099-01-01%'")).scalar()
    assert n == 6            # 页1已入库不回滚(3 主行 + 3 前日行)
    assert err and "pages failed" in err


def test_nav_page1_bad_body_aborts(tmp_path):
    engine = get_engine()
    _clean(engine)
    stats = _mk(tmp_path, engine, {1: b"var r = [];"}).run(pull_date=PULL_DATE)
    assert stats["status"] == "FAILED"
    assert stats["rows"] == 0
    with engine.connect() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM em_fund_nav "
                              "WHERE PULL_DATE='2099-01-01'")).scalar()
    assert n == 0


def test_nav_pages_scalar_corrupt_aborts(tmp_path):
    engine = get_engine()
    _clean(engine)
    # record=3 → 期望 ceil(3/500)=1(容忍到2); pages=99 远超 → 护栏炸批
    bad = ('var db={datas:' + json.dumps(_parsed["rows"], ensure_ascii=False)
           + ',record:"3",pages:"99",curpage:"1",showday:["' + SHOWDAY[0]
           + '","' + SHOWDAY[1] + '"]}').encode("utf-8")
    stats = _mk(tmp_path, engine, {1: bad}).run(pull_date=PULL_DATE)
    assert stats["status"] == "FAILED"
    assert stats["rows"] == 0
    assert "pages scalar inconsistent" in (stats["error"] or "")


def test_nav_consecutive_fail_breaker(tmp_path):
    engine = get_engine()
    _clean(engine)
    # 过守恒护栏的 6 页批次(record=2200 → ceil=5, pages=6=期望+1): 页2/3/4 三连毒页
    # 熔断, 页5/6 不再尝试(无熔断则 calls=6)
    deep = ('var db={datas:' + json.dumps(_parsed["rows"], ensure_ascii=False)
            + ',record:"2200",pages:"6",curpage:"1",showday:["' + SHOWDAY[0]
            + '","' + SHOWDAY[1] + '"]}').encode("utf-8")
    pipe = _mk(tmp_path, engine, {1: deep}, fail_pages=(2, 3, 4))
    stats = pipe.run(pull_date=PULL_DATE)
    assert stats["status"] == "FAILED"
    assert stats["pages_failed"] == [2, 3, 4]     # 3 连毒页熔断, 页5+不再取
    assert len(pipe.client.calls) == 4            # 页1成功 + 页2/3/4尝试
