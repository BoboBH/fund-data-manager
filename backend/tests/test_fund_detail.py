"""fund_detail 详情页补齐采集测试: fake client 注入, 无 HTTP, 走 dev 库。

覆盖:
- parse_fund_detail 字段抽取(全称/成立日/托管人/管理人/经理/类型/双费率)与
  INFO_STATUS 判定(全称或成立日任一命中 → FULL)。
- fund_info_backlog 全链路: SKELETON 扫描 → 详情页抓取 → RawStore 落盘
  → catalog 登记 → eid_fund_info 补齐置 FULL → registry DETAIL_LAST_FETCH 推进
  → 批次 DONE。
- 非 200/行内异常: 跳过不推进(INFO_STATUS 保持 SKELETON, 不登记不落盘),
  台账入批次 ERROR_MSG("skipped rows: fid:..."), 批次仍 DONE(毒行隔离不头阻塞)。
- 真实 fixture(157KB fund_detail.html)锚定: 真页标签系(基金名称/基金类别/
  基金合同生效日期)经别名链并入解析器 — 断言按实测抽取值钉死(词表回归哨兵)。
  该页 基金合同生效日期 值为空、无经理/费率栏 → 此三字段留 None 属预期。

目标基金用 ZZ 哨兵键 EID_FUND_ID='ZZF88'(ZZ0004; synthetic HTML 按该键编写,
测试自种 SKELETON 行)。历史 bug(2026-12-20 修复): 原用真实基金 88/050004,
每跑一次 pytest 即把真实行重置 SKELETON+全字段 NULL、真实 registry 推进位清零。
其他 SKELETON 行在测试期间临时置 'HOLD'(结束按原值还原), 保证 ORDER BY ID
扫描只含目标行 — 扫描是全表性质的, 不持有会撞上 dev 库其他骨架行。
清理纪律: 行只按哨兵键条件删除/重置; fund_detail 域簿记按 TIME_ADD >= _T0
只动本进程新建行(真实补齐链的历史簿记不动)。
"""
import sqlalchemy as sa
from datetime import datetime, timedelta
import pytest

from funddm.eid.fund_detail_parser import parse_fund_detail
from funddm.collectors.fund_info import fund_info_backlog
from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import t_fund_info, t_fund_registry, t_raw_fetch, t_crawl_batch

BASE = "https://eid.csrc.gov.cn"

HTML = """
<table><tr><td>基金全称</td><td>博时精选混合型证券投资基金</td></tr>
<tr><td>基金成立日期</td><td>2004-06-22</td></tr>
<tr><td>基金管理人</td><td>博时基金管理有限公司</td></tr>
<tr><td>基金托管人</td><td>中国工商银行股份有限公司</td></tr>
<tr><td>基金类型</td><td>混合型</td></tr>
<tr><td>现任基金经理</td><td>张三,李四</td></tr>
<tr><td>管理费率</td><td>1.50%（每年）</td></tr>
<tr><td>托管费率</td><td>0.25%（每年）</td></tr></table>"""

FID, CODE = "ZZF88", "ZZ0004"  # ZZ 哨兵键(2026-12-20 事故修复: 原用真实基金
                               # 88/050004, 每跑一次 pytest 将真实行重置 SKELETON+全 NULL)
RESET_COLS = ["FULL_NAME", "FOUND_DATE", "CUSTODIAN_NAME", "MANAGER_NAME",
              "FUND_TYPE_NAME", "ORGAN_NAME", "MGMT_FEE_RATE", "CUSTODY_FEE_RATE",
              "INFO_STATUS"]
_T0 = datetime.now().replace(microsecond=0) - timedelta(seconds=1)  # fund_detail 域是真实补齐链也在用的域(秒级地板),
                                             # 清理/断言只看本进程新建簿记, 真实历史不动


def test_parse_fields():
    f = parse_fund_detail(HTML)
    assert f["FULL_NAME"] == "博时精选混合型证券投资基金"
    assert f["FOUND_DATE"] == "2004-06-22"
    assert f["CUSTODIAN_NAME"] == "中国工商银行股份有限公司"
    assert f["ORGAN_NAME"] == "博时基金管理有限公司"
    assert f["MGMT_FEE_RATE"] == 1.5 and f["CUSTODY_FEE_RATE"] == 0.25
    assert f["MANAGER_NAME"] == "张三,李四"
    assert f["FUND_TYPE_NAME"] == "混合型"


def test_status_decision():
    assert parse_fund_detail("<html>没有字段</html>")["INFO_STATUS"] == "SKELETON"
    assert parse_fund_detail(HTML)["INFO_STATUS"] == "FULL"


