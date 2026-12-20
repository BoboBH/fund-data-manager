"""manager_change pipeline + FC100050 解析测试: fake client 全链路, dev MySQL, 无 HTTP。

链路: 扫描 eid_bulletin 近 N 天(或显式 start_date)FC100050 经理变更公告
(eid_process_log LEFT JOIN 只排除 DONE 台账, FAILED 下轮重试) → PDF 确保已下载
(PDF_PATH 在盘直接复用零下载 / 缺失则下载归档回填) → parse_manager_change
(表格 新任/离任基金经理姓名 标签 + 散文 聘任/解聘/不再担任 双路, 多经理顿号
分隔) → 按 UK(ANNOUNCE_DETAIL_ID, FUND_CODE) 先删后插 eid_fund_manager_change_ann
→ HIGH 新任行派生 eid_fund_info.MANAGER_NAME 现任经理快照(留任共同经理+新任;
无共同管理证据时与既有快照并集; 窗口内存在更新 HIGH IN 行则不覆盖) → 台账 DONE
(DETAIL=置信度/姓名/pdf有无)。批次域 'manager_change'(BATCH_ID 32 字符限长)。

真实语料哨兵(归档实测): tests/fixtures/manager_change_real_1.pdf = 中欧远见增聘
(UDID 1434943, 表格版式, IN=柳世庆/共同管理=成雨轩/任职日期 2026-02-10);
real_2.pdf = 南方创业板ETF联接增聘(UDID 1616049, 2页, IN=仇泽民/共同管理=孙伟/
任职日期 2026-10-30)。解析输出按归档件原文 pin 死。

语料置信度分布(调优前后): 调优前 extract_events 旧散文惰性模式在表格版式上全漏
—— eid_event_manager 历史实况 FC100050 87 事件中 85 LOW 待人工确认 + 2 MEDIUM;
调优后(表格标签路)真实归档 FC100050 帕本 2/2 HIGH(test_corpus_sweep 锁定)。

隔离纪律: 哨兵公告 UPLOAD_DATE 一律置未来(今日+365d), pipeline 调用一律用显式
窗口 SD_WIN~ED_WIN(today+364~+370)只覆盖哨兵邻域 —— 真站 FC100050 行(7 天
窗口内有真行, 实测 56 行)不进任何测试结果集, 不依赖 limit 截断的排序巧合;
窗口内真站行数不受控, announcements 断言用 >=, 哨兵落点逐项精确断言。哨兵与
清理纪律: FUND_CODE='ZZMC01'(FUND_ID='ZZFIDMC'), UPLOAD_INFO_DETAIL_ID
999601~999604 / UPLOAD_INFO_ID 999701~999704, 前后条件 DELETE + 收尾 0 残留
断言; RAW 落盘 tmp_path, FakeClient 不发真站请求。
"""
import datetime as dt
import pathlib

import fitz
import pytest
import sqlalchemy as sa

from funddm.collectors import document_pdf as dpdf
from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import (t_bulletin, t_crawl_batch, t_fund_info,
                              t_manager_change, t_process_log, t_raw_fetch)
from funddm.eid.client import FetchResult
from funddm.eid.manager_change_parser import manager_rows, parse_manager_change
from funddm.pipelines.manager_change import manager_change_pipeline
from funddm.raw_store import RawStore

FIX = pathlib.Path(__file__).parent / "fixtures"
FC, FID = "ZZMC01", "ZZFIDMC"
RCODE = "FC100050"
UDIDS = [999601, 999602, 999603, 999604]
UIDS = [999701, 999702, 999703, 999704]
TARGETS = [str(u) for u in UDIDS]
PTYPE = "manager_change_parse"
BATCH_DOM = "manager_change"
BASE = "https://eid.csrc.gov.cn"
UDATE = dt.date.today() + dt.timedelta(days=365)  # 未来日期: 哨兵恒排扫描最前
# 哨兵专用窗口(与 UDATE 同一 import 时刻, 无跨午夜漂移): 只覆盖哨兵邻域,
# 真站台账外的 FC100050 真实行(7 天窗口实测 56 行)不进任何测试结果集
SD_WIN = (dt.date.today() + dt.timedelta(days=364)).isoformat()
ED_WIN = (dt.date.today() + dt.timedelta(days=370)).isoformat()
START = "2000-01-01"

