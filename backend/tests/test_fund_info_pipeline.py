"""fund-info-pipeline 编排测试(全依赖 monkeypatch, 无真站; 仅 _ensure_skeleton 用 dev 库哨兵)。

覆盖三层:
1. EidClient.validate_fund HTTP 契约(responses, 仿 test_client): 表单 cFundCode/t
   urlencoded + 标准头; isSuccess=true → str(fundId); false(不在架)/非 JSON/网络
   异常/HTTP 非 200 → None; 单次尝试不重试(节流器只 acquire 一次)。
2. 编排(全 monkeypatch 于 pipelines.fund_info 模块): 逐基金 validate → 骨架 →
   gaiyao → FC100050 月度切片; 非在架跳过不发概要; gaiyao 失败记 codes_failed
   续跑下一只; 收尾四步(pdf 定向清仓/事件解析/人员派生/份额刷新)整批一次且
   fund_codes=全部请求码; 空码清单不出门(防 pdf_backlog 空 IN 退化为全量)。
3. _ensure_skeleton 真库(dev MySQL 哨兵码 ZZSK*, 前后条件清理): 无行建
   SKELETON; 重跑不重复; FULL 行不降级不触碰; EID_FUND_ID 相撞(不同码同
   fundId)时 ODKU no-op —— 不增行不改既有 FUND_CODE/INFO_STATUS。
"""
import datetime as dt
import urllib.parse

import pytest
import responses
import sqlalchemy as sa

import funddm.pipelines.fund_info as pi
from funddm.collectors.gaiyao import month_slices
from funddm.coord.ratelimit import LocalRateLimiter
from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import t_fund_info
from funddm.eid.client import EidClient
from funddm.eid.endpoints import ENDPOINTS
from funddm.pipelines.fund_info import fund_info_pipeline

BASE = "https://eid.csrc.gov.cn"
VAL_URL = BASE + "/fund/disclose/validate_fund.do"

# ---- 编排哨兵码(库中先验不存在的假码, 编排层全部 monkeypatch 不触库) ----
OK1, OK2, OFF, BAD = "ZZPP01", "ZZPP02", "ZZPP03", "ZZPP04"
FID1, FID2 = "ZZFID01", "ZZFID02"
W06, W07 = ("2025-06-01", "2025-06-30"), ("2025-07-01", "2025-07-15")


# ============================== 1) client.validate_fund ==============================

class NoSleepLimiter(LocalRateLimiter):
    def __init__(self):
        super().__init__(0.001, 0.001)  # acquire 已覆写, 间隔不生效
    def acquire(self, _now=None): return 0.0


class CountingLimiter(NoSleepLimiter):
    def __init__(self):
        super().__init__()
        self.calls = 0
    def acquire(self, _now=None):
        self.calls += 1
        return 0.0


def make(limiter=None):
    return EidClient(settings=None, limiter=limiter or NoSleepLimiter())


@responses.activate
def test_validate_fund_ok_form_and_headers():
    """在架: isSuccess=true → str(fundId); 表单 urlencoded(cFundCode+t) 且带标准头。"""
    responses.add(responses.POST, VAL_URL, json={"fundId": 470, "isSuccess": True}, status=200)
    assert make().validate_fund("110022") == "470"
    req = responses.calls[0].request
    body = req.body.decode() if isinstance(req.body, bytes) else req.body
    q = {k: v[0] for k, v in urllib.parse.parse_qs(body).items()}
    assert q["cFundCode"] == "110022" and q.get("t")  # 探测参数 + 随机 t
    assert req.headers["X-Requested-With"] == "XMLHttpRequest"
    assert "eid.csrc.gov.cn" in req.headers["Referer"]


@responses.activate
def test_validate_fund_not_on_eid():
    responses.add(responses.POST, VAL_URL, json={"isSuccess": False}, status=200)
    assert make().validate_fund("006335") is None  # QDII 美元份额等不在架 → None


@responses.activate
def test_validate_fund_bad_body():
    responses.add(responses.POST, VAL_URL, body="<html>err</html>", status=200,
                  content_type="text/html")
    assert make().validate_fund("110022") is None  # 非 JSON → None 不外抛


@responses.activate
def test_validate_fund_network_error_and_no_retry():
    """网络异常/5xx → None; 非关键探测单次尝试, 节流器只 acquire 一次。"""
    import requests as _rq
    lim = CountingLimiter()
    responses.add(responses.POST, VAL_URL, body=_rq.exceptions.ConnectionError())
    assert make(limiter=lim).validate_fund("110022") is None
    assert lim.calls == 1
    responses.add(responses.POST, VAL_URL, status=503)
    assert make(limiter=lim).validate_fund("110022") is None
    assert lim.calls == 2