def test_real_fixture_extraction():
    """真页(157KB fixture)锚定 — 词表回归哨兵: 标签词表若再漂移, 此处先红。
    断言值为 2026-12-17 实抓页实测抽取(非杜撰); 基金合同生效日期 该页为空值、
    经理/费率栏缺失 → 三字段 None 属预期, 不影响 FULL 判定(全称命中)。"""
    import pathlib
    html = pathlib.Path(__file__).parent.joinpath("fixtures/fund_detail.html").read_text(
        encoding="utf-8", errors="replace")
    f = parse_fund_detail(html)
    assert f["INFO_STATUS"] == "FULL"
    assert f["FULL_NAME"] == "光大阳光现金宝货币型集合资产管理计划"
    assert f["ORGAN_NAME"] == "光大保德信基金管理有限公司"
    assert f["CUSTODIAN_NAME"] == "中国证券登记结算有限责任公司"
    assert f["FUND_TYPE_NAME"] == "货币型"
    assert f["FOUND_DATE"] is None
    assert f["MANAGER_NAME"] is None
    assert f["MGMT_FEE_RATE"] is None and f["CUSTODY_FEE_RATE"] is None


def test_poison_cells_safe():
    """毒值单元格硬化: 中文日期('2004年06月22日'[:10] 是坏 DATE, 会炸 MySQL)
    与多小数点费率('1.2.3' 炸 float)均归 None 而非异常; 混合串中的 ISO 日期仍可抽。"""
    f = parse_fund_detail("<table><tr><td>基金成立日期</td><td>2004年06月22日</td></tr></table>")
    assert f["FOUND_DATE"] is None
    g = parse_fund_detail("<table><tr><td>管理费率</td><td>1.2.3%（每年）</td></tr></table>")
    assert g["MGMT_FEE_RATE"] is None
    h = parse_fund_detail("<table><tr><td>成立日期</td><td>成立于 2004-06-22（北京）</td></tr>"
                          "<tr><td>托管费率</td><td>0.25%（每年）</td></tr></table>")
    assert h["FOUND_DATE"] == "2004-06-22" and h["CUSTODY_FEE_RATE"] == 0.25


class R:
    def __init__(self, content, status=200):
        self.content = content
        self.status_code = status
        self.content_type = "text/html"
        self.url = "x"


class FakeClient:
    """模拟 EidClient.get 契约(任意状态码原样返回, 调用方校验)。calls 记 (path, params)。"""

    def __init__(self, by_fid):
        self.by_fid = by_fid
        self.calls = []

    def get(self, path, params=None):
        self.calls.append((path, dict(params)))
        return self.by_fid[params["fundId"]]


class BoomClient(FakeClient):
    """对指定 fundId 抛异常, 模拟行级毒行(网络层已重试过的硬失败)。"""

    def __init__(self, by_fid, boom_fid):
        super().__init__(by_fid)
        self.boom_fid = boom_fid

    def get(self, path, params=None):
        if params["fundId"] == self.boom_fid:
            raise RuntimeError("boom: simulated row failure")
        return super().get(path, params)


@pytest.fixture
def solo_skeleton():
    """测试期间把目标基金外的其他 SKELETON 行临时置 'HOLD'(teardown 按原值还原),
    使 backlog 的全表 SKELETON 扫描确定性只含目标行。"""
    engine = get_engine()
    held = []
    with engine.begin() as c:
        rows = c.execute(sa.text("SELECT ID, INFO_STATUS FROM eid_fund_info "
                                 "WHERE INFO_STATUS='SKELETON' AND EID_FUND_ID<>:f"),
                         {"f": FID}).all()
        held = [(r[0], r[1]) for r in rows]
        for rid, _ in held:
            c.execute(sa.text("UPDATE eid_fund_info SET INFO_STATUS='HOLD' WHERE ID=:i"),
                      {"i": rid})
    yield
    with engine.begin() as c:
        for rid, st in held:
            c.execute(sa.text("UPDATE eid_fund_info SET INFO_STATUS=:s WHERE ID=:i"),
                      {"s": st, "i": rid})


