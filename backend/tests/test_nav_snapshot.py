"""NavSnapshotCollector 测试: fake client 注入, 无 HTTP。

隔离纪律(2026-12-20 事故后收紧): daily_nav.json 为真站响应, 历史 bug——
按真实 EID 键(88/94/496...)清理 nav/info/registry 且按 DOMAIN='nav_snapshot'
无护栏清簿记, 每跑一次 pytest 即删真实净值/批次/目录。现: fixture idStr 加载后
哨兵化(9904xx 段, 按唯一 id 一一映射保住 20 行→9 基金分组); 域簿记清理/断言加
TIME_ADD >= _T0 秒级地板护栏(ODKU 复用行 TIME_ADD 不刷新, 时间护栏只作清理,
断言配合哨兵日期/哨兵键)。
"""
import json
import logging
import pathlib
from datetime import datetime, timedelta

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
# fixture idStr 哨兵化: 真实键(88/94/496/650/1444/2851/3870/3981/4071) → 9904xx 段,
# 一基金多份额行共享同一 idStr, 按唯一 id 一一映射(保住 20 份额行→9 基金分组)。
_seen: dict[str, str] = {}
for _r in FIXTURE["aaData"]:
    _f = _r.get("fund") or {}
    _k = _f.get("idStr")
    if _k is None:
        continue
    if _k not in _seen:
        _seen[_k] = str(990401 + len(_seen))
    _f["idStr"] = _seen[_k]
FUND_IDS = sorted({str(r["fund"]["idStr"]) for r in FIXTURE["aaData"]})
FID_FIRST = FUND_IDS[0]  # 原 TRACK_FLAG 用例锚定的真实键 '88' → 哨兵首键

_T0 = datetime.now().replace(microsecond=0) - timedelta(seconds=1)  # 秒级地板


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
        # 域簿记: 真实夜链也在 nav_snapshot 域 — 只清本进程新建行(秒级地板护栏)
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "nav_snapshot",
                                               t_crawl_batch.c.TIME_ADD >= _T0))
        c.execute(t_raw_fetch.delete().where(t_raw_fetch.c.DOMAIN == "nav_snapshot",
                                             t_raw_fetch.c.TIME_ADD >= _T0))


def _mk(tmp_path, engine, mode="snapshot", date="2099-01-02", first_payload=None,
        fail_after=None):
    fc = FakeClient(first_payload, fail_after)
    col = NavSnapshotCollector(client=fc, store=RawStore(str(tmp_path)), engine=engine,
                               settings=S, mode=mode,
                               **({"date": date} if mode == "snapshot" else
                                  {"start_date": "2098-12-25", "end_date": date}))
    return col, fc


def test_snapshot_upserts(tmp_path):
    engine = get_engine()
    _clean(engine)
    # 预置人工建档: fund 88 TRACK_FLAG=0(人工停跟踪) → 采集不得覆盖
    with engine.begin() as c:
        insert_rows(c, t_fund_registry, [{"EID_FUND_ID": FID_FIRST, "FUND_CODE": "ZZ0004",
                                          "FUND_NAME": "博时精选混合(人工建档)",
                                          "SOURCE_DOMAIN": "manual",
                                          "SOURCE_BATCH_ID": "manual_seed", "TRACK_FLAG": 0}],
                    ["FUND_NAME"])
    col, fc = _mk(tmp_path, engine)
    stats = col.run_with_date("2099-01-02")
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
                                  "WHERE EID_FUND_ID=:f"), {"f": FID_FIRST}).scalar()
        cat = c.execute(sa.text("SELECT ID, DATA_DATE, RAW_PATH, ENDPOINT FROM eid_raw_fetch_catalog "
                                "WHERE DOMAIN='nav_snapshot' AND RAW_PATH LIKE '%/2099-01-02/page_000000.json'")).mappings().first()
    assert nav_n == 14 and info_n == 9 and reg_n == 9  # fixture: 20 行中 6 行全NULL占位已过滤(12-20 规则), 9 只基金(首见去重)
    assert track == 0  # TRACK_FLAG 不在 ODKU 更新列内 → 人工置 0 不被覆盖
    assert cat["DATA_DATE"].isoformat() == "2099-01-02"
    assert "2099-01-02/page_000000.json" in cat["RAW_PATH"]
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
        stats = col.run_with_date("2099-01-02")
    assert stats["status"] == "DONE" and stats["requests"] == 1
    assert "empty page at start=0" in caplog.text