TITLE1 = "中欧远见两年定期开放混合型证券投资基金基金经理变更公告"
TITLE2 = "关于南方创业板交易型开放式指数证券投资基金联接基金变更基金经理的公告"


class S:
    base_url = BASE


def _make_pdf(text: str) -> bytes:
    """fitz 现制 PDF(逐行插入, china-s 中文字体)。"""
    doc = fitz.open()
    page = doc.new_page()
    for i, line in enumerate(text.splitlines()):
        page.insert_text((40, 72 + 14 * i), line, fontname="china-s", fontsize=10)
    data = doc.tobytes()
    doc.close()
    return data


def _fixture_text(name: str) -> str:
    with fitz.open(str(FIX / name)) as doc:
        return "\n".join(pg.get_text() for pg in doc)


class FakeClient:
    """EidClient.get 契约模拟(instance_show_pdf_id 单参数下载 +
    instance_html_view XBRL 视图, 按 path 分流)。"""

    def __init__(self, payloads=None, raise_uids=(), xbrl_payloads=None,
                 raise_xbrl=()):
        self.payloads = payloads or {}
        self.raise_uids = set(raise_uids)
        self.xbrl_payloads = xbrl_payloads or {}     # XBRL 实例 HTML, 按 iid 取
        self.raise_xbrl = set(raise_xbrl)
        self.pdf_calls: list[int] = []
        self.xbrl_calls: list[int] = []

    def get(self, path, params=None):
        uid = int(params["instanceid"])
        if "instance_html_view" in path:             # XBRL 实例视图路由
            self.xbrl_calls.append(uid)
            if uid in self.raise_xbrl:
                raise RuntimeError(f"boom xbrl {uid}")
            return FetchResult(self.xbrl_payloads[uid], 200,
                               "text/html; charset=utf-8", BASE + path)
        self.pdf_calls.append(uid)
        if uid in self.raise_uids:
            raise RuntimeError(f"boom download {uid}")
        return FetchResult(self.payloads[uid], 200, "application/pdf", BASE + path)


def _brow(udid, uid, rname, udate=UDATE, pdf_path=None, iid=None,
          xbrl_path=None):
    return {"UPLOAD_INFO_DETAIL_ID": udid, "UPLOAD_INFO_ID": uid,
            "XBRL_INSTANCE_ID": iid, "FUND_ID": FID, "FUND_CODE": FC,
            "FUND_SHORT_NAME": "ZZMC测试基金", "ORGAN_NAME": "ZZMC测试机构",
            "REPORT_CODE": RCODE, "REPORT_NAME": rname,
            "REPORT_DESC": None, "REPORT_YEAR": None, "UPLOAD_DATE": udate,
            "REPORT_SEND_DATE": udate, "TABLE_NAME": "PDF",
            "CORRECTIONS_NUM": 0, "PDF_PATH": pdf_path, "XBRL_PATH": xbrl_path,
            "FETCH_ID": 1}


def _wipe(engine):
    """哨兵条件清理(前后各一次); 目录按 RAW_PATH 哨兵前缀, 批次按专域。"""
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(sa.or_(
            t_bulletin.c.FUND_CODE == FC,
            t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_(UDIDS))))
        c.execute(t_manager_change.delete().where(
            t_manager_change.c.ANNOUNCE_DETAIL_ID.in_(UDIDS)))
        c.execute(t_fund_info.delete().where(t_fund_info.c.FUND_CODE == FC))
        c.execute(t_process_log.delete().where(
            t_process_log.c.PROCESS_TYPE == PTYPE,
            t_process_log.c.TARGET_ID.in_(TARGETS)))
        c.execute(t_raw_fetch.delete().where(sa.or_(
            t_raw_fetch.c.RAW_PATH.like("document_pdf/9996%"),
            t_raw_fetch.c.RAW_PATH.like("xbrl_instance/9999%"))))
        c.execute(t_crawl_batch.delete().where(
            t_crawl_batch.c.DOMAIN == BATCH_DOM))