def _clean(engine):
    with engine.begin() as c:
        c.execute(t_raw_fetch.delete().where(t_raw_fetch.c.DOMAIN == "fund_detail",
                                             t_raw_fetch.c.TIME_ADD >= _T0))
        # 哨兵路径的 catalog 行: t_raw_fetch 即 eid_raw_fetch_catalog 表 — UK(RAW_PATH)
        # 幂等复用使 TIME_ADD 钉在首次创建, 时间护栏对其无效; 只按哨兵 RAW_PATH 删,
        # 真实路径行不动。
        c.execute(t_raw_fetch.delete().where(
            t_raw_fetch.c.DOMAIN == "fund_detail",
            t_raw_fetch.c.RAW_PATH.like("%/ZZF88.html")))
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "fund_detail",
                                               t_crawl_batch.c.TIME_ADD >= _T0))
        # get_or_create_batch 按 SCOPE 复用批次 — 本测试的 scope n=1/n=2 与真实
        # 补齐链(n>=200)永不重合; 历史 n=2 批次(此前测试运行遗留)按精确 scope 清除,
        # 否则会被复用改写(TIME_ADD 时间护栏对其失效)。
        c.execute(t_crawl_batch.delete().where(
            t_crawl_batch.c.DOMAIN == "fund_detail",
            t_crawl_batch.c.SCOPE_JSON.in_(['{"mode": "skeleton", "n": 1}',
                                            '{"mode": "skeleton", "n": 2}'])))
        # 目标行重置为 SKELETON + 全字段 NULL(ODKU 幂等, 无则新建)
        insert_rows(c, t_fund_info, [{"EID_FUND_ID": FID, "FUND_CODE": CODE,
                                      "SHORT_NAME": "博时精选混合", "INFO_STATUS": "SKELETON",
                                      "FULL_NAME": None, "FOUND_DATE": None,
                                      "CUSTODIAN_NAME": None, "MANAGER_NAME": None,
                                      "FUND_TYPE_NAME": None, "ORGAN_NAME": None,
                                      "MGMT_FEE_RATE": None, "CUSTODY_FEE_RATE": None}],
                    RESET_COLS)
        # registry 行保障(dev 库已有, 幂等); DETAIL_LAST_FETCH 归零以验证采集推进
        insert_rows(c, t_fund_registry, [{"EID_FUND_ID": FID, "FUND_CODE": CODE,
                                          "FUND_NAME": "博时精选混合",
                                          "SOURCE_DOMAIN": "nav_snapshot",
                                          "SOURCE_BATCH_ID": "test_seed_fund_detail",
                                          "TRACK_FLAG": 1, "DETAIL_LAST_FETCH": None}],
                    ["DETAIL_LAST_FETCH"])


