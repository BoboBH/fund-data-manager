"""NavSnapshotCollector 测试: fake client 注入, 无 HTTP。

_fixt fund ids 作用域清理——dev 库只动 fixture 涉及的 9 只基金行
(按 EID_FUND_ID IN 条件删除, 遵守条件删除纪律), 簿记表按 DOMAIN='nav_snapshot'。
"""
import json
import logging
import pathlib

import sqlalchemy as sa

from funddm.collectors.nav_snapshot import NavSnapshotCollector
from funddm.db.engine import get_engine
from funddm.db.models import t_fund_nav, t_fund_info, t_fund_registry, t_crawl_batch, t_raw_fetch
from funddm.eid.client import FetchResult
from funddm.raw_store import RawStore

FIXTURE_BYTES = pathlib.Path(__file__).parent.joinpath("fixtures/daily_nav.json").read_bytes()
FIXTURE = json.loads(FIXTURE_BYTES)
BASE = "https://eid.csrc.gov.cn"
# fixture 20 行 → 9 只基金(idStr: 88/94/496/650/1444/2851/3870/3981/4071)
FUND_IDS = sorted({str(r["fund"]["idStr"]) for r in FIXTURE["aaData"]})


class S:
    page_size_nav = 300
    base_url = BASE


class FakeClient:
    """page0 = fixture(或定制 payload);后续页返回空数据(total 与已给行数一致→循环正常终止)。
    记录调用路径;模拟 EidClient.get_json 的 _last_result 缓存(原始字节=fixture 文件字节)。"""
    def __init__(self, first_payload=None):
        self.paths = []
        self._called = 0
        self._first = first_payload or FIXTURE

    def get_json(self, path, params=None):
        self.paths.append(path)
        self._called += 1
        self._last_result = FetchResult(FIXTURE_BYTES, 200, "application/json;charset=UTF-8",
                                        BASE + path)
        if self._called == 1:
            return self._first
        return {"iTotalDisplayRecords": len(self._first.get("aaData") or []), "aaData": []}


def _clean(engine):
    ids = list(FUND_IDS)
    with engine.begin() as c:
        cond = ", ".join(f":i{n}" for n in range(len(ids)))
        binds = {f"i{n}": v for n, v in enumerate(ids)}
        for t in (t_fund_nav, t_fund_info, t_fund_registry):
            c.execute(sa.text(f"DELETE FROM {t.name} WHERE EID_FUND_ID IN ({cond})"), binds)
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "nav_snapshot"))
        c.execute(t_raw_fetch.delete().where(t_raw_fetch.c.DOMAIN == "nav_snapshot"))


def _mk(tmp_path, engine, mode="snapshot", date="2026-12-16", first_payload=None):
    fc = FakeClient(first_payload)
    col = NavSnapshotCollector(client=fc, store=RawStore(str(tmp_path)), engine=engine,
                               settings=S, mode=mode,
                               **({"date": date} if mode == "snapshot" else
                                  {"start_date": "2026-12-10", "end_date": date}))
    return col, fc


def test_snapshot_upserts(tmp_path):
    engine = get_engine()
    _clean(engine)
    col, fc = _mk(tmp_path, engine)
    stats = col.run_with_date("2026-12-16")
    assert stats["status"] == "DONE" and stats["requests"] == 2 and stats["rows"] == 20
    # client 契约: get_json(路径) — 两页均为 daily 端点
    assert fc.paths == ["/fund/disclose/publicDailyReportData.json"] * 2
    ids = list(FUND_IDS)
    cond = ", ".join(f":i{n}" for n in range(len(ids)))
    binds = {f"i{n}": v for n, v in enumerate(ids)}
    with engine.begin() as c:
        nav_n = c.execute(sa.text(f"SELECT COUNT(*) FROM eid_fund_nav WHERE EID_FUND_ID IN ({cond})"),
                          binds).scalar()
        info_n = c.execute(sa.text(f"SELECT COUNT(*) FROM eid_fund_info WHERE EID_FUND_ID IN ({cond})"),
                           binds).scalar()
        reg_n = c.execute(sa.text(f"SELECT COUNT(*) FROM eid_fund_registry WHERE EID_FUND_ID IN ({cond})"),
                          binds).scalar()
        cat = c.execute(sa.text("SELECT ID, DATA_DATE, RAW_PATH, ENDPOINT FROM eid_raw_fetch_catalog "
                                "WHERE DOMAIN='nav_snapshot' ORDER BY ID LIMIT 1")).mappings().first()
    assert nav_n == 20 and info_n == 9 and reg_n == 9  # fixture: 20 份额行, 9 只基金(首见去重)
    assert cat["DATA_DATE"].isoformat() == "2026-12-16"
    assert "2026-12-16/page_000000.json" in cat["RAW_PATH"]
    assert cat["ENDPOINT"] == "/fund/disclose/publicDailyReportData.json"
    # raw-first: 磁盘字节 == fixture 原文
    disk = (pathlib.Path(col.store.root) / cat["RAW_PATH"]).read_bytes()
    assert disk == FIXTURE_BYTES


def test_catchup_uses_nav_more(tmp_path):
    engine = get_engine()
    _clean(engine)
    col, fc = _mk(tmp_path, engine, mode="catchup", date="2026-12-17")
    stats = col.run()
    assert stats["status"] == "DONE"
    assert fc.paths and fc.paths[0].endswith("getPublicFundJZInfoMore.do")
    with engine.begin() as c:
        eps = c.execute(sa.text("SELECT DISTINCT ENDPOINT FROM eid_raw_fetch_catalog "
                                "WHERE DOMAIN='nav_snapshot'")).scalars().all()
    assert eps == ["/fund/disclose/getPublicFundJZInfoMore.do"]  # 登记端点随模式


def test_malformed_row_skipped_and_logged(tmp_path, caplog):
    engine = get_engine()
    _clean(engine)
    good = FIXTURE["aaData"][0]
    bad = dict(FIXTURE["aaData"][1])
    bad.pop("valuationDate")  # 缺估值日 → 解析层丢弃, 不得入库
    fc = FakeClient({"iTotalDisplayRecords": 2, "aaData": [good, bad]})
    col = NavSnapshotCollector(client=fc, store=RawStore(str(tmp_path)), engine=engine,
                               settings=S, mode="snapshot", date="2026-12-16")
    with caplog.at_level(logging.INFO, logger="funddm.nav_snapshot"):
        # 兜底: 若套件中有代码以默认 disable_existing_loggers=True 跑过 fileConfig
        # (如 alembic), 本模块 logger 会被整体置 disabled → caplog 永远为空
        logging.getLogger("funddm.nav_snapshot").disabled = False
        stats = col.run_with_date("2026-12-16")
    assert stats["status"] == "DONE" and stats["requests"] == 1  # total=行数 → 单页即止
    assert "skipped 1 malformed rows" in caplog.text
    with engine.begin() as c:
        nav_n = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_nav WHERE EID_FUND_ID='88'")).scalar()
        info_n = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_info WHERE EID_FUND_ID='88'")).scalar()
    assert nav_n == 1 and info_n == 1  # 只落了那条完好行
