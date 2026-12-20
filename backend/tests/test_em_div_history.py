"""EmDivHistoryPipeline 测试: fhsp 静态页解析(fixture=真站000032样本) + 合成 ZZ 哨兵页。

源: fundf10.eastmoney.com/fhsp_<码>.html 静态服务端渲染(单请求全史, 无分页);
金额口径 每10份派现金X元 → PER_UNIT_DIV=X/10。
"""
import pathlib

import pytest
import sqlalchemy as sa
from decimal import Decimal

from funddm.db.engine import get_engine
from funddm.db.models import t_crawl_batch, t_raw_fetch
from funddm.em.client import EmFetchResult
from funddm.em.div_history import EmDivHistoryPipeline, parse_div_history_html
from funddm.raw_store import RawStore

BASE = "https://fundf10.eastmoney.com"
FIXTURE_BYTES = pathlib.Path(__file__).parent.joinpath(
    "fixtures/em_fhsp_sample.html").read_bytes()


def test_parse_fixture_rows_and_unit():
    out = parse_div_history_html(FIXTURE_BYTES)
    assert out["fund_name"] == "易方达信用债债券A"   # 真站 000032 title(样本页)
    assert len(out["rows"]) == 27               # 28 个 <tr> 含 1 表头行 → 27 数据行
    first = min(out["rows"], key=lambda r: r["EX_DATE"])
    assert first["EX_DATE"].isoformat() == "2019-03-05"
    assert first["PER_UNIT_DIV"] == Decimal("1.63") / 10   # 每10份1.6300元 → 每份0.163
    last = max(out["rows"], key=lambda r: r["EX_DATE"])
    assert last["EX_DATE"].isoformat() == "2026-10-22"
    assert last["PER_UNIT_DIV"] == Decimal("0.008")
    assert last["RECORD_DATE"].isoformat() == "2026-10-22"
    assert last["PAY_DATE"].isoformat() == "2026-10-23"


def _page(code, name, rows_text):
    """rows_text: [(年份, 登记日, 除息日, 派现文本, 发放日), ...] → 合成 fhsp 页。"""
    trs = "".join(
        f"<tr><td align='center'>{y}年</td><td align='center'>{rec}</td>"
        f"<td align='center'>{ex}</td><td align='center'>{txt}</td>"
        f"<td align='center'>{pay}</td></tr>"
        for y, rec, ex, txt, pay in rows_text)
    return (f"<html><head><title>{name}({code})基金分红送配 _ 基金档案 _ 天天基金网</title></head>"
            f"<body><table class='w782 comm cfxq'><thead><tr><th>年份</th><th>权益登记日</th>"
            f"<th>除息日</th><th>每10份分红</th><th>分红发放日</th></tr></thead><tbody>{trs}"
            f"</tbody></table></body></html>").encode("utf-8")


class S:
    request_timeout = 30
    backoff_base = 0.0


class FakeFhspClient:
    """按路径内基金码返回预制页; 未备码即断言失败(单请求/基金, 无翻页可探)。
    签名与真 EmClient.get 对齐(health_endpoint 透传参数, fake 不记账)。"""

    def __init__(self, bodies):   # {code: bytes}
        self.bodies = bodies
        self.calls = []

    def get(self, path, params=None, health_endpoint=None):
        code = path.split("_")[1].split(".")[0]
        self.calls.append((path, dict(params or {})))
        if code not in self.bodies:
            raise AssertionError(f"unexpected fetch: {code}")
        return EmFetchResult(self.bodies[code], 200, "text/html", BASE + path)


def _clean(engine):
    with engine.begin() as c:
        c.execute(sa.text("DELETE FROM em_fund_div WHERE FUND_CODE LIKE 'ZZ%'"))
        c.execute(t_crawl_batch.delete().where(
            t_crawl_batch.c.DOMAIN == "em_div_history",
            t_crawl_batch.c.SCOPE_JSON.like("%2099%")))
        c.execute(t_raw_fetch.delete().where(
            t_raw_fetch.c.DOMAIN == "eastmoney",
            t_raw_fetch.c.RAW_PATH.like("%/div_history/ZZ%")))


def _mk(tmp_path, engine, bodies):
    return EmDivHistoryPipeline(engine, FakeFhspClient(bodies),
                                RawStore(str(tmp_path)), S)


