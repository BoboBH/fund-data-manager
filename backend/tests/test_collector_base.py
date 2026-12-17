import json
from funddm.collectors.base import PagedCollector
from funddm.db.engine import get_engine
from funddm.db.models import t_crawl_batch, t_raw_fetch, t_endpoint_health
from funddm.db.dao import insert_rows
from funddm.raw_store import RawStore

PAGES = [{"iTotalDisplayRecords": 2, "aaData": [{"a": 1}, {"a": 2}]},
         {"iTotalDisplayRecords": 2, "aaData": []}]

class DemoCollector(PagedCollector):
    domain = "misc"
    endpoint = "/fund/disclose/fake.do"
    def scope(self): return {"mode": "demo"}
    def fetch_page(self, cursor):
        start = (cursor or {}).get("start", 0)
        payload = PAGES[1 if start >= 2 else 0]
        nxt = None if start >= 2 else {"start": start + 2}
        return payload, nxt
    def handle_page(self, payload, page_meta): self.handled.append(page_meta["rel_path"])

class FakeResp:
    def get_json(self, path, params=None): return PAGES[0]
    def get(self, path, params=None): raise AssertionError("base 不应直接用 client")

def _clean(engine):
    with engine.begin() as c:
        c.execute(t_raw_fetch.delete().where(t_raw_fetch.c.DOMAIN == "misc"))
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "misc"))
        c.execute(t_endpoint_health.delete().where(t_endpoint_health.c.DOMAIN == "misc"))

def test_paged_run(tmp_path):
    engine = get_engine(); _clean(engine)
    col = DemoCollector(client=FakeResp(), store=RawStore(str(tmp_path)), engine=engine, settings=None)
    col.handled = []
    col.settings = type("S", (), {"base_url": "https://eid.csrc.gov.cn"})()
    stats = col.run()
    assert stats["requests"] == 2 and stats["rows"] == 2 and stats["status"] == "DONE"
    assert len(col.handled) == 2
    assert all(p.startswith("misc/page_") for p in col.handled)  # rel_path 带 domain 前缀

def test_backoff_skip(tmp_path):
    import datetime as dt
    engine = get_engine(); _clean(engine)
    with engine.begin() as c:
        insert_rows(c, t_endpoint_health, [{"DOMAIN": "misc", "ENDPOINT": "/fund/disclose/fake.do",
                     "LAST_SUCCESS_AT": None, "LAST_FAILURE_AT": dt.datetime.now(),
                     "CONSECUTIVE_FAILURES": 3,
                     "BACKOFF_UNTIL": dt.datetime.now() + dt.timedelta(hours=1),
                     "NOTES": "test"}], ["LAST_FAILURE_AT", "CONSECUTIVE_FAILURES", "BACKOFF_UNTIL", "NOTES"])
    col = DemoCollector(client=FakeResp(), store=RawStore(str(tmp_path)), engine=engine, settings=None)
    col.handled = []
    stats = col.run()
    assert stats["status"] == "SKIPPED_BACKOFF" and stats["requests"] == 0
    assert col.handled == []  # 未建批次、未抓取
