"""EmNavHistoryPipeline 测试: 合成 lsjz 响应体(哨兵码 ZZ 段), dev 库隔离无真站。

源: api.fund.eastmoney.com/f10/lsjz 按基金翻页(服务端钳20行/页, FSRQ降序,
TotalCount 驱动总页数; Referer 必带——由 EmClient headers override 承担)。
"""
import json
import pathlib
from decimal import Decimal

import sqlalchemy as sa

from funddm.db.engine import get_engine
from funddm.db.models import t_crawl_batch, t_raw_fetch
from funddm.em.client import EmFetchResult
from funddm.em.nav_history import EmNavHistoryPipeline, parse_lsjz_body
from funddm.raw_store import RawStore

BASE = "https://api.fund.eastmoney.com"


def _lsjz_body(rows, total=None, err=0):
    return (json.dumps({"Data": {"LSJZList": rows} if rows is not None else None,
                        "ErrCode": err, "TotalCount": total if total is not None else len(rows or []),
                        "PageSize": 20, "PageIndex": 1},
                       ensure_ascii=False)).encode("utf-8")


def _rec(d, dw="1.2345", lj="2.3456", sg="开放申购", sh="开放赎回"):
    return {"FSRQ": d, "DWJZ": dw, "LJJZ": lj, "SGZT": sg, "SHZT": sh,
            "JZZZL": "1.0", "FHFCZ": "", "FHSP": ""}


# 窗口 [2099-01-01, 2099-12-31]: 页1 两条在窗内, 页2 全旧于 start(触发停页)
ROWS_P1 = [_rec("2099-12-28"), _rec("2099-12-01", dw="1.2346")]
ROWS_P2 = [_rec("2019-06-01", dw="0.9"), _rec("2019-05-01", dw="0.9")]


class FakeLsjzClient:
    """按 (code, page) 返回预制体; 越界取用即断言失败(验证水位线停页)。"""
    def __init__(self, bodies):
        self.bodies = bodies
        self.calls = []

    def get(self, path, params=None, headers=None):
        key = (params["fundCode"], int(params["pageIndex"]))
        self.calls.append((path, dict(params), dict(headers or {})))
        if key not in self.bodies:
            raise AssertionError(f"unexpected fetch: {key}")
        return EmFetchResult(self.bodies[key], 200, "application/json",
                             BASE + path + "?fundCode=" + key[0])


class S:
    request_timeout = 30
    backoff_base = 0.0


def _clean(engine):
    with engine.begin() as c:
        c.execute(sa.text("DELETE FROM em_fund_nav WHERE FUND_CODE LIKE 'ZZ%'"))
        c.execute(t_crawl_batch.delete().where(
            t_crawl_batch.c.DOMAIN == "em_nav_history",
            t_crawl_batch.c.SCOPE_JSON.like("%2099-01-01%")))
        c.execute(t_raw_fetch.delete().where(
            t_raw_fetch.c.DOMAIN == "eastmoney",
            t_raw_fetch.c.RAW_PATH.like("%/nav_history/ZZ%")))


def _mk(tmp_path, engine, bodies):
    return EmNavHistoryPipeline(engine, FakeLsjzClient(bodies),
                                RawStore(str(tmp_path)), S)


def test_parse_lsjz_fixture():
    raw = pathlib.Path(__file__).parent.joinpath(
        "fixtures/em_lsjz_sample.json").read_bytes()
    out = parse_lsjz_body(raw)
    assert out["total"] == 3455
    assert len(out["rows"]) == 20
    assert out["rows"][0]["FSRQ"] == "2026-12-17"


def test_history_window_and_watermark(tmp_path):
    engine = get_engine()
    _clean(engine)
    # total=62 → ceil=4 页: bodies 只备页1-2, 若水位线失效翻到页3 即 FakeLsjzClient
    # AssertionError(该基金失败→FAILED)——测试对"停页判别力"敏感
    bodies = {("ZZ9001", 1): _lsjz_body(ROWS_P1, total=62),
              ("ZZ9001", 2): _lsjz_body(ROWS_P2, total=62)}
    stats = _mk(tmp_path, engine, bodies).run(
        ["ZZ9001"], start_date="2099-01-01", end_date="2099-12-31")
    assert stats["status"] == "DONE", stats
    assert stats["requests"] == 2           # 水位线: 页2 全旧于 start → 停; 页3/4 不取
    assert stats["rows"] == 2               # 页2 行全在窗外, 不入数
    with engine.connect() as c:
        rows = c.execute(sa.text(
            "SELECT VAL_DATE, UNIT_NAV, ACC_NAV, SUBS_STATUS, REDEEM_STATUS, FUND_NAME, PRE_UNIT_NAV "
            "FROM em_fund_nav WHERE FUND_CODE='ZZ9001' ORDER BY VAL_DATE DESC")).all()
    assert len(rows) == 2
    # DECIMAL(20,8) 回读带标度(1.2345→'1.23450000'), 按数值比较
    assert str(rows[0][0]) == "2099-12-28" and rows[0][1] == Decimal("1.2345")
    assert rows[0][3] == "开放申购" and rows[0][4] == "开放赎回"
    assert rows[0][5] is None and rows[0][6] is None   # 源无名称/前日列