ROWS = [("2099", "2099-12-28", "2099-12-28", "每10份派现金0.0800元", "2099-12-29"),
        ("2099", "2099-03-01", "2099-03-01", "每10份派现金0.1000元", "2099-03-02")]


def test_div_history_window_and_upsert(tmp_path):
    engine = get_engine()
    _clean(engine)
    bodies = {"ZZ9001": _page("ZZ9001", "哨兵甲", ROWS)}
    stats = _mk(tmp_path, engine, bodies).run(
        ["ZZ9001"], start_date="2099-06-01", end_date="2099-12-31")
    assert stats["status"] == "DONE", stats
    assert stats["requests"] == 1
    assert stats["rows"] == 1                    # 窗口过滤: 仅 12-28 一行
    with engine.connect() as c:
        r = c.execute(sa.text(
            "SELECT RECORD_DATE, EX_DATE, PAY_DATE, PER_UNIT_DIV, SOURCE_YEAR, FUND_NAME "
            "FROM em_fund_div WHERE FUND_CODE='ZZ9001'")).first()
    assert str(r[0]) == "2099-12-28" and str(r[1]) == "2099-12-28"
    assert str(r[2]) == "2099-12-29"
    assert r[3] == Decimal("0.008")              # 每10份0.08 → 每份0.008
    assert r[4] == 2099
    assert r[5] == "哨兵甲"


def test_div_history_no_dividend_done_zero(tmp_path):
    engine = get_engine()
    _clean(engine)
    body = (f"<html><head><title>无分红基金(ZZ9002)基金分红送配 _ 天天基金网</title></head>"
            f"<body><table class='w782 comm cfxq'><tbody><tr><td align='center' colspan='5'>"
            f"暂无分红信息!</td></tr></tbody></table></body></html>").encode("utf-8")
    stats = _mk(tmp_path, engine, {"ZZ9002": body}).run(
        ["ZZ9002"], start_date="2099-01-01", end_date="2099-12-31")
    assert stats["status"] == "DONE"
    assert stats["rows"] == 0