def test_validate_endpoint_registered():
    assert ENDPOINTS["validate"] == "/fund/disclose/validate_fund.do"


# ============================== 2) 编排(monkeypatch 全依赖) ==============================

class FakeSettings:
    data_root = "./data/raw"   # 收尾步骤全被替换, 永不真读
    base_url = BASE


class FakeClient:
    """仅实现 pipeline 直接依赖: validate_fund(可注入异常/None/fundId)。"""

    def __init__(self, validate_map, flow):
        self.validate_map, self.flow = validate_map, flow

    def validate_fund(self, code):
        self.flow.append(("validate", code))
        v = self.validate_map[code]
        if isinstance(v, Exception):
            raise v
        return v


class Rig:
    """编排层全依赖替身: 记录调用序(flow)与调用参数, 断言编排契约。"""

    def __init__(self, validate_map, gaiyao_map=None):
        self.flow = []
        self.client = FakeClient(validate_map, self.flow)
        self.gaiyao_map = gaiyao_map or {}
        self.gaiyao_calls = []
        self.bulletin_calls = []
        self.skeleton_calls = []
        self.post = {"pdf": [], "events": [], "manager": [], "shareclass": []}

    def install(self, monkeypatch):
        rig = self

        def fake_gaiyao(engine, client, store, settings, *, fund_code, start_date, end_date):
            rig.flow.append(("gaiyao", fund_code))
            rig.gaiyao_calls.append((fund_code, start_date, end_date))
            st = rig.gaiyao_map.get(fund_code, "DONE")
            return {"status": st, "funds": 1, "classes": 0, "pdfs": 0,
                    "error": None if st == "DONE" else "boom"}

        class FakeBulletin:
            def __init__(self, *a, codes=None, fund_code=None, start_date=None,
                         end_date=None, **kw):
                rig.flow.append(("bulletin", fund_code))
                rig.bulletin_calls.append({"codes": codes, "fund_code": fund_code,
                                           "start_date": start_date, "end_date": end_date})
            def run(self):
                return {"status": "DONE", "requests": 1, "rows": 1}

        def fake_skeleton(engine, code, fund_id):
            rig.flow.append(("skeleton", code))
            rig.skeleton_calls.append((code, fund_id))
            return "inserted"

        def fake_pdf(engine, client, data_root, settings, *, limit, report_codes,
                     fund_codes, order_desc):
            rig.flow.append(("pdf",))
            rig.post["pdf"].append({"limit": limit, "report_codes": report_codes,
                                    "fund_codes": fund_codes, "order_desc": order_desc,
                                    "data_root": data_root})
            return {"status": "DONE", "done": 0, "error": None}

        def fake_events(engine, client, *, lookback_days, data_root):
            rig.flow.append(("events",))
            rig.post["events"].append({"lookback_days": lookback_days,
                                       "data_root": data_root})
            return {"status": "DONE"}

        def fake_manager(engine):
            rig.flow.append(("manager",))
            rig.post["manager"].append(engine)
            return {"status": "DONE", "managers": 0, "error": None}

        def fake_shareclass(engine, data_root):
            rig.flow.append(("shareclass",))
            rig.post["shareclass"].append(data_root)
            return {"status": "DONE", "codes": 0}

        monkeypatch.setattr(pi, "gaiyao_refresh", fake_gaiyao)
        monkeypatch.setattr(pi, "BulletinIndexCollector", FakeBulletin)
        monkeypatch.setattr(pi, "_ensure_skeleton", fake_skeleton)
        monkeypatch.setattr(pi, "pdf_backlog", fake_pdf)
        monkeypatch.setattr(pi, "parse_recent_events", fake_events)
        monkeypatch.setattr(pi, "manager_info_refresh", fake_manager)
        monkeypatch.setattr(pi, "shareclass_refresh", fake_shareclass)


def _run(rig, monkeypatch, codes, start="2025-06-01", end="2025-07-15"):
    rig.install(monkeypatch)
    return fund_info_pipeline("eng", rig.client, "store", FakeSettings(),
                              codes=codes, start_date=start, end_date=end)