def test_catchup_uses_nav_more(tmp_path):
    engine = get_engine()
    _clean(engine)
    col, fc = _mk(tmp_path, engine, mode="catchup", date="2099-01-03")
    stats = col.run()
    assert stats["status"] == "DONE"
    assert fc.paths and fc.paths[0].endswith("getPublicFundJZInfoMore.do")
    with engine.begin() as c:
        eps = c.execute(sa.text("SELECT DISTINCT ENDPOINT FROM eid_raw_fetch_catalog "
                                "WHERE DOMAIN='nav_snapshot' AND TIME_ADD >= :t0"),
                        {"t0": _T0}).scalars().all()
    assert eps == ["/fund/disclose/getPublicFundJZInfoMore.do"]  # 登记端点随模式


def test_catchup_relkey_uses_window_dir(tmp_path):
    """回归: catchup 窗口末日 == 快照日时, relkey 与 snapshot 的 date 目录同名互相覆盖
    (当天的补漏页覆盖了快照页/反之)。catchup 落盘目录改为 start__end 窗口目录。"""
    engine = get_engine()
    _clean(engine)
    col, fc = _mk(tmp_path, engine, mode="catchup", date="2099-01-02")
    stats = col.run()
    assert stats["status"] == "DONE" and stats["requests"] == 2
    with engine.begin() as c:
        paths = c.execute(sa.text("SELECT RAW_PATH FROM eid_raw_fetch_catalog "
                                  "WHERE DOMAIN='nav_snapshot' AND TIME_ADD >= :t0"),
                          {"t0": _T0}).scalars().all()
    assert paths
    assert any("2098-12-25__2099-01-02" in p for p in paths)  # 窗口目录
    assert not any(p.split("/")[-2] == "2099-01-02" for p in paths)  # 不再落纯日期目录
    # 磁盘文件确实在窗口目录下
    disk = list(pathlib.Path(col.store.root).glob("nav_snapshot/2098-12-25__2099-01-02/page_*.json"))
    assert disk

def test_malformed_row_skipped_and_logged(tmp_path, caplog):
    engine = get_engine()
    _clean(engine)
    _vfields = ("shareNetValue", "totalNetValue", "assetNetValue", "gainPer",
                "gainPerWan", "yearSevenDayYieldRate")
    good = next(r for r in FIXTURE["aaData"]
                if any(r.get(k) not in (None, "") for k in _vfields))  # 有值行(全NULL占位行已被过滤规则剔除)
    bad = dict(FIXTURE["aaData"][1])
    bad.pop("valuationDate")  # 缺估值日 → 解析层丢弃, 不得入库
    fc = FakeClient({"iTotalDisplayRecords": 2, "aaData": [good, bad]})
    col = NavSnapshotCollector(client=fc, store=RawStore(str(tmp_path)), engine=engine,
                               settings=S, mode="snapshot", date="2099-01-02")
    with caplog.at_level(logging.INFO, logger="funddm.nav_snapshot"):
        # 兜底: 若套件中有代码以默认 disable_existing_loggers=True 跑过 fileConfig
        # (如 alembic), 本模块 logger 会被整体置 disabled → caplog 永远为空
        logging.getLogger("funddm.nav_snapshot").disabled = False
        stats = col.run_with_date("2099-01-02")
    assert stats["status"] == "DONE" and stats["requests"] == 1  # total=行数 → 单页即止
    assert "skipped 1 malformed rows" in caplog.text
    with engine.begin() as c:
        nav_n = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_nav WHERE EID_FUND_ID=:f"),
                          {"f": FID_FIRST}).scalar()
        info_n = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_info WHERE EID_FUND_ID=:f"),
                           {"f": FID_FIRST}).scalar()
    assert nav_n == 1 and info_n == 1  # 只落了那条完好行

def test_catchup_multi_day_window_warns(tmp_path, caplog):
    """2026-12-20 实证守卫: catchup 多日窗口端点 total 实证缩水(7 日窗口报 ~7,200
    vs 实际 ~14 万行) → 构造即告警; snapshot 单日不告警。防误用回归哨兵。"""
    engine = get_engine()
    with caplog.at_level(logging.WARNING, logger="funddm.nav_snapshot"):
        logging.getLogger("funddm.nav_snapshot").disabled = False  # alembic fileConfig 残留兜底
        NavSnapshotCollector(client=FakeClient(), store=RawStore(str(tmp_path)),
                             engine=engine, settings=S, mode="snapshot", date="2099-01-02")
        NavSnapshotCollector(client=FakeClient(), store=RawStore(str(tmp_path)),
                             engine=engine, settings=S, mode="catchup",
                             start_date="2098-12-25", end_date="2099-01-02")
    warns = [r for r in caplog.records if "total 实证缩水" in r.getMessage()]
    assert len(warns) == 1, "仅多日 catchup 窗口应告警(快照单日不应告警)"
