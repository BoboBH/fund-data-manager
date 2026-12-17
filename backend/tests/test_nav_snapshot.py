"""NavSnapshotCollector 测试: fake client 注入, 无 HTTP。

_fixt fund ids 作用域清理——dev 库只动 fixture 涉及的 9 只基金行
(按 EID_FUND_ID IN 条件删除, 遵守条件删除纪律), 簿记表按 DOMAIN='nav_snapshot'。
"""
import json
import logging
import pathlib

import sqlalchemy as sa

from funddm.collectors.nav_snapshot import NavSnapshotCollector
from funddm.db.dao import insert_rows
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
    记录调用路径;模拟 EidClient.get_json 的 _last_result 缓存(原始字节=fixture 文件字节)。
    fail_after: 调用次数熔断——回归测试里把"死循环"转成快速失败, 而非挂死套件。"""
    def __init__(self, first_payload=None, fail_after=None):
        self.paths = []
        self._called = 0
        self._first = first_payload or FIXTURE
        self._fail_after = fail_after

    def get_json(self, path, params=None):
        self.paths.append(path)
        self._called += 1
        if self._fail_after is not None and self._called > self._fail_after:
            raise RuntimeError("fake client call cap exceeded (pagination not terminating?)")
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


def _mk(tmp_path, engine, mode="snapshot", date="2026-12-16", first_payload=None,
        fail_after=None):
    fc = FakeClient(first_payload, fail_after)
    col = NavSnapshotCollector(client=fc, store=RawStore(str(tmp_path)), engine=engine,
                               settings=S, mode=mode,
                               **({"date": date} if mode == "snapshot" else
                                  {"start_date": "2026-12-10", "end_date": date}))
    return col, fc


def test_snapshot_upserts(tmp_path):
    engine = get_engine()
    _clean(engine)
    # 预置人工建档: fund 88 TRACK_FLAG=0(人工停跟踪) → 采集不得覆盖
    with engine.begin() as c:
        insert_rows(c, t_fund_registry, [{"EID_FUND_ID": "88", "FUND_CODE": "050004",
                                          "FUND_NAME": "博时精选混合(人工建档)",
                                          "SOURCE_DOMAIN": "manual",
                                          "SOURCE_BATCH_ID": "manual_seed", "TRACK_FLAG": 0}],
                    ["FUND_NAME"])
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
        track = c.execute(sa.text("SELECT TRACK_FLAG FROM eid_fund_registry "
                                  "WHERE EID_FUND_ID='88'")).scalar()
        cat = c.execute(sa.text("SELECT ID, DATA_DATE, RAW_PATH, ENDPOINT FROM eid_raw_fetch_catalog "
                                "WHERE DOMAIN='nav_snapshot' ORDER BY ID LIMIT 1")).mappings().first()
    assert nav_n == 20 and info_n == 9 and reg_n == 9  # fixture: 20 份额行, 9 只基金(首见去重)
    assert track == 0  # TRACK_FLAG 不在 ODKU 更新列内 → 人工置 0 不被覆盖
    assert cat["DATA_DATE"].isoformat() == "2026-12-16"
    assert "2026-12-16/page_000000.json" in cat["RAW_PATH"]
    assert cat["ENDPOINT"] == "/fund/disclose/publicDailyReportData.json"
    # raw-first: 磁盘字节 == fixture 原文
    disk = (pathlib.Path(col.store.root) / cat["RAW_PATH"]).read_bytes()
    assert disk == FIXTURE_BYTES


def test_empty_page_with_remaining_total_stops(tmp_path, caplog):
    """回归: 200 + 空 aaData + total 未变 → 旧逻辑 start+0<total 原游标死循环;
    修复后空页止损(登记/游标照常落库), requests==1 即结束。"""
    engine = get_engine()
    _clean(engine)
    col, fc = _mk(tmp_path, engine,
                  first_payload={"iTotalDisplayRecords": 36481, "aaData": []},
                  fail_after=3)  # 熔断: 修复前会在这里快速失败而非挂死
    with caplog.at_level(logging.WARNING, logger="funddm.nav_snapshot"):
        logging.getLogger("funddm.nav_snapshot").disabled = False  # alembic fileConfig 残留兜底
        stats = col.run_with_date("2026-12-16")
    assert stats["status"] == "DONE" and stats["requests"] == 1
    assert "empty page at start=0" in caplog.text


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


def test_catchup_relkey_uses_window_dir(tmp_path):
    """回归: catchup 窗口末日 == 快照日时, relkey 与 snapshot 的 date 目录同名互相覆盖
    (当天的补漏页覆盖了快照页/反之)。catchup 落盘目录改为 start__end 窗口目录。"""
    engine = get_engine()
    _clean(engine)
    col, fc = _mk(tmp_path, engine, mode="catchup", date="2026-12-16")
    stats = col.run()
    assert stats["status"] == "DONE" and stats["requests"] == 2
    with engine.begin() as c:
        paths = c.execute(sa.text("SELECT RAW_PATH FROM eid_raw_fetch_catalog "
                                  "WHERE DOMAIN='nav_snapshot'")).scalars().all()
    assert paths
    assert any("2026-12-10__2026-12-16" in p for p in paths)  # 窗口目录
    assert not any(p.split("/")[-2] == "2026-12-16" for p in paths)  # 不再落纯日期目录
    # 磁盘文件确实在窗口目录下
    disk = list(pathlib.Path(col.store.root).glob("nav_snapshot/2026-12-10__2026-12-16/page_*.json"))
    assert disk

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