def _residual(engine) -> int:
    """残留哨兵行数(公告/解析表/快照/台账/目录/批次六个落点全查)。"""
    with engine.begin() as c:
        return sum(
            c.execute(sa.text(q)).scalar() for q in (
                f"SELECT COUNT(*) FROM eid_bulletin WHERE FUND_CODE='{FC}'",
                "SELECT COUNT(*) FROM eid_fund_manager_change_ann "
                "WHERE ANNOUNCE_DETAIL_ID IN (999601,999602,999603,999604)",
                f"SELECT COUNT(*) FROM eid_fund_info WHERE FUND_CODE='{FC}'",
                f"SELECT COUNT(*) FROM eid_process_log WHERE PROCESS_TYPE='{PTYPE}' "
                "AND TARGET_ID IN ('999601','999602','999603','999604')",
                "SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                "WHERE RAW_PATH LIKE 'document_pdf/9996%'",
                "SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                "WHERE RAW_PATH LIKE 'xbrl_instance/9999%'",
                f"SELECT COUNT(*) FROM eid_crawl_batch WHERE DOMAIN='{BATCH_DOM}'",
            ))


@pytest.fixture
def clean_db():
    engine = get_engine()
    _wipe(engine)
    yield engine
    _wipe(engine)
    assert _residual(engine) == 0  # 0 残留断言


def _seed(engine, rows):
    with engine.begin() as c:
        insert_rows(c, t_bulletin, rows, ["PDF_PATH", "XBRL_PATH"])


def _seed_fund_info(engine, manager_name=None):
    with engine.begin() as c:
        insert_rows(c, t_fund_info,
                    [{"EID_FUND_ID": FID, "FUND_CODE": FC, "SHORT_NAME": "ZZMC测试基金",
                      "MANAGER_NAME": manager_name, "INFO_STATUS": "ACTIVE"}],
                    ["MANAGER_NAME"])


# ============================ 解析器: 真实语料哨兵 ============================

def test_real_pdf_sentinel_1_zhengwen():
    """真实归档件 1434943(中欧远见增聘): 表格版式 → HIGH/IN=柳世庆/留任共同经理
    成雨轩不入 IN/任职日期=变更生效日。"""
    r = parse_manager_change(_fixture_text("manager_change_real_1.pdf"), TITLE1)
    assert r["IN_MANAGERS"] == "柳世庆"
    assert r["OUT_MANAGERS"] is None
    assert r["CO_MANAGERS"] == "成雨轩"          # 留任共同经理, 不是新任
    assert r["CHANGE_DATE"] == "2026-02-10"
    assert r["CONFIDENCE"] == "HIGH"
    assert "in=表式新任姓名" in r["PARSE_NOTE"]
    assert "type=增聘" in r["PARSE_NOTE"]
    assert "共同管理=成雨轩" in r["PARSE_NOTE"]


def test_real_pdf_sentinel_2_nanfang():
    """真实归档件 1616049(南方创业板ETF联接增聘, 2页): 标题"变更基金经理"
    (变更词在基金经理前)也过标题门禁。"""
    r = parse_manager_change(_fixture_text("manager_change_real_2.pdf"), TITLE2)
    assert r["IN_MANAGERS"] == "仇泽民"
    assert r["CO_MANAGERS"] == "孙伟"
    assert r["CHANGE_DATE"] == "2026-10-30"
    assert r["CONFIDENCE"] == "HIGH"
    assert r["OUT_MANAGERS"] is None


def test_corpus_sweep_after_tuning():
    """语料扫盘(调优后): 本地归档全部 FC100050 实件(2 份)解析 → 2 HIGH 0 LOW。
    调优前(旧散文惰性模式)同语料全漏 → eid_event_manager 历史实况 85 LOW + 2
    MEDIUM; 本测试锁定调优后分布。"""
    confs = [parse_manager_change(_fixture_text(f), t)["CONFIDENCE"]
             for f, t in (("manager_change_real_1.pdf", TITLE1),
                          ("manager_change_real_2.pdf", TITLE2))]
    assert confs == ["HIGH", "HIGH"]


# ============================ 解析器: 合成变体 ============================

