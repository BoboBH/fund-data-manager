"""shareclass_refresh 测试: dev MySQL + tmp raw nav 目录, 无 HTTP。

覆盖:
- 聚合规则: 按 CODE 分组; (EID_FUND_ID, CLASS_CODE) 取净值天数最多的组合;
  NAME 取该组合下出现次数最多的 shortName(同码多简称变体时取众数);
  SHARE_SEQ 取 NAME 尾部连续大写字母(非字母结尾 → None);
  EXCHANGE: 含 ETF/LOF 按代码前缀推断(5/6→SSE, 1→SZSE), 其余 NULL;
  INCEPTION_DATE 用族成立日(eid_fund_info.FOUND_DATE), 族缺 → NULL。
- ODKU 幂等: 同一 raw 重跑行数不增(UK CODE 每码一行)。
- 清理纪律: 仅按 EID_FUND_ID / CODE 集合条件 DELETE(前后各一次), 不触碰他行。
"""
import json
import sqlalchemy as sa
import pytest

from funddm.collectors.shareclass import shareclass_refresh
from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import t_fund_info, t_shareclass

FIDA, FIDB = "990001", "990002"
FIDC = "990003"  # 不存在的族(不种行) → INCEPTION_DATE NULL 分支
CODE_A1, CODE_A2, CODE_B1 = "010001", "010002", "010003"
CODE_ETF, CODE_LOF = "510300", "160706"
CODES = [CODE_A1, CODE_A2, CODE_B1, CODE_ETF, CODE_LOF]
FOUND_A, FOUND_B = "2004-06-22", "2015-03-19"

# 与 test_fund_detail 一致的 RESET_COLS 口径(种入新族行, 先删后插等价于重置)
RESET_COLS = ["FULL_NAME", "FOUND_DATE", "CUSTODIAN_NAME", "MANAGER_NAME",
              "FUND_TYPE_NAME", "ORGAN_NAME", "MGMT_FEE_RATE", "CUSTODY_FEE_RATE",
              "INFO_STATUS"]


def _nav_row(code, name, fid, cls, date):
    return {"code": code, "shortName": name,
            "classification": {"code": cls},
            "fund": {"idStr": fid}, "valuationDate": date}


def _write_page(root, rel, rows):
    p = root / "nav_snapshot" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"iTotalRecords": len(rows), "iTotalDisplayRecords": len(rows),
                             "aaData": rows}, ensure_ascii=False), encoding="utf-8")


def _wipe(engine):
    """条件清理(仅测试专用 ID), 前后各跑一次。"""
    with engine.begin() as c:
        c.execute(t_fund_info.delete().where(t_fund_info.c.EID_FUND_ID.in_([FIDA, FIDB, FIDC])))
        c.execute(t_shareclass.delete().where(t_shareclass.c.CODE.in_(CODES)))


def _seed(engine):
    with engine.begin() as c:
        insert_rows(c, t_fund_info, [
            {"EID_FUND_ID": FIDA, "FUND_CODE": CODE_A1, "SHORT_NAME": "X",
             "FOUND_DATE": FOUND_A, "INFO_STATUS": "SKELETON"},
            {"EID_FUND_ID": FIDB, "FUND_CODE": CODE_B1, "SHORT_NAME": "Y",
             "FOUND_DATE": FOUND_B, "INFO_STATUS": "SKELETON"},
        ], RESET_COLS)


@pytest.fixture
def clean_db():
    engine = get_engine()
    _wipe(engine)
    yield engine
    _wipe(engine)


