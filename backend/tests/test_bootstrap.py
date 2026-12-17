import json, pathlib
import sqlalchemy as sa
from funddm.collectors.bootstrap import bootstrap_funds
from funddm.db.engine import get_engine
from funddm.db.models import t_fund_nav, t_fund_info, t_fund_registry, t_crawl_batch, t_raw_fetch
from funddm.raw_store import RawStore

FIXTURE = json.loads(pathlib.Path(__file__).parent.joinpath("fixtures/daily_nav.json").read_text(encoding="utf-8"))
IDS = sorted({str(r["fund"]["idStr"]) for r in FIXTURE["aaData"]})

class S:
    page_size_nav = 300
    base_url = "https://eid.csrc.gov.cn"

class FakeClient:
    """Task-10 分页形状: 奇数次返回 fixture(total=36481), 偶数次返回空页(total=20)。
    每日期 2 页即止, 避免按 36481 逐页扫库(原实现 1825 页/日期, 测试 ~97s)。"""
    def __init__(self, payload):
        self.payload = payload
        self._called = 0
    def get_json(self, path, params=None):
        self._called += 1
        if self._called % 2 == 1:
            return self.payload
        return {"iTotalDisplayRecords": len(self.payload["aaData"]), "aaData": []}

def test_bootstrap_seeds_universe(tmp_path):
    engine = get_engine()
    with engine.begin() as c:  # scoped cleanup (conditional deletes only)
        c.execute(t_fund_nav.delete().where(t_fund_nav.c.EID_FUND_ID.in_(IDS)))
        c.execute(t_fund_info.delete().where(t_fund_info.c.EID_FUND_ID.in_(IDS)))
        c.execute(t_fund_registry.delete().where(t_fund_registry.c.EID_FUND_ID.in_(IDS)))
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "nav_snapshot"))
        c.execute(t_raw_fetch.delete().where(t_raw_fetch.c.DOMAIN == "nav_snapshot"))
    stats = bootstrap_funds(engine=engine, client=FakeClient(FIXTURE), store=RawStore(str(tmp_path)),
                            settings=S, dates=["2026-12-16", "2026-12-15"])
    assert stats == {"dates_done": 2, "status": "DONE", "error": None}
    ids = list(IDS)
    cond = ", ".join(f":i{n}" for n in range(len(ids)))
    binds = {f"i{n}": v for n, v in enumerate(ids)}
    with engine.begin() as c:
        # 两个日期批次; 同 fixture 幂等 → fund 行仍为 9(按 fixture ids 作用域计数,勿全表)
        batches = c.execute(sa.text("SELECT COUNT(*) FROM eid_crawl_batch WHERE DOMAIN='nav_snapshot'")).scalar()
        info_n = c.execute(sa.text(f"SELECT COUNT(*) FROM eid_fund_info WHERE EID_FUND_ID IN ({cond})"),
                           binds).scalar()
    assert batches == 2 and info_n == 9