def test_prose_dual_order_layouts():
    """散文双序版式: 聘任在前/解聘在前都解析; 自X日起与生效日期两种生效日。"""
    a = parse_manager_change("经公司研究决定，聘任王五担任本基金基金经理；解聘赵六本基金基金经理职务。"
                             "自2026年12月20日起，上述事项生效。", TITLE1)
    assert (a["IN_MANAGERS"], a["OUT_MANAGERS"]) == ("王五", "赵六")
    assert (a["CHANGE_DATE"], a["CONFIDENCE"]) == ("2026-12-20", "HIGH")
    b = parse_manager_change("解聘赵六本基金基金经理职务，聘任王五担任本基金基金经理，"
                             "生效日期：2026-12-20。", TITLE1)
    assert (b["IN_MANAGERS"], b["OUT_MANAGERS"], b["CHANGE_DATE"]) == ("王五", "赵六", "2026-12-20")


def test_multi_manager_and_honorifics():
    """多经理顿号/和 分隔 + 敬称剥离(先生/女士), 表格与散文两版式。"""
    r = parse_manager_change("聘任张三先生、李四女士和欧阳明日担任本基金基金经理。", TITLE1)
    assert r["IN_MANAGERS"] == "张三、李四、欧阳明日"
    r2 = parse_manager_change("新任基金经理姓名\n张三、李四\n任职日期\n2026-03-01\n证券从业年限", TITLE1)
    assert (r2["IN_MANAGERS"], r2["CHANGE_DATE"]) == ("张三、李四", "2026-03-01")


def test_purity_roleword_blocklist():
    """纯度黑名单: 捕获含 基金经理/日期/委员会 等角色词的 token 拒收, 不产出
    假姓名; 假触发(经聘任委员会决定)不吞并后面的真触发。"""
    r = parse_manager_change("新任基金经理姓名\n基金经理\n证券从业年限\n10年", TITLE1)
    assert r["IN_MANAGERS"] is None
    r2 = parse_manager_change("经聘任委员会决定，聘任王五担任本基金基金经理。", TITLE1)
    assert r2["IN_MANAGERS"] == "王五"
    r3 = parse_manager_change("本基金聘任日期事项公告，未涉及人员变动。", TITLE1)
    assert r3["IN_MANAGERS"] is None and r3["CONFIDENCE"] == "MEDIUM"  # 事件词无姓名


def test_negation_and_out_layouts():
    """否定/离任版式: X不再担任/X因Y离任 → OUT; 表格离任姓名+离任日期 → 生效日。"""
    r = parse_manager_change("赵六不再担任本基金基金经理职务。", TITLE1)
    assert (r["OUT_MANAGERS"], r["IN_MANAGERS"], r["CONFIDENCE"]) == ("赵六", None, "HIGH")
    r2 = parse_manager_change("基金经理变更类型\n解聘基金经理\n离任基金经理姓名\n赵六\n"
                              "离任日期\n2026-03-01\n证券从业年限", TITLE1)
    assert (r2["OUT_MANAGERS"], r2["CHANGE_DATE"]) == ("赵六", "2026-03-01")
    assert r2["PARSE_NOTE"].startswith("out=表式离任姓名")


def test_title_only_low_placeholder():
    """仅标题兜底: 无正文(扫描件/无PDF)→ LOW 占位行, 姓名 NULL 不静默丢失;
    标题无变更词(如分红公告)且正文无信号 → 不产经理信号。"""
    r = parse_manager_change(None, TITLE1)
    assert (r["CONFIDENCE"], r["IN_MANAGERS"], r["OUT_MANAGERS"]) == ("LOW", None, None)
    r2 = parse_manager_change("", "ZZMC01基金分红公告")
    assert r2["CONFIDENCE"] == "LOW"  # FC100050 门禁内恒产占位行(调用方保证)


def test_manager_rows_event_split():
    """extract_events 复用口径: 逐姓名行(新任/离任)+公告级 CONFIDENCE/日期;
    无姓名时回退待人工确认占位; 非经理公告且无信号 → 空列表。"""
    rows = manager_rows("聘任王五担任本基金基金经理；解聘赵六本基金基金经理职务。", TITLE1)
    assert {(r["MANAGER_NAME"], r["CHANGE_TYPE"], r["CONFIDENCE"]) for r in rows} == {
        ("王五", "新任", "HIGH"), ("赵六", "离任", "HIGH")}
    med = manager_rows("本基金经理事项说明。", TITLE1)  # 事件词缺? 说明非事件词 → LOW
    assert med[0]["CONFIDENCE"] == "LOW" and med[0]["MANAGER_NAME"] == "待人工确认"
    med2 = manager_rows("本基金发生离任事项。", TITLE1)  # 事件词无姓名 → MEDIUM
    assert med2[0]["CONFIDENCE"] == "MEDIUM"
    assert manager_rows("与经理无关。", "日常公告") == []


