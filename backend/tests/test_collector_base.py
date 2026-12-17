import hashlib
import json

import sqlalchemy as sa
from sqlalchemy import func, select

from funddm.collectors.base import PagedCollector
from funddm.db.engine import get_engine
from funddm.db.models import t_crawl_batch, t_raw_fetch, t_endpoint_health
from funddm.db.dao import insert_rows
from funddm.eid.client import FetchResult
from funddm.raw_store import RawStore

PAGES = [{"iTotalDisplayRecords": 2, "aaData": [{"a": 1}, {"a": 2}]},
         {"iTotalDisplayRecords": 2, "aaData": []}]

BASE_URL = "https://eid.csrc.gov.cn"

class DemoCollector(PagedCollector):
    domain = "misc"
    endpoint = "/fund/disclose/fake.do"
    def scope(self): return {"mode": "demo"}
    def fetch_page(self, cursor):
        start = (cursor or {}).get("start", 0)
        self._last_params = {"start": start}  # 契约: 业务参数供登记 PARAM_JSON/PARAM_SHA256
        payload = PAGES[1 if start >= 2 else 0]
        nxt = None if start >= 2 else {"start": start + 2}
        return payload, nxt
    def handle_page(self, payload, page_meta): self.handled.append(page_meta["rel_path"])

class BoomOnPage2Collector(DemoCollector):
    def fetch_page(self, cursor):
        if (cursor or {}).get("start", 0) >= 2:
            raise RuntimeError("server exploded")
        return super().fetch_page(cursor)

class StuckCursorCollector(DemoCollector):
    """fetch_page 永远返回同一游标(空页未推进 start 的典型形状) → 基类无进展守卫必须止损。"""
    def fetch_page(self, cursor):
        self._last_params = {"start": (cursor or {}).get("start", 0), "tick": len(self.handled)}
        return PAGES[0], {"start": 1}  # 恒定游标, 永不推进

class FakeResp:
    """无 _last_result 属性 → 走重序列化回退, 保证 fake client 可用。"""
    def get_json(self, path, params=None): return PAGES[0]
    def get(self, path, params=None): raise AssertionError("base 不应直接用 client")

class RawClient(FakeResp):
    """模拟 EidClient.get_json 的 _last_result 缓存: 原始字节与重序列化产物刻意不同。"""
    def __init__(self, raw: bytes):
        self._last_result = FetchResult(raw, 200, "application/json;charset=UTF-8",
                                        BASE_URL + "/fund/disclose/fake.do")

def _clean(engine):
    with engine.begin() as c:
        c.execute(t_raw_fetch.delete().where(t_raw_fetch.c.DOMAIN == "misc"))
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "misc"))
        c.execute(t_endpoint_health.delete().where(t_endpoint_health.c.DOMAIN == "misc"))

def _mk(col_cls, tmp_path, client=FakeResp()):
    engine = get_engine()
    _clean(engine)  # 每个测试先清 misc 域残留(含上一测试留下的 BACKOFF_UNTIL 行)
    col = col_cls(client=client, store=RawStore(str(tmp_path)), engine=engine, settings=None)
    col.handled = []
    col.settings = type("S", (), {"base_url": BASE_URL})()
    return col, engine

def test_paged_run(tmp_path):
    col, engine = _mk(DemoCollector, tmp_path)
    stats = col.run()
    assert stats["requests"] == 2 and stats["rows"] == 2 and stats["status"] == "DONE"
    assert len(col.handled) == 2
    assert all(p.startswith("misc/page_") for p in col.handled)  # rel_path 带 domain 前缀
    # _last_params 契约: 两页参数不同 → 两条独立登记行, RAW_PATH/PARAM_SHA256 均不重合
    with engine.connect() as c:
        rows = c.execute(select(t_raw_fetch.c.RAW_PATH, t_raw_fetch.c.PARAM_SHA256)
                         .where(t_raw_fetch.c.DOMAIN == "misc").order_by(t_raw_fetch.c.ID)).fetchall()
    assert len(rows) == 2
    assert rows[0][0] != rows[1][0] and rows[0][1] != rows[1][1]