def test_div_history_odku_idempotent(tmp_path):
    engine = get_engine()
    _clean(engine)
    bodies = {"ZZ9003": _page("ZZ9003", "哨兵丙", ROWS)}
    pipe = _mk(tmp_path, engine, bodies)
    pipe.run(["ZZ9003"], start_date="2099-01-01", end_date="2099-12-31")
    pipe.run(["ZZ9003"], start_date="2099-01-01", end_date="2099-12-31")
    with engine.connect() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM em_fund_div "
                              "WHERE FUND_CODE='ZZ9003'")).scalar()
        ncat = c.execute(sa.text("SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                                 "WHERE RAW_PATH LIKE '%/div_history/ZZ9003%'")).scalar()
    assert n == 2
    assert ncat == 1                             # 单请求/基金, 目录不增殖


def test_parse_skips_unparsable_amount_rows():
    page = _page("ZZ9006", "哨兵戊", [
        ("2099", "2099-02-01", "2099-02-01", "每10份派现金0.0500元", "2099-02-02"),
        ("2099", "2099-04-01", "2099-04-01", "--", "2099-04-02"),  # 金额文本不可解析 → 整行跳过
        ("2099", "2099-06-01", "2099-06-01", "每10份派现金0.0600元", "2099-06-02"),
    ])
    out = parse_div_history_html(page)
    assert len(out["rows"]) == 2
    dates = [r["EX_DATE"].isoformat() for r in out["rows"]]
    assert dates == ["2099-02-01", "2099-06-01"]


def test_parse_ignores_fhxq_split_table():
    # cfxq 有 1 行分红; 同页 fhxq(拆分)表有 1 行 → 拆分绝不可混入(dt=9 语义)
    page = (f"<html><head><title>哨兵己(ZZ9008)基金分红送配</title></head><body>"
            f"<table class='w782 comm cfxq'><tbody><tr><td align='center'>2099年</td>"
            f"<td align='center'>2099-01-10</td><td align='center'>2099-01-10</td>"
            f"<td align='center'>每10份派现金0.1000元</td><td align='center'>2099-01-11</td></tr></tbody></table>"
            f"<table class='w782 comm fhxq'><tbody><tr><td align='center'>2099年</td>"
            f"<td align='center'>2099-02-01</td><td align='center'>份额折算</td>"
            f"<td align='center'>1:1.5</td></tr></tbody></table></body></html>").encode("utf-8")
    out = parse_div_history_html(page)
    assert len(out["rows"]) == 1
    assert out["rows"][0]["EX_DATE"].isoformat() == "2099-01-10"


def test_parse_missing_cfxq_raises():
    # 带合法 title(排除 title 先炸的干扰)→ ValueError 必来自 cfxq 表缺失
    body = (b"<html><head><title>\xe5\x93\xa8\xe5\x85\xb5(ZZ9007)"
            b"\xe5\x9f\xba\xe9\x87\x91\xe5\x88\x86\xe7\xba\xa2\xe9\x80\x81\xe9\x85\x8d"
            b"</title></head><body>no table here</body></html>")
    with pytest.raises(ValueError):
        parse_div_history_html(body)


def test_backoff_gate_skips(tmp_path):
    # /fhsp 退避窗口内 → 整批 SKIPPED_BACKOFF, 零请求(fhsp 逐基金路径经
    # health_endpoint='/fhsp' 归一, is_backed_off 按 ENDPOINT 精确匹配才可命中)
    from datetime import datetime, timedelta

    from sqlalchemy.dialects.mysql import insert

    from funddm.db.models import t_endpoint_health

    engine = get_engine()
    _clean(engine)
    _until = datetime.now() + timedelta(hours=1)
    _note = "test_backoff_gate_skips"   # 哨兵注记: 清理按注记精确匹配, 不依赖 TIME_ADD
    with engine.begin() as c:
        c.execute(t_endpoint_health.delete().where(
            t_endpoint_health.c.DOMAIN == "eastmoney",
            t_endpoint_health.c.ENDPOINT == "/fhsp",
            t_endpoint_health.c.NOTES == _note))
        c.execute(insert(t_endpoint_health).values(
            DOMAIN="eastmoney", ENDPOINT="/fhsp", CONSECUTIVE_FAILURES=3,
            BACKOFF_UNTIL=_until, NOTES=_note,
            LAST_FAILURE_AT=datetime.now()).on_duplicate_key_update(
            CONSECUTIVE_FAILURES=3, BACKOFF_UNTIL=_until, NOTES=_note))
    try:
        stats = _mk(tmp_path, engine, {}).run(["ZZ9009"], start_date="2099-01-01",
                                              end_date="2099-12-31")
        assert stats["status"] == "SKIPPED_BACKOFF"
        assert stats["requests"] == 0
    finally:
        with engine.begin() as c:
            c.execute(t_endpoint_health.delete().where(
                t_endpoint_health.c.DOMAIN == "eastmoney",
                t_endpoint_health.c.ENDPOINT == "/fhsp",
                t_endpoint_health.c.NOTES == _note))


def test_div_history_bad_code_isolated(tmp_path):
    engine = get_engine()
    _clean(engine)

    class Flaky(FakeFhspClient):
        def get(self, path, params=None, health_endpoint=None):
            if "ZZ9005" in path:
                raise RuntimeError("fake network failure")
            return super().get(path, params, health_endpoint)

    bodies = {"ZZ9004": _page("ZZ9004", "哨兵丁", ROWS)}
    stats = EmDivHistoryPipeline(engine, Flaky(bodies), RawStore(str(tmp_path)), S
                                 ).run(["ZZ9004", "ZZ9005"],
                                       start_date="2099-01-01", end_date="2099-12-31")
    assert stats["status"] == "FAILED"
    assert stats["codes_failed"] == ["ZZ9005"]
    with engine.connect() as c:
        n = c.execute(sa.text(
            "SELECT COUNT(*) FROM em_fund_div WHERE FUND_CODE='ZZ9004'")).scalar()
        err = c.execute(sa.text(
            "SELECT ERROR_MSG FROM eid_crawl_batch WHERE DOMAIN='em_div_history' "
            "AND SCOPE_JSON LIKE '%2099%'")).scalar()
    assert n == 2
    assert err and "codes failed" in err and "ZZ9005" in err