# ============================ pipeline(dev MySQL) ============================

def test_flow_ledger_rerun_and_snapshot(clean_db, tmp_path):
    """全链路: 在盘真实归档件(零下载)HIGH 行 + 无PDF标题 LOW 行; 快照派生
    (留任+新任); 台账 DONE(置信度/姓名/pdf有无); 重跑 skipped_done 防重复。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    stored = store.save("document_pdf", "999601.pdf",
                        (FIX / "manager_change_real_1.pdf").read_bytes(),
                        meta={"src": "test-real-corpus"})
    _seed(engine, [_brow(999601, 999701, TITLE1, pdf_path=stored.rel_path),
                   _brow(999602, None, "ZZMC测试基金基金经理变更公告")])  # 无 UID 无 PDF → 标题 LOW
    _seed_fund_info(engine)                         # 快照 UPDATE 的目标行(快照派生要求存在)
    fc = FakeClient()

    stats = manager_change_pipeline(engine, fc, store, S,
                                    start_date=SD_WIN, end_date=ED_WIN, limit=2)

    assert stats["status"] == "DONE" and stats["failed"] == []
    assert stats["announcements"] >= 2              # 哨兵 + 可能的真站行(不受控)
    assert stats["processed"] == 2 and stats["skipped_done"] == 0
    assert stats["rows"] == 2 and stats["high"] == 1 and stats["low"] == 1
    assert stats["snapshot"] == 1                   # 仅 HIGH 新任行派生快照
    assert fc.pdf_calls == []                       # 在盘真实件复用, 零下载

    with engine.begin() as c:
        ann = {r["ANNOUNCE_DETAIL_ID"]: r for r in c.execute(
            t_manager_change.select().where(
                t_manager_change.c.ANNOUNCE_DETAIL_ID.in_(UDIDS[:2]))).mappings().all()}
        snap = c.execute(sa.text("SELECT MANAGER_NAME FROM eid_fund_info "
                                 "WHERE FUND_CODE=:f"), {"f": FC}).scalar()
        led = {r["TARGET_ID"]: r for r in c.execute(t_process_log.select().where(
            t_process_log.c.PROCESS_TYPE == PTYPE,
            t_process_log.c.TARGET_ID.in_(TARGETS[:2]))).mappings().all()}
    a, b = ann[999601], ann[999602]
    assert (a["IN_MANAGERS"], a["OUT_MANAGERS"]) == ("柳世庆", None)
    assert a["CHANGE_DATE"] == dt.date(2026, 2, 10)
    assert a["CONFIDENCE"] == "HIGH" and a["ANNOUNCE_DETAIL_ID"] == 999601
    assert a["FUND_CODE"] == FC and "共同管理=成雨轩" in a["PARSE_NOTE"]
    assert (b["CONFIDENCE"], b["IN_MANAGERS"], b["CHANGE_DATE"]) == ("LOW", None, None)
    assert snap == "成雨轩、柳世庆"                 # 留任共同经理+新任(权威名单)
    assert led["999601"]["DETAIL"].startswith("high in=柳世庆")
    assert "pdf:有" in led["999601"]["DETAIL"] and "pdf:无" in led["999602"]["DETAIL"]

    # 重跑: 台账防重复, 全 skipped, 解析行数不翻倍(先删后插幂等)
    stats2 = manager_change_pipeline(engine, FakeClient(), store, S,
                                     start_date=SD_WIN, end_date=ED_WIN, limit=2)
    assert stats2["announcements"] >= 2 and stats2["skipped_done"] == 2
    assert stats2["processed"] == 0 and stats2["rows"] == 0 and stats2["failed"] == []


def test_snapshot_union_without_co_evidence(clean_db, tmp_path):
    """无共同管理证据的 HIGH 新任: 快照=既有在任(保序)+新任并集, 不丢已知经理;
    LOW 行不触发快照。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    stored = store.save("document_pdf", "999603.pdf",
                        _make_pdf("ZZMC01基金公告\n经公司研究决定，聘任钱七担任本基金基金经理，"
                                  "自2026年6月1日起。"), meta={"src": "t"})
    _seed(engine, [_brow(999603, 999703, TITLE1, pdf_path=stored.rel_path)])
    _seed_fund_info(engine, manager_name="赵六")

    stats = manager_change_pipeline(engine, FakeClient(), store, S,
                                    start_date=SD_WIN, end_date=ED_WIN, limit=1)

    assert stats["status"] == "DONE" and stats["snapshot"] == 1
    with engine.begin() as c:
        snap = c.execute(sa.text("SELECT MANAGER_NAME FROM eid_fund_info "
                                 "WHERE FUND_CODE=:f"), {"f": FC}).scalar()
    assert snap == "赵六、钱七"                     # 既有在前保序 + 新任追加