def test_pipeline_order_and_post_steps(monkeypatch):
    """双基金全绿: 逐基金 validate→骨架→概要→FC100050 双月切片; 收尾整批一次。"""
    rig = Rig({OK1: FID1, OK2: FID2})
    stats = _run(rig, monkeypatch, [OK1, OK2])
    assert stats["status"] == "DONE"
    assert stats["codes_ok"] == [OK1, OK2]
    assert stats["codes_failed"] == [] and stats["skipped_not_on_eid"] == []
    assert rig.flow == [
        ("validate", OK1), ("skeleton", OK1), ("gaiyao", OK1),
        ("bulletin", OK1), ("bulletin", OK1),
        ("validate", OK2), ("skeleton", OK2), ("gaiyao", OK2),
        ("bulletin", OK2), ("bulletin", OK2),
        ("pdf",), ("events",), ("manager",), ("shareclass",)]
    assert rig.skeleton_calls == [(OK1, FID1), (OK2, FID2)]
    assert rig.gaiyao_calls == [(OK1, "2025-06-01", "2025-07-15"),
                                (OK2, "2025-06-01", "2025-07-15")]
    # 月度切片: 6/1~7/15 → 2 窗 × 每基金, codes 恒 FC100050, fund_code 逐基金
    assert [(b["start_date"], b["end_date"]) for b in rig.bulletin_calls] == [W06, W07] * 2
    assert all(b["codes"] == ["FC100050"] for b in rig.bulletin_calls)
    assert [b["fund_code"] for b in rig.bulletin_calls] == [OK1, OK1, OK2, OK2]
    # 收尾: 四步各一次; pdf 定向(FC100050 × 全部码, 500 上限, 最新优先)
    assert len(rig.post["pdf"]) == 1
    p = rig.post["pdf"][0]
    assert p == {"limit": 500, "report_codes": ["FC100050"],
                 "fund_codes": [OK1, OK2], "order_desc": True,
                 "data_root": FakeSettings.data_root}
    assert len(rig.post["manager"]) == 1 and len(rig.post["shareclass"]) == 1
    assert rig.post["shareclass"][0] == FakeSettings.data_root


def test_pipeline_skips_not_on_eid(monkeypatch):
    """非在架码: 跳过且不发骨架/概要/切片; 收尾仍整批一次且 fund_codes=全部请求码。"""
    rig = Rig({OK1: FID1, OFF: None})
    stats = _run(rig, monkeypatch, [OK1, OFF])
    assert stats["status"] == "DONE"
    assert stats["skipped_not_on_eid"] == [OFF] and stats["codes_ok"] == [OK1]
    assert ("skeleton", OFF) not in rig.flow and ("gaiyao", OFF) not in rig.flow
    assert all(b["fund_code"] == OK1 for b in rig.bulletin_calls)
    assert [t for t in rig.flow if t[0] == "pdf"] == [("pdf",)]  # 收尾恰好一次
    assert rig.post["pdf"][0]["fund_codes"] == [OK1, OFF]


def test_pipeline_failed_code_continues(monkeypatch):
    """单基金概要失败: 记 codes_failed 并跳过其切片, 后续基金照跑, 整体仍 DONE。"""
    rig = Rig({BAD: FID2, OK2: FID2}, gaiyao_map={BAD: "FAILED"})
    stats = _run(rig, monkeypatch, [BAD, OK2])
    assert stats["status"] == "DONE"
    assert stats["codes_failed"] == [BAD] and stats["codes_ok"] == [OK2]
    assert ("skeleton", BAD) in rig.flow          # 骨架先行(概要失败前已建)
    assert ("bulletin", BAD) not in rig.flow      # 概要失败 → 该码不进经理公告切片
    assert [t for t in rig.flow if t[0] == "gaiyao"] == [("gaiyao", BAD), ("gaiyao", OK2)]
    assert [b["fund_code"] for b in rig.bulletin_calls] == [OK2, OK2]
    assert stats["error"] and BAD in stats["error"]
    assert len(rig.post["pdf"]) == 1              # 收尾不因单码失败缺席


def test_pipeline_all_failed_marks_failed(monkeypatch):
    """全部基金失败 → status=FAILED(CLI 退出码非 0), 收尾步骤仍执行完账。"""
    rig = Rig({BAD: FID2}, gaiyao_map={BAD: "FAILED"})
    stats = _run(rig, monkeypatch, [BAD])
    assert stats["status"] == "FAILED"
    assert stats["codes_failed"] == [BAD]
    assert [t for t in rig.flow if t[0] == "shareclass"] == [("shareclass",)]