def test_raw_first_stores_server_bytes(tmp_path):
    col, engine = _mk(DemoCollector, tmp_path, client=RawClient(
        b'{"aaData":[{"a":1},{"a":2}],"iTotalDisplayRecords":2}'))  # 键序/空白 ≠ json.dumps
    stats = col.run()
    assert stats["status"] == "DONE"
    stored = (tmp_path / "misc" / "page_000000.json").read_bytes()
    assert stored == b'{"aaData":[{"a":1},{"a":2}],"iTotalDisplayRecords":2}'  # 落盘字节 == 响应捕获字节
    with engine.connect() as c:
        row = c.execute(select(t_raw_fetch.c.CONTENT_SHA256, t_raw_fetch.c.CONTENT_BYTES,
                               t_raw_fetch.c.HTTP_STATUS, t_raw_fetch.c.CONTENT_TYPE)
                        .where(t_raw_fetch.c.DOMAIN == "misc").order_by(t_raw_fetch.c.ID)).mappings().first()
    raw = stored
    assert row["CONTENT_SHA256"] == hashlib.sha256(raw).hexdigest()
    assert row["CONTENT_BYTES"] == len(raw)
    assert row["HTTP_STATUS"] == 200 and row["CONTENT_TYPE"].startswith("application/json")

def test_run_failed_preserves_cursor(tmp_path):
    col, engine = _mk(BoomOnPage2Collector, tmp_path)
    stats = col.run()
    assert stats["status"] == "FAILED" and "server exploded" in stats["error"]
    assert len(col.handled) == 1  # 首页已处理, 第二页抛错
    with engine.connect() as c:
        row = c.execute(select(t_crawl_batch.c.STATUS, t_crawl_batch.c.ERROR_MSG,
                               t_crawl_batch.c.CURSOR_JSON)
                        .where(t_crawl_batch.c.DOMAIN == "misc")).mappings().one()
    assert row["STATUS"] == "FAILED" and "server exploded" in row["ERROR_MSG"]
    assert json.loads(row["CURSOR_JSON"]) == {"start": 2}  # 游标停在最后已提交页, 可续采
    with engine.connect() as c:
        n = c.execute(select(func.count()).select_from(t_raw_fetch)
                      .where(t_raw_fetch.c.DOMAIN == "misc")).scalar()
    assert n == 1  # 首页登记已随事务提交
    assert (tmp_path / "misc" / "page_000000.json").exists()

def test_finish_failure_does_not_propagate(tmp_path, monkeypatch):
    def boom(conn, batch_id, status, error=None):
        raise RuntimeError("mysql gone away")
    monkeypatch.setattr("funddm.db.dao.finish_batch", boom)
    col, engine = _mk(DemoCollector, tmp_path)
    stats = col.run()  # 不得向外抛异常
    assert stats["status"] == "FAILED"  # 终态未落库 → 不得伪装 DONE
    assert "gone away" in stats["error"]

def test_no_progress_cursor_stops(tmp_path):
    """回归: 游标原样返回 → 旧逻辑无限循环; 修复后同游标即止损。
    页面事务(登记/落库/_update_cursor)在止损前照常提交。"""
    col, engine = _mk(StuckCursorCollector, tmp_path)
    stats = col.run()
    assert stats["status"] == "DONE" and stats["requests"] == 2  # 首页正常 + 第二次同游标即止
    assert len(col.handled) == 2
    with engine.connect() as c:
        row = c.execute(select(t_crawl_batch.c.CURSOR_JSON)
                        .where(t_crawl_batch.c.DOMAIN == "misc")).mappings().one()
    assert json.loads(row["CURSOR_JSON"]) == {"start": 1}  # 游标簿记保留原样(可人工排查)

def test_backoff_skip(tmp_path):
    import datetime as dt
    col, engine = _mk(DemoCollector, tmp_path)
    with engine.begin() as c:
        insert_rows(c, t_endpoint_health, [{"DOMAIN": "misc", "ENDPOINT": "/fund/disclose/fake.do",
                     "LAST_SUCCESS_AT": None, "LAST_FAILURE_AT": dt.datetime.now(),
                     "CONSECUTIVE_FAILURES": 3,
                     "BACKOFF_UNTIL": dt.datetime.now() + dt.timedelta(hours=1),
                     "NOTES": "test"}], ["LAST_FAILURE_AT", "CONSECUTIVE_FAILURES", "BACKOFF_UNTIL", "NOTES"])
    stats = col.run()
    assert stats["status"] == "SKIPPED_BACKOFF" and stats["requests"] == 0
    assert col.handled == []  # 未建批次、未抓取
    with engine.connect() as c:
        n = c.execute(select(func.count()).select_from(t_crawl_batch)
                      .where(t_crawl_batch.c.DOMAIN == "misc")).scalar()
    assert n == 0  # 退避门控在批次创建之前, 不留批次行