def test_newer_high_in_suppresses_older_snapshot(clean_db, tmp_path):
    """同基金两条 HIGH 新任公告: 窗口内存在更新 HIGH IN 行时旧行不覆盖快照
    (处理序无关 —— 最新权威)。order_desc=True 新先处理, 旧后处理被守卫拦截。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    d_old, d_new = UDATE, UDATE + dt.timedelta(days=1)
    t_old = store.save("document_pdf", "999601.pdf",
                       _make_pdf("公告\n聘任孙八担任本基金基金经理，自2026年2月10日起。"),
                       meta={"src": "t"}).rel_path
    t_new = store.save("document_pdf", "999602.pdf",
                       _make_pdf("公告\n聘任钱七担任本基金基金经理，自2026年6月1日起。"),
                       meta={"src": "t"}).rel_path
    _seed(engine, [_brow(999601, 999701, TITLE1, udate=d_old, pdf_path=t_old),
                   _brow(999602, 999702, TITLE1, udate=d_new, pdf_path=t_new)])
    _seed_fund_info(engine)                         # 快照 UPDATE 的目标行

    stats = manager_change_pipeline(engine, FakeClient(), store, S,
                                    start_date=SD_WIN, end_date=ED_WIN, limit=2)

    assert stats["status"] == "DONE" and stats["rows"] == 2 and stats["high"] == 2
    assert stats["snapshot"] == 1                   # 旧 HIGH IN 行被守卫拦下
    with engine.begin() as c:
        snap = c.execute(sa.text("SELECT MANAGER_NAME FROM eid_fund_info "
                                 "WHERE FUND_CODE=:f"), {"f": FC}).scalar()
        n_ann = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_manager_change_ann "
                                  "WHERE FUND_CODE=:f"), {"f": FC}).scalar()
    assert snap == "钱七"                           # 两条公告均无共同管理/既有快照
    assert n_ann == 2                               # 两行公告级解析都落地


def test_pdf_download_backfill_and_failed_isolation(clean_db, tmp_path, monkeypatch):
    """PDF_PATH 空 → 下载归档登记回填 → HIGH 解析; 下载炸 → 台账 FAILED 不回填,
    好份 DONE 继续(单份失败不中止整批)。"""
    engine = clean_db
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)    # 合成 PDF 过默认 10KB 体积校验
    store = RawStore(str(tmp_path))
    _seed(engine, [_brow(999603, 999703, TITLE1),                  # 下载成功
                   _brow(999604, 999704, TITLE1)])                 # 下载抛错
    fc = FakeClient(payloads={999703: _make_pdf("公告\n聘任王五担任本基金基金经理，"
                                                "自2026年12月20日起。")},
                    raise_uids={999704})

    stats = manager_change_pipeline(engine, fc, store, S,
                                    start_date=SD_WIN, end_date=ED_WIN, limit=2)

    assert stats["status"] == "DONE"                # 单份失败不中止整批
    assert stats["rows"] == 1 and stats["high"] == 1 and stats["snapshot"] == 1
    assert [u for u, _ in stats["failed"]] == ["999604"]
    assert fc.pdf_calls == [999704, 999703]   # 同日扫描序 UDID DESC: 999604 先炸
    assert (tmp_path / "document_pdf" / "999603.pdf").exists()
    with engine.begin() as c:
        p = c.execute(sa.text("SELECT PDF_PATH FROM eid_bulletin "
                              "WHERE UPLOAD_INFO_DETAIL_ID=999603")).scalar()
        row = c.execute(sa.text("SELECT CONFIDENCE, IN_MANAGERS, CHANGE_DATE "
                                "FROM eid_fund_manager_change_ann "
                                "WHERE ANNOUNCE_DETAIL_ID=999603")).mappings().one()
        led = {r["TARGET_ID"]: r for r in c.execute(t_process_log.select().where(
            t_process_log.c.PROCESS_TYPE == PTYPE,
            t_process_log.c.TARGET_ID.in_(TARGETS[2:]))).mappings().all()}
        cat = c.execute(sa.text("SELECT DOMAIN, RAW_PATH FROM eid_raw_fetch_catalog "
                                "WHERE RAW_PATH='document_pdf/999603.pdf'")).mappings().one()
    assert p == "document_pdf/999603.pdf"           # 回填
    assert (row["CONFIDENCE"], row["IN_MANAGERS"]) == ("HIGH", "王五")
    assert row["CHANGE_DATE"] == dt.date(2026, 12, 20)
    assert led["999603"]["STATUS"] == "DONE" and led["999604"]["STATUS"] == "FAILED"
    assert "boom download" in led["999604"]["DETAIL"]
    assert cat["DOMAIN"] == "document_pdf"


# ============================ XBRL 双源路由(dev MySQL) ============================

XBRL_HTML = (FIX / "manager_change_xbrl_002656.html").read_bytes()


def test_xbrl_route_real_fixture(clean_db, tmp_path, monkeypatch):
    """双源优先 XBRL: 公告行带 XBRL_INSTANCE_ID → 下载 instance_html_view →
    归档 xbrl_instance 域+登记+回填 XBRL_PATH → 结构化解析 SOURCE_KIND='XBRL'
    (三列模型 IN=仇泽民/OTHER=孙伟, 真站 fixture pin 值); 重跑在盘复用零请求。"""
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)    # 合成 PDF 过默认 10KB 体积校验
    engine = clean_db
    store = RawStore(str(tmp_path))
    _seed(engine, [_brow(999601, 999701, TITLE2, iid=999901)])
    _seed_fund_info(engine)
    fc = FakeClient(payloads={999701: _make_pdf("公告\n聘任仇泽民担任本基金基金经理。")},
                    xbrl_payloads={999901: XBRL_HTML})

    stats = manager_change_pipeline(engine, fc, store, S,
                                    start_date=SD_WIN, end_date=ED_WIN, limit=1)

    assert stats["status"] == "DONE" and stats["failed"] == []
    assert stats["processed"] == 1 and stats["rows"] == 1 and stats["high"] == 1
    assert stats["snapshot"] == 1
    assert fc.pdf_calls == [] and fc.xbrl_calls == [999901]  # prefer_xbrl: XBRL id 在手跳过 PDF 预取(12-20)

    with engine.begin() as c:
        ann = c.execute(t_manager_change.select().where(
            t_manager_change.c.ANNOUNCE_DETAIL_ID == 999601)).mappings().one()
        xp = c.execute(sa.text("SELECT XBRL_PATH, PDF_PATH FROM eid_bulletin "
                               "WHERE UPLOAD_INFO_DETAIL_ID=999601")).mappings().one()
        snap = c.execute(sa.text("SELECT MANAGER_NAME FROM eid_fund_info "
                                 "WHERE FUND_CODE=:f"), {"f": FC}).scalar()
        led = c.execute(t_process_log.select().where(
            t_process_log.c.PROCESS_TYPE == PTYPE,
            t_process_log.c.TARGET_ID == "999601")).mappings().one()
        cat = c.execute(sa.text("SELECT DOMAIN, RAW_PATH FROM eid_raw_fetch_catalog "
                                "WHERE RAW_PATH='xbrl_instance/999901.html'")).mappings().one()
    assert ann["SOURCE_KIND"] == "XBRL"
    assert (ann["IN_MANAGERS"], ann["OUT_MANAGERS"], ann["OTHER_MANAGERS"]) == (
        "仇泽民", None, "孙伟")
    assert ann["CHANGE_DATE"] == dt.date(2026, 10, 30)
    assert ann["CONFIDENCE"] == "HIGH" and "type=增聘" in ann["PARSE_NOTE"]
    assert "instance_html_view" in ann["XBRL_URL"] and "instanceid=999901" in ann["XBRL_URL"]
    assert xp["XBRL_PATH"] == "xbrl_instance/999901.html" and xp["PDF_PATH"] is None  # prefer_xbrl: 未预取 PDF(12-20)
    assert snap == "孙伟、仇泽民"                    # 留任共同经理+新任(权威名单)
    assert led["DETAIL"].startswith("high in=仇泽民") and "src=XBRL" in led["DETAIL"]
    assert cat["DOMAIN"] == "xbrl_instance"
    assert (tmp_path / "xbrl_instance" / "999901.html").is_file()

    # 重跑: XBRL_PATH/PDF_PATH 在盘复用 → 零下载, 台账防重复
    fc2 = FakeClient()
    stats2 = manager_change_pipeline(engine, fc2, store, S,
                                     start_date=SD_WIN, end_date=ED_WIN, limit=1)
    assert stats2["processed"] == 0 and stats2["skipped_done"] == 1
    assert fc2.pdf_calls == [] and fc2.xbrl_calls == []


def test_xbrl_fetch_fails_falls_back_to_pdf(clean_db, tmp_path):
    """XBRL 下载炸(重试后仍失败)→ 不归档不回填, 回退 PDF 解析 SOURCE_KIND='PDF',
    公告行 XBRL_PATH 保持 NULL, 单份不 FAILED。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    stored = store.save("document_pdf", "999602.pdf", _make_pdf(
        "ZZMC01基金公告\n聘任钱七担任本基金基金经理，自2026年6月1日起。"), meta={"src": "t"})
    _seed(engine, [_brow(999602, 999702, TITLE1, pdf_path=stored.rel_path, iid=999902)])
    _seed_fund_info(engine)
    fc = FakeClient(raise_xbrl={999902})

    stats = manager_change_pipeline(engine, fc, store, S,
                                    start_date=SD_WIN, end_date=ED_WIN, limit=1)

    assert stats["status"] == "DONE" and stats["processed"] == 1
    assert fc.xbrl_calls == [999902] and fc.pdf_calls == []
    with engine.begin() as c:
        ann = c.execute(t_manager_change.select().where(
            t_manager_change.c.ANNOUNCE_DETAIL_ID == 999602)).mappings().one()
        xp = c.execute(sa.text("SELECT XBRL_PATH FROM eid_bulletin "
                               "WHERE UPLOAD_INFO_DETAIL_ID=999602")).scalar()
    assert ann["SOURCE_KIND"] == "PDF" and ann["XBRL_URL"] is None
    assert (ann["IN_MANAGERS"], ann["CONFIDENCE"]) == ("钱七", "HIGH")
    assert xp is None