def test_pipeline_all_skipped_done(monkeypatch):
    """全部非在架: 无事可做仍 DONE(跳过清单即运维信号), 收尾照常收口。"""
    rig = Rig({OFF: None})
    stats = _run(rig, monkeypatch, [OFF])
    assert stats["status"] == "DONE" and stats["skipped_not_on_eid"] == [OFF]
    assert [t for t in rig.flow if t[0] in ("pdf", "events", "manager", "shareclass")] == [
        ("pdf",), ("events",), ("manager",), ("shareclass",)]


def test_pipeline_default_end_today(monkeypatch):
    """end 缺省=今日: 切片窗口覆盖 start..today(复用 month_slices), lookback 覆盖全窗。"""
    rig = Rig({OK1: FID1})
    rig.install(monkeypatch)
    stats = fund_info_pipeline("eng", rig.client, "store", FakeSettings(),
                               codes=[OK1], start_date="2025-06-01", end_date=None)
    assert stats["status"] == "DONE"
    today = dt.date.today().isoformat()
    expected = list(month_slices("2025-06-01", today))  # 单基金: 每窗 1 次
    assert [(b["start_date"], b["end_date"]) for b in rig.bulletin_calls] == expected
    assert rig.post["events"][0]["lookback_days"] == \
        (dt.date.today() - dt.date(2025, 6, 1)).days + 10


def test_pipeline_empty_codes_guard(monkeypatch):
    """空码清单: 不出门(防 pdf_backlog 空 IN 过滤退化为全量下载)。"""
    rig = Rig({})
    stats = _run(rig, monkeypatch, [])
    assert stats["status"] == "FAILED" and stats["error"]
    assert rig.flow == [] and rig.post["pdf"] == []


def test_pipeline_codes_dedup(monkeypatch):
    """重复码去重保序: 同码只跑一轮。"""
    rig = Rig({OK1: FID1})
    stats = _run(rig, monkeypatch, [OK1, OK1])
    assert stats["codes_ok"] == [OK1]
    assert [t for t in rig.flow if t[0] == "validate"] == [("validate", OK1)]
    assert len(rig.bulletin_calls) == 2


# ============================== 3) _ensure_skeleton(dev 库哨兵) ==============================

SK_C1, SK_C2, SK_C3, SK_C4 = "ZZSK01", "ZZSK02", "ZZSK03", "ZZSK04"


def _wipe_sk(engine):
    with engine.begin() as c:
        c.execute(sa.text("DELETE FROM eid_fund_info "
                          "WHERE FUND_CODE LIKE 'ZZSK%' OR EID_FUND_ID LIKE 'ZZSK%'"))


@pytest.fixture
def sk_db():
    engine = get_engine()
    _wipe_sk(engine)
    yield engine
    _wipe_sk(engine)
    with engine.begin() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_info "
                              "WHERE FUND_CODE LIKE 'ZZSK%' OR EID_FUND_ID LIKE 'ZZSK%'")).scalar()
    assert n == 0


def test_skeleton_insert_then_exists(sk_db):
    assert pi._ensure_skeleton(sk_db, SK_C1, "ZZSKF1") == "inserted"
    with sk_db.connect() as c:
        row = c.execute(sa.text("SELECT EID_FUND_ID, FUND_CODE, INFO_STATUS FROM eid_fund_info "
                                "WHERE FUND_CODE=:c"), {"c": SK_C1}).mappings().one()
    assert row == {"EID_FUND_ID": "ZZSKF1", "FUND_CODE": SK_C1, "INFO_STATUS": "SKELETON"}
    assert pi._ensure_skeleton(sk_db, SK_C1, "ZZSKF1") == "exists"  # 重跑幂等
    with sk_db.begin() as c:
        assert c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_info "
                                 "WHERE FUND_CODE=:c"), {"c": SK_C1}).scalar() == 1


def test_skeleton_never_downgrades_full(sk_db):
    """既有 FULL 家族行: 只认 exists, INFO_STATUS/EID_FUND_ID 恒不触碰。"""
    with sk_db.begin() as c:
        insert_rows(c, t_fund_info, [{"EID_FUND_ID": "ZZSKF2", "FUND_CODE": SK_C2,
                                      "INFO_STATUS": "FULL"}], ["INFO_STATUS"])
    assert pi._ensure_skeleton(sk_db, SK_C2, "ZZSKF2") == "exists"
    with sk_db.connect() as c:
        row = c.execute(sa.text("SELECT EID_FUND_ID, INFO_STATUS FROM eid_fund_info "
                                "WHERE FUND_CODE=:c"), {"c": SK_C2}).mappings().one()
    assert row == {"EID_FUND_ID": "ZZSKF2", "INFO_STATUS": "FULL"}