def test_history_odku_idempotent_and_status_upgrade(tmp_path):
    engine = get_engine()
    _clean(engine)
    # 预置"前日转行"形态行: 有值无状态 → 历史 pipeline 应升级状态列
    with engine.begin() as c:
        c.execute(sa.text(
            "INSERT INTO em_fund_nav (FUND_CODE, VAL_DATE, UNIT_NAV, ACC_NAV, PULL_DATE) "
            "VALUES ('ZZ9002', '2099-12-28', '0.0', '0.0', '2026-12-20')"))
    bodies = {("ZZ9002", 1): _lsjz_body([_rec("2099-12-28", dw="1.2345", sg="限制大额申购")],
                                        total=1)}
    pipe = _mk(tmp_path, engine, bodies)
    pipe.run(["ZZ9002"], start_date="2099-01-01", end_date="2099-12-31")
    stats2 = pipe.run(["ZZ9002"], start_date="2099-01-01", end_date="2099-12-31")
    assert stats2["status"] == "DONE"
    with engine.connect() as c:
        row = c.execute(sa.text(
            "SELECT UNIT_NAV, SUBS_STATUS, REDEEM_STATUS FROM em_fund_nav "
            "WHERE FUND_CODE='ZZ9002' AND VAL_DATE='2099-12-28'")).first()
        n = c.execute(sa.text(
            "SELECT COUNT(*) FROM em_fund_nav WHERE FUND_CODE='ZZ9002'")).scalar()
    assert n == 1                                     # ODKU 不增殖
    assert row[0] == Decimal("1.2345") and row[1] == "限制大额申购" and row[2] == "开放赎回"


def test_history_referer_sent_per_call(tmp_path):
    engine = get_engine()
    _clean(engine)
    bodies = {("ZZ9003", 1): _lsjz_body([_rec("2099-03-01")], total=1)}
    pipe = _mk(tmp_path, engine, bodies)
    pipe.run(["ZZ9003"], start_date="2099-01-01", end_date="2099-12-31")
    path, params, headers = pipe.client.calls[0]
    assert headers["Referer"] == "http://fundf10.eastmoney.com/jjjz_ZZ9003.html"
    assert params == {"fundCode": "ZZ9003", "pageIndex": "1", "pageSize": "20"}


def test_history_bad_code_isolated(tmp_path):
    engine = get_engine()
    _clean(engine)

    class Flaky(FakeLsjzClient):
        def get(self, path, params=None, headers=None):
            if params["fundCode"] == "ZZ9005":
                raise RuntimeError("fake network failure")
            return super().get(path, params, headers)

    bodies = {("ZZ9004", 1): _lsjz_body([_rec("2099-04-01")], total=1)}
    stats = EmNavHistoryPipeline(engine, Flaky(bodies), RawStore(str(tmp_path)), S
                                 ).run(["ZZ9004", "ZZ9005"],
                                       start_date="2099-01-01", end_date="2099-12-31")
    assert stats["status"] == "FAILED"
    assert stats["codes_failed"] == ["ZZ9005"]
    with engine.connect() as c:
        n = c.execute(sa.text(
            "SELECT COUNT(*) FROM em_fund_nav WHERE FUND_CODE='ZZ9004'")).scalar()
        err = c.execute(sa.text(
            "SELECT ERROR_MSG FROM eid_crawl_batch WHERE DOMAIN='em_nav_history' "
            "AND SCOPE_JSON LIKE '%2099-01-01%'")).scalar()
    assert n == 1
    assert err and "codes failed" in err


def test_history_page1_fully_old_stops(tmp_path):
    engine = get_engine()
    _clean(engine)
    bodies = {("ZZ9006", 1): _lsjz_body([_rec("2019-06-01", dw="0.9"),
                                         _rec("2019-05-01", dw="0.9")], total=40)}
    stats = _mk(tmp_path, engine, bodies).run(
        ["ZZ9006"], start_date="2099-01-01", end_date="2099-12-31")
    assert stats["status"] == "DONE"
    assert stats["requests"] == 1           # 页1 全旧于 start → 停, 页2 不取
    assert stats["rows"] == 0


def test_history_rows_above_end_do_not_stop(tmp_path):
    engine = get_engine()
    _clean(engine)
    # 页1-2 全部晚于 end(窗外, 不入库但必须继续翻页); 页3 窗口内 → 必须取到
    bodies = {("ZZ9007", 1): _lsjz_body([_rec("2099-12-28"), _rec("2099-12-27")], total=60),
              ("ZZ9007", 2): _lsjz_body([_rec("2099-12-26"), _rec("2099-12-25")], total=60),
              ("ZZ9007", 3): _lsjz_body([_rec("2099-03-01", dw="1.5")], total=60)}
    stats = _mk(tmp_path, engine, bodies).run(
        ["ZZ9007"], start_date="2099-01-01", end_date="2099-06-30")
    assert stats["status"] == "DONE"
    assert stats["requests"] == 3
    assert stats["rows"] == 1
    with engine.connect() as c:
        row = c.execute(sa.text(
            "SELECT UNIT_NAV FROM em_fund_nav WHERE FUND_CODE='ZZ9007'")).first()
    # DECIMAL(20,8) 回读带标度, 按数值比较
    assert row is not None and row[0] == Decimal("1.5")
