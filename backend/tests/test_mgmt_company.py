"""company_refresh 测试: dev MySQL + 假 client(不触真站, 无 HTTP)。

覆盖:
- 名单端点单次调用、无参数(2026-12-18 实证: 默认一次返回全部 150 家);
- 3 条合成行(C1/C2/C3, 非真实 71510000 系代码) → eid_fund_mgmt_company 恰 3 行,
  FULLNAME 原样、FIRST_SEEN_DATE=当日;
- EID 无源占位列(INCEPT_DATE/REG_CAPITAL/LEGAL_REP/WEBSITE/ADDRESS)恒 NULL;
- ODKU 幂等: 同 payload 重跑行数不增; FULLNAME 变更可更新, 而 FIRST_SEEN_DATE
  不在 update_cols → 重跑保留原值(手工预置旧日期验证);
- aaData 为空 → DONE, companies=0; client 异常 → FAILED(不落行)。
清理纪律: 仅按 COMPANY_CODE IN ('C1','C2','C3') 条件 DELETE, 前后各一次,
绝不触碰真实公司代码(如 71510000)行。
"""
import datetime as dt

import pytest

from funddm.collectors.mgmt_company import company_refresh
from funddm.db.engine import get_engine
from funddm.db.models import t_mgmt_company

# 合成公司代码(非真实 EID 码): 条件清理安全, 永不误删真实公司行
C1, C2, C3 = "C1", "C2", "C3"
CODES = [C1, C2, C3]
PATH = "/fund/disclose/fund_compay_affiche.do"


class _FakeClient:
    """get_json 形状与 EidClient 一致; 记录调用轨迹供断言。"""

    def __init__(self, payload=None, exc=None):
        self.payload, self.exc, self.calls = payload, exc, []

    def get_json(self, path, params=None):
        self.calls.append((path, params))
        if self.exc is not None:
            raise self.exc
        return self.payload


def _payload(names):
    return {"iTotalRecords": len(names), "iTotalDisplayRecords": len(names), "sEcho": 1,
            "aaData": [{"number": i + 1, "code": c, "name": n}
                       for i, (c, n) in enumerate(names)]}


def _wipe(engine):
    with engine.begin() as c:
        c.execute(t_mgmt_company.delete().where(t_mgmt_company.c.COMPANY_CODE.in_(CODES)))


@pytest.fixture
def clean_db():
    engine = get_engine()
    _wipe(engine)
    yield engine
    _wipe(engine)


def test_company_refresh_inserts_odku_idempotent(clean_db):
    """3 合成行 → 恰 3 行; 单次调用且无参数; 占位列恒 NULL;
    重跑(名称变更)仅 FULLNAME 更新, FIRST_SEEN_DATE 保留首次值。"""
    engine = clean_db
    client = _FakeClient(_payload([
        (C1, "测试公司甲基金管理有限公司"),
        (C2, "测试公司乙基金管理有限公司"),
        (C3, "测试公司丙基金管理有限公司"),
    ]))
    r = company_refresh(engine, client)
    assert r["status"] == "DONE" and r["companies"] == 3 and r["error"] is None
    assert client.calls == [(PATH, None)], "名单端点单次调用、无参数"

    with engine.begin() as c:
        rows = c.execute(t_mgmt_company.select().where(
            t_mgmt_company.c.COMPANY_CODE.in_(CODES)).order_by(
            t_mgmt_company.c.COMPANY_CODE)).mappings().all()
    assert len(rows) == 3
    assert [r["COMPANY_CODE"] for r in rows] == [C1, C2, C3]
    assert [r["FULLNAME"] for r in rows] == [
        "测试公司甲基金管理有限公司", "测试公司乙基金管理有限公司", "测试公司丙基金管理有限公司"]
    today = dt.date.today()
    for row in rows:
        assert row["FIRST_SEEN_DATE"] == today
        # EID 公司页无属性数据源 → 占位列恒 NULL(待用户 ETL 从其他数据源补齐)
        assert row["INCEPT_DATE"] is None and row["REG_CAPITAL"] is None
        assert row["LEGAL_REP"] is None
        assert row["WEBSITE"] is None and row["ADDRESS"] is None

    # 预置旧首见日, 验证 ODKU 不覆盖 FIRST_SEEN_DATE
    with engine.begin() as c:
        c.execute(t_mgmt_company.update().where(
            t_mgmt_company.c.COMPANY_CODE == C1).values(
            FIRST_SEEN_DATE=dt.date(2020, 1, 5)))

    # 重跑: 甲公司更名, 其余不变
    client2 = _FakeClient(_payload([
        (C1, "测试公司甲变更名基金管理有限公司"),
        (C2, "测试公司乙基金管理有限公司"),
        (C3, "测试公司丙基金管理有限公司"),
    ]))
    r2 = company_refresh(engine, client2)
    assert r2["status"] == "DONE" and r2["companies"] == 3, "ODKU 幂等: 行数不增"
    with engine.begin() as c:
        row = c.execute(t_mgmt_company.select().where(
            t_mgmt_company.c.COMPANY_CODE == C1)).mappings().one()
    assert row["FULLNAME"] == "测试公司甲变更名基金管理有限公司"  # update_cols 含 FULLNAME
    assert row["FIRST_SEEN_DATE"] == dt.date(2020, 1, 5)  # 不在 update_cols → 保留原值


def test_company_refresh_empty_aadata_done_zero(clean_db):
    """aaData 为空 → DONE, companies=0, 不落任何测试行。"""
    engine = clean_db
    r = company_refresh(engine, _FakeClient(_payload([])))
    assert r["status"] == "DONE" and r["companies"] == 0
    with engine.begin() as c:
        n = c.execute(t_mgmt_company.select().where(
            t_mgmt_company.c.COMPANY_CODE.in_(CODES))).scalars().all()
    assert n == []


def test_company_refresh_client_error_failed(clean_db):
    """client.get_json 异常 → FAILED, companies=0, error 非空, 不落行。"""
    engine = clean_db
    r = company_refresh(engine, _FakeClient(exc=RuntimeError("network down")))
    assert r["status"] == "FAILED" and r["companies"] == 0 and r["error"]
    with engine.begin() as c:
        n = c.execute(t_mgmt_company.select().where(
            t_mgmt_company.c.COMPANY_CODE.in_(CODES))).scalars().all()
    assert n == []


def test_models_mirror_covers_mgmt_company():
    """镜像锁: 0005 建表与 models 双侧登记 eid_fund_mgmt_company(11 列, 序一致)。"""
    from tests.test_models_mirror import _parse_tables
    parsed = _parse_tables()
    assert parsed["eid_fund_mgmt_company"] == [
        "ID", "COMPANY_CODE", "FULLNAME", "FIRST_SEEN_DATE", "INCEPT_DATE",
        "REG_CAPITAL", "LEGAL_REP", "WEBSITE", "ADDRESS", "TIME_ADD", "TIME_UPDATE"]