def test_skeleton_fundid_drift_no_dup_row(sk_db):
    """同码 fundId 漂移(既有行 EID_FUND_ID≠validate 值): 保守不建重复行不动旧行。"""
    with sk_db.begin() as c:
        insert_rows(c, t_fund_info, [{"EID_FUND_ID": "ZZSKF3", "FUND_CODE": SK_C3,
                                      "INFO_STATUS": "FULL"}], ["INFO_STATUS"])
    assert pi._ensure_skeleton(sk_db, SK_C3, "ZZSKF9") == "exists"
    with sk_db.connect() as c:
        rows = c.execute(sa.text("SELECT EID_FUND_ID, INFO_STATUS FROM eid_fund_info "
                                 "WHERE FUND_CODE=:c"), {"c": SK_C3}).mappings().all()
    assert len(rows) == 1 and rows[0]["EID_FUND_ID"] == "ZZSKF3"


def test_skeleton_odku_noop_on_fundid_collision(sk_db):
    """不同码同 fundId(UK_EID_FUND_ID 相撞): ODKU no-op —— 不增行、不改既有码/状态。"""
    assert pi._ensure_skeleton(sk_db, SK_C1, "ZZSKF1") == "inserted"
    assert pi._ensure_skeleton(sk_db, SK_C4, "ZZSKF1")  # ZZSK04 无行 → 尝试建 → UK 相撞
    with sk_db.connect() as c:
        rows = c.execute(sa.text("SELECT FUND_CODE, INFO_STATUS FROM eid_fund_info "
                                 "WHERE EID_FUND_ID='ZZSKF1'")).mappings().all()
    assert len(rows) == 1
    assert rows[0]["FUND_CODE"] == SK_C1 and rows[0]["INFO_STATUS"] == "SKELETON"


# ============================== 4) 增量窗口候选集(dev 库哨兵) ==============================

BC1, BC2 = "ZZSK91", "ZZSK92"          # 候选哨兵基金码(91=仅旧公告, 92=近期有公告)
B_UD1, B_UD2 = 999901, 999902          # 哨兵公告 UPLOAD_INFO_DETAIL_ID
BATCH_DOM = "fund_detail"


def _wipe_bc(engine):
    with engine.begin() as c:
        c.execute(sa.text("DELETE FROM eid_bulletin WHERE FUND_CODE IN :cs "
                          "OR UPLOAD_INFO_DETAIL_ID IN :u")
                  .bindparams(sa.bindparam("cs", expanding=True),
                              sa.bindparam("u", expanding=True)),
                  {"cs": [BC1, BC2, BC3], "u": [B_UD1, B_UD2, B_UD3]})
        c.execute(sa.text("DELETE FROM eid_fund_info WHERE FUND_CODE IN :cs "
                          "OR EID_FUND_ID LIKE 'ZZSKBC%'")
                  .bindparams(sa.bindparam("cs", expanding=True)),
                  {"cs": [BC1, BC2, BC3]})


@pytest.fixture
def bc_db():
    engine = get_engine()
    _wipe_bc(engine)
    yield engine
    _wipe_bc(engine)
    with engine.begin() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM eid_bulletin WHERE FUND_CODE IN "
                              ":cs").bindparams(sa.bindparam("cs", expanding=True)),
                      {"cs": [BC1, BC2]}).scalar()
    assert n == 0


def test_skeleton_candidates_days_window(bc_db):
    """【场景】增量窗口候选集: days 设窗 → 仅近期有公告活动的 SKELETON 入选,
    只有旧公告的骨架被排除; days=None → 全量骨架(旧口径)。
    【基金: ZZSK91(仅2026-10-01旧公告) / ZZSK92(今日新公告) — 哨兵】"""
    from funddm.collectors.fund_info import _skeleton_candidates
    eng = bc_db
    today = dt.date.today()
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO eid_fund_info (EID_FUND_ID, FUND_CODE, INFO_STATUS) "
                          "VALUES ('ZZSKBC91', :code1, 'SKELETON'), "
                          "('ZZSKBC92', :code2, 'SKELETON')"),
                  {"code1": BC1, "code2": BC2})
        c.execute(sa.text("INSERT INTO eid_bulletin (UPLOAD_INFO_DETAIL_ID, REPORT_CODE, "
                          "REPORT_NAME, FUND_CODE, UPLOAD_DATE) VALUES "
                          "(999901, 'FA010070', '哨兵旧概要', :code1, '2026-10-01'), "
                          "(999902, 'FA010070', '哨兵新概要', :code2, :today)"),
                  {"code1": BC1, "code2": BC2, "today": today.isoformat()})
    got = {r["code"] for r in _skeleton_candidates(eng, limit=500, since=BC_AND(today, 10))}
    assert BC2 in got and BC1 not in got                   # 只近10天有公告活动的
    got_all = {r["code"] for r in _skeleton_candidates(eng, limit=500, since=None)}
    assert {BC1, BC2} <= got_all                           # None=旧口径全量骨架


