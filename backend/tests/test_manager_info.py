"""manager_info_refresh 测试: eid_event_manager → eid_fund_manager_info 人员派生
(dev MySQL, 无 HTTP)。真 dev 库事件表存量真实经理行, 断言一律按测试姓名定界;
清理纪律: 事件行按 ANNOUNCE_DETAIL_ID(999101-999103)、人员行按 NAME(占位测试名,
确保不与真实经理姓名撞行)条件 DELETE, 前后各一次, 不触碰他行。

"事件表为空 → managers=0" 分支无法在共享 dev 库测(须清空 85 行真实事件, 禁止),
由实现自然覆盖(select 聚合无行 → insert_rows 空列表直接返回)。
"""
import datetime as dt

import pytest

from funddm.collectors.manager_info import manager_info_refresh
from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import t_event_manager, t_manager_info

# 占位姓名(非真实人名): 条件清理安全, 永不误删真实经理行
MGR_A, MGR_B, MGR_C = "测试经理张三", "测试经理李四", "测试经理王五"
NAMES = [MGR_A, MGR_B, MGR_C]
TEST_IDS = [999101, 999102, 999103]

D_EARLY = dt.date(2021, 3, 10)  # 张三较早事件
D_LATE = dt.date(2024, 8, 21)   # 张三较晚事件(重复经理)
D_B = dt.date(2023, 5, 2)       # 李四


def _event(udid, name, ctype, date):
    return {"ANNOUNCE_DETAIL_ID": udid, "EID_FUND_ID": "10781", "FUND_CODE": "863001",
            "FUND_SHORT_NAME": "测试基金", "CHANGE_TYPE": ctype, "MANAGER_NAME": name,
            "CHANGE_DATE": date, "CONFIDENCE": "HIGH", "PARSE_NOTE": None}


def _wipe(engine):
    with engine.begin() as c:
        c.execute(t_event_manager.delete().where(
            t_event_manager.c.ANNOUNCE_DETAIL_ID.in_(TEST_IDS)))
        c.execute(t_manager_info.delete().where(t_manager_info.c.NAME.in_(NAMES)))


@pytest.fixture
def clean_db():
    engine = get_engine()
    _wipe(engine)
    yield engine
    _wipe(engine)


def test_distinct_managers_min_date_idempotent(clean_db):
    """3 事件行(张三×2 重复) → 人员表恰好 2 行; FIRST_SEEN_DATE=各自最早变动日;
    ODKU 幂等: 重跑行数不增。占位属性列(GENDER/BIRTH_YEAR/EDUCATION/BIO)恒 NULL。"""
    engine = clean_db
    with engine.begin() as c:
        insert_rows(c, t_event_manager, [
            _event(999101, MGR_A, "新任", D_EARLY),
            _event(999102, MGR_B, "离任", D_B),
            _event(999103, MGR_A, "新任", D_LATE),  # 重复经理 → DISTINCT 去重
        ], ["CONFIDENCE"])  # ODKU 列集不可为空

    r = manager_info_refresh(engine)
    assert r["status"] == "DONE" and r["managers"] >= 2  # 全表派生计数含真实存量

    with engine.begin() as c:
        rows = c.execute(t_manager_info.select().where(
            t_manager_info.c.NAME.in_([MGR_A, MGR_B]))).mappings().all()
    assert len(rows) == 2, "重复经理按 NAME 去重, 每人一行"
    by = {m["NAME"]: m for m in rows}
    assert by[MGR_A]["FIRST_SEEN_DATE"] == D_EARLY   # 取其事件最早变动日
    assert by[MGR_B]["FIRST_SEEN_DATE"] == D_B
    assert by[MGR_A]["FIRST_SEEN_SOURCE"] == "FC100050"
    for m in rows:  # EID 无源占位列必须保持 NULL(待用户 ETL 从其他数据源补齐)
        assert m["GENDER"] is None and m["BIRTH_YEAR"] is None
        assert m["EDUCATION"] is None and m["BIO"] is None

    # ODKU 幂等: 同一事件集重跑, 行数不增
    r2 = manager_info_refresh(engine)
    assert r2["status"] == "DONE" and r2["managers"] == r["managers"]
    with engine.begin() as c:
        n = c.execute(t_manager_info.select().where(
            t_manager_info.c.NAME.in_([MGR_A, MGR_B]))).scalars().all()
    assert len(n) == 2


def test_change_date_null_falls_back_to_time_add_date(clean_db):
    """CHANGE_DATE NULL → COALESCE 回落 DATE(TIME_ADD) 作 FIRST_SEEN_DATE。"""
    engine = clean_db
    with engine.begin() as c:
        insert_rows(c, t_event_manager, [
            _event(999101, MGR_C, "其他", None),
        ], ["CONFIDENCE"])
        c.execute(t_event_manager.update().where(
            t_event_manager.c.ANNOUNCE_DETAIL_ID == 999101).values(
            TIME_ADD=dt.datetime(2020, 1, 5, 10, 30, 0)))

    r = manager_info_refresh(engine)
    assert r["status"] == "DONE"
    with engine.begin() as c:
        row = c.execute(t_manager_info.select().where(
            t_manager_info.c.NAME == MGR_C)).mappings().one()
    assert row["FIRST_SEEN_DATE"] == dt.date(2020, 1, 5)


def test_models_mirror_covers_manager_info():
    """镜像锁: 0004 建表与 models 双侧登记 eid_fund_manager_info(11 列, 序一致)。"""
    from tests.test_models_mirror import _parse_tables
    parsed = _parse_tables()
    assert parsed["eid_fund_manager_info"] == [
        "ID", "NAME", "FIRST_SEEN_SOURCE", "FIRST_SEEN_DATE", "GENDER", "BIRTH_YEAR",
        "EDUCATION", "BIO", "CAREER_START_DATE", "TIME_ADD", "TIME_UPDATE"]