def test_pdf_fallback_source_kind_and_other_column(clean_db, tmp_path):
    """无 XBRL 证据(iid/XBRL_PATH 全空)→ 不发 XBRL 请求, 纯 PDF 路:
    SOURCE_KIND='PDF', OTHER_MANAGERS=留任共同经理(PDF CO_MANAGERS 同义映射)。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    stored = store.save("document_pdf", "999603.pdf",
                        (FIX / "manager_change_real_1.pdf").read_bytes(),
                        meta={"src": "t"})
    _seed(engine, [_brow(999603, 999703, TITLE1, pdf_path=stored.rel_path)])
    _seed_fund_info(engine)
    fc = FakeClient()

    stats = manager_change_pipeline(engine, fc, store, S,
                                    start_date=SD_WIN, end_date=ED_WIN, limit=1)

    assert stats["status"] == "DONE" and stats["snapshot"] == 1
    assert fc.xbrl_calls == [] and fc.pdf_calls == []
    with engine.begin() as c:
        ann = c.execute(t_manager_change.select().where(
            t_manager_change.c.ANNOUNCE_DETAIL_ID == 999603)).mappings().one()
    assert ann["SOURCE_KIND"] == "PDF" and ann["XBRL_URL"] is None
    assert ann["OTHER_MANAGERS"] == "成雨轩"         # 共同管理 → 三列模型第三列
    assert (ann["IN_MANAGERS"], ann["OUT_MANAGERS"]) == ("柳世庆", None)