def BC_AND(today, n):
    return (today - dt.timedelta(days=n)).isoformat()


# ============================== 5) 详情页回填只补不洗(dev 库哨兵+responses) ==============================

BC3 = "ZZSK93"                          # 只补不洗哨兵基金码
B_UD3 = 999903
DET_URL_SUFFIX = "/fund/disclose/fund_detail.do"


def test_backfill_coalesce_no_wipe(bc_db, tmp_path, monkeypatch):
    """【场景】详情页回填对已有字段只补不洗: 概要已落 经理=王剑 的 SKELETON 基金,
    详情页无经理字段 → 回填后 MANAGER_NAME 不得被冲成 NULL(563130 实证回归);
    全称/状态正常补齐 FULL。【基金: ZZSK93 — 哨兵】"""
    import responses as rps
    from funddm.collectors.fund_info import fund_info_backlog
    from funddm.config import get_settings
    s = get_settings()
    eng = bc_db
    today = dt.date.today()
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO eid_fund_info (EID_FUND_ID, FUND_CODE, INFO_STATUS, "
                          "MANAGER_NAME) VALUES ('ZZSKBC93', :code, 'SKELETON', '王剑')"),
                  {"code": BC3})
        c.execute(sa.text("INSERT INTO eid_bulletin (UPLOAD_INFO_DETAIL_ID, REPORT_CODE, "
                          "REPORT_NAME, FUND_CODE, UPLOAD_DATE) VALUES "
                          "(999903, 'FA010070', '哨兵概要', :code, :today)"),
                  {"code": BC3, "today": today.isoformat()})
    detail_html = ("<html><tr><td>基金全称</td><td>哨兵测试基金有限公司</td></tr>"
                   "<tr><td>基金成立日期</td><td>2026-12-24</td></tr>"
                   "<tr><td>基金类型</td><td>股票型</td></tr></html>")

    class S2:
        base_url = "https://eid.csrc.gov.cn"
        request_timeout = 5
        min_interval = 0.0
        max_interval = 0.0

    class FakeClient:
        def __init__(self):
            self.calls = []

        def get(self, path, params=None):
            self.calls.append(path)
            body = detail_html.encode("utf-8")
            from funddm.eid.client import FetchResult
            return FetchResult(status_code=200, content=body, content_type="text/html",
                               url=s.base_url + path)

    fc = FakeClient()
    monkeypatch.setattr("funddm.collectors.fund_info.is_backed_off",
                        lambda *a, **k: False)
    # 候选集隔离: 只指向哨兵基金 —— 严禁让测试的 days 窗口扫到真站 SKELETON
    # (2026-12-27 教训: 无限定跑真库, FakeClient 假详情污染 50 只真实新基金)
    monkeypatch.setattr("funddm.collectors.fund_info._skeleton_candidates",
                        lambda engine, limit, since: [{"fid": "ZZSKBC93", "code": BC3}])
    stats = fund_info_backlog(eng, fc, str(tmp_path), S2, limit=50, days=10)
    assert stats["status"] == "DONE"
    with eng.begin() as c:
        row = c.execute(sa.text("SELECT INFO_STATUS, FULL_NAME, FOUND_DATE, MANAGER_NAME "
                                "FROM eid_fund_info WHERE FUND_CODE=:code"),
                        {"code": BC3}).mappings().one()
    assert row["INFO_STATUS"] == "FULL"             # 全称/成立日命中 → FULL
    assert "哨兵测试基金" in (row["FULL_NAME"] or "")
    assert row["FOUND_DATE"] == dt.date(2026, 12, 24)
    assert row["MANAGER_NAME"] == "王剑"             # 详情页无经理 → 只补不洗不冲掉