def test_backlog_updates(tmp_path, solo_skeleton):
    engine = get_engine()
    _clean(engine)
    fc = FakeClient({FID: R(HTML.encode("utf-8"))})
    r = fund_info_backlog(engine, fc, str(tmp_path),
                          type("S", (), {"base_url": BASE})(), limit=10)
    assert r["done"] == 1 and r["status"] == "DONE"
    assert fc.calls == [("/fund/disclose/fund_detail.do",
                         {"fundId": FID, "rnd": "0.1"})]
    assert (tmp_path / "fund_detail" / f"{FID}.html").exists()  # 原始 HTML 落盘
    with engine.begin() as c:
        st = c.execute(sa.text("SELECT INFO_STATUS, FOUND_DATE, FULL_NAME, MGMT_FEE_RATE, "
                               "CUSTODY_FEE_RATE, CUSTODIAN_NAME, ORGAN_NAME FROM eid_fund_info "
                               "WHERE EID_FUND_ID=:f"), {"f": FID}).mappings().one()
        reg = c.execute(sa.text("SELECT DETAIL_LAST_FETCH FROM eid_fund_registry "
                                "WHERE EID_FUND_ID=:f"), {"f": FID}).scalar()
        cat = c.execute(sa.text("SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                                "WHERE DOMAIN='fund_detail' AND RAW_PATH LIKE '%/ZZF88.html'")).scalar()
        b = c.execute(sa.text("SELECT STATUS, ERROR_MSG FROM eid_crawl_batch "
                              "WHERE DOMAIN='fund_detail' AND SCOPE_JSON=:s"),
                      {"s": '{"mode": "skeleton", "n": 1}'}).mappings().one()
    assert st["INFO_STATUS"] == "FULL"
    assert st["FOUND_DATE"].isoformat() == "2004-06-22"
    assert st["FULL_NAME"] == "博时精选混合型证券投资基金"
    assert st["CUSTODIAN_NAME"] == "中国工商银行股份有限公司"
    assert st["ORGAN_NAME"] == "博时基金管理有限公司"
    assert float(st["MGMT_FEE_RATE"]) == 1.5 and float(st["CUSTODY_FEE_RATE"]) == 0.25
    assert reg is not None  # DETAIL_LAST_FETCH 已推进
    assert cat == 1
    assert b["STATUS"] == "DONE" and b["ERROR_MSG"] is None


def test_non200_skips_and_reports(tmp_path, solo_skeleton):
    engine = get_engine()
    _clean(engine)
    fc = FakeClient({FID: R(b"<html>404</html>", status=404)})
    r = fund_info_backlog(engine, fc, str(tmp_path),
                          type("S", (), {"base_url": BASE})(), limit=10)
    assert r["done"] == 0 and r["status"] == "DONE"
    assert r["error"] and "404" in r["error"]  # 台账随 stats 穿透
    with engine.begin() as c:
        st = c.execute(sa.text("SELECT INFO_STATUS FROM eid_fund_info "
                               "WHERE EID_FUND_ID=:f"), {"f": FID}).scalar()
        reg = c.execute(sa.text("SELECT DETAIL_LAST_FETCH FROM eid_fund_registry "
                                "WHERE EID_FUND_ID=:f"), {"f": FID}).scalar()
        ncat = c.execute(sa.text("SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                                 "WHERE DOMAIN='fund_detail' AND RAW_PATH LIKE '%/ZZF88.html'")).scalar()
        b = c.execute(sa.text("SELECT STATUS, ERROR_MSG, ROWS_DONE, REQUESTS_DONE "
                              "FROM eid_crawl_batch WHERE DOMAIN='fund_detail' "
                              "AND SCOPE_JSON=:s"), {"s": '{"mode": "skeleton", "n": 1}'}).mappings().one()
    assert st == "SKELETON"  # 不推进, 下轮重试
    assert reg is None and ncat == 0  # 不登记不推进
    assert b["STATUS"] == "DONE" and b["ERROR_MSG"] and "404" in b["ERROR_MSG"]
    assert b["ROWS_DONE"] == 0 and b["REQUESTS_DONE"] == 1


def test_row_error_isolated(tmp_path, solo_skeleton):
    """行级毒行隔离: 单行抛异常只进台账('skipped rows: fid:error: ...'), 好行照常
    补齐, 批次仍 DONE — 毒行不得头阻塞 ORDER BY ID 整队。"""
    engine = get_engine()
    _clean(engine)
    POISON = "99999999"  # 专用毒行 id, 终finally按条件删除(清理纪律)
    try:
        with engine.begin() as c:
            insert_rows(c, t_fund_info, [{"EID_FUND_ID": POISON, "FUND_CODE": "999999",
                                          "SHORT_NAME": "poison", "INFO_STATUS": "SKELETON"}],
                        ["SHORT_NAME"])  # 空 update_cols 会被 SQLAlchemy 拒绝
        fc = BoomClient({FID: R(HTML.encode("utf-8"))}, boom_fid=POISON)
        r = fund_info_backlog(engine, fc, str(tmp_path),
                              type("S", (), {"base_url": BASE})(), limit=10)
        assert r["done"] == 1 and r["status"] == "DONE"  # 好行不受毒行牵连
        with engine.begin() as c:
            st = c.execute(sa.text("SELECT INFO_STATUS FROM eid_fund_info "
                                   "WHERE EID_FUND_ID=:f"), {"f": FID}).scalar()
            poison_st = c.execute(sa.text("SELECT INFO_STATUS FROM eid_fund_info "
                                          "WHERE EID_FUND_ID=:f"), {"f": POISON}).scalar()
            ncat = c.execute(sa.text("SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                                     "WHERE DOMAIN='fund_detail' AND RAW_PATH LIKE '%/ZZF88.html'")).scalar()
            b = c.execute(sa.text("SELECT STATUS, ERROR_MSG, ROWS_DONE, REQUESTS_DONE "
                                  "FROM eid_crawl_batch WHERE DOMAIN='fund_detail' "
                                  "AND SCOPE_JSON=:s"), {"s": '{"mode": "skeleton", "n": 2}'}).mappings().one()
        assert st == "FULL"
        assert poison_st == "SKELETON"  # 毒行不推进, 下轮重试
        assert ncat == 1  # 只登记好行
        assert b["STATUS"] == "DONE"
        assert b["ERROR_MSG"] and "error:" in b["ERROR_MSG"] and POISON in b["ERROR_MSG"]
        assert b["ROWS_DONE"] == 1 and b["REQUESTS_DONE"] == 2
    finally:
        with engine.begin() as c:
            c.execute(t_fund_info.delete().where(t_fund_info.c.EID_FUND_ID == POISON))