def test_aggregate_and_seed_dates(tmp_path, clean_db):
    """3 码 3 行: 天数最多组合胜出、NAME 众数、SHARE_SEQ 尾字母、族成立日播种。"""
    engine = clean_db
    _seed(engine)
    # page1: 010001 胜出组合 (FIDA,2030-1030) 3 个估值日, 简称变体 X A×2 / X C×1;
    #        010002 同族第二档; 010003 单档族 B(简称以数字结尾 → SHARE_SEQ NULL 探针)
    _write_page(tmp_path, "2026-12-17/page_000000.json", [
        _nav_row(CODE_A1, "X A", FIDA, "2030-1030", "2026-12-15"),
        _nav_row(CODE_A1, "X A", FIDA, "2030-1030", "2026-12-16"),
        _nav_row(CODE_A1, "X C", FIDA, "2030-1030", "2026-12-17"),  # 简称变体(非众数)
        _nav_row(CODE_A2, "X C", FIDA, "2030-1040", "2026-12-17"),
        _nav_row(CODE_B1, "沪深300", FIDB, "-", "2026-12-17"),
    ])
    # page2: 010001 竞争组合只有 1 个估值日 → 输给 page1 组合;
    #        010003 增加天数(组合不变, NAME 仍唯一)
    _write_page(tmp_path, "2026-12-16/page_000300.json", [
        _nav_row(CODE_A1, "X A", FIDA, "9999-9999", "2026-12-17"),  # 少天数组合
        _nav_row(CODE_B1, "沪深300", FIDB, "-", "2026-12-16"),
    ])
    r = shareclass_refresh(engine, str(tmp_path))
    assert r["status"] == "DONE" and r["codes"] == 3 and r["error"] is None

    with engine.begin() as c:
        rows = c.execute(t_shareclass.select().where(
            t_shareclass.c.CODE.in_([CODE_A1, CODE_A2, CODE_B1]))).mappings().all()
    assert len(rows) == 3, "UK CODE 每码一行"
    by = {m["CODE"]: m for m in rows}
    assert by[CODE_A1]["EID_FUND_ID"] == FIDA
    assert by[CODE_A1]["CLASS_CODE"] == "2030-1030"  # 净值天数最多的组合胜出
    assert by[CODE_A1]["NAME"] == "X A"              # 组合内简称众数
    assert by[CODE_A1]["SHARE_SEQ"] == "A"           # 尾部大写字母
    assert by[CODE_A1]["INCEPTION_DATE"].isoformat() == FOUND_A  # 族成立日播种
    assert by[CODE_A2]["SHARE_SEQ"] == "C"
    assert by[CODE_A2]["INCEPTION_DATE"].isoformat() == FOUND_A
    assert by[CODE_B1]["NAME"] == "沪深300"
    assert by[CODE_B1]["SHARE_SEQ"] is None          # 纯名称尾部非字母 → NULL
    assert by[CODE_B1]["EXCHANGE"] is None
    assert by[CODE_B1]["INCEPTION_DATE"].isoformat() == FOUND_B

    # ODKU 幂等: 同一 raw 重跑, 行数不增
    r2 = shareclass_refresh(engine, str(tmp_path))
    assert r2["status"] == "DONE" and r2["codes"] == 3
    with engine.begin() as c:
        n = c.execute(t_shareclass.select().where(
            t_shareclass.c.CODE.in_([CODE_A1, CODE_A2, CODE_B1]))).scalars().all()
    assert len(n) == 3


def test_exchange_infer(tmp_path, clean_db):
    """ETF/LOF 交易所推断: 5 开头→SSE, 1 开头→SZSE; INCEPTION_DATE 族缺→NULL。"""
    engine = clean_db
    # 仅种 FIDA/FIDB; ETF 归属已种族 FIDA, LOF 归属不存在的族 FIDC → INCEPTION_DATE NULL
    _seed(engine)
    _write_page(tmp_path, "2026-12-17/page_000000.json", [
        _nav_row(CODE_ETF, "沪深300ETF", FIDA, "2030-1030", "2026-12-17"),
        _nav_row(CODE_LOF, "Y LOF", FIDC, "-", "2026-12-17"),
    ])
    r = shareclass_refresh(engine, str(tmp_path))
    assert r["status"] == "DONE" and r["codes"] == 2
    with engine.begin() as c:
        rows = c.execute(t_shareclass.select().where(
            t_shareclass.c.CODE.in_([CODE_ETF, CODE_LOF]))).mappings().all()
    by = {m["CODE"]: m for m in rows}
    assert by[CODE_ETF]["EXCHANGE"] == "SSE"    # code[0]='5'
    assert by[CODE_LOF]["EXCHANGE"] == "SZSE"   # code[0]='1'
    assert by[CODE_ETF]["INCEPTION_DATE"].isoformat() == FOUND_A
    assert by[CODE_LOF]["INCEPTION_DATE"] is None  # 族缺 → NULL


def test_models_mirror_covers_shareclass():
    """镜像锁: 0002 建表+0003 更名+0006 富化扩列后与 models 双侧登记(18 列, 序一致)。"""
    from tests.test_models_mirror import _parse_tables
    parsed = _parse_tables()
    assert "fund_shareclass_info" not in parsed  # 0003 已更名, 旧名不再登记
    assert "eid_fund_shareclass_info" in parsed
    assert parsed["eid_fund_shareclass_info"] == ["ID", "CODE", "EID_FUND_ID", "CLASS_CODE",
                                              "NAME", "SHARE_SEQ", "EXCHANGE",
                                              "INCEPTION_DATE", "TIME_ADD", "TIME_UPDATE",
                                              "MGMT_FEE_RATE", "CUSTODY_FEE_RATE",
                                              "SALES_FEE_RATE", "SUBS_STATUS",
                                              "SUBS_STATUS_DATE", "MAX_PURCHASE",
                                              "MIN_PURCHASE", "ENRICH_DATE"]
