"""DocumentPipeline 基类测试: 反连接防重/失败隔离/排序/limit/预算护栏/stats 形状。

仿 test_collector_base / test_dividend_pipeline 的 fake client + RawStore 模式,
dev MySQL 真库哨兵隔离: 公告哨兵码 ZZDB001(真站码表无 Z 前缀)/基金族 ZZDB01,
UPLOAD_INFO_DETAIL_ID 999701~999716 / UPLOAD_INFO_ID 999801~999816(999711~
999716 为扫描窗口用例三行×三月), 台账 PROCESS_TYPE='zzdocbase_parse', RAW/批次
域 'zz_docbase'; 前后条件 DELETE + 收尾 0 残留断言; RAW 落盘 tmp_path, 以在盘
PDF_PATH 复用为主(零 HTTP), 仅下载分支用例经 FakeClient 回 fitz 现制 PDF。
基类走真 SQL(eid_bulletin LEFT JOIN eid_process_log 反连接 / eid_process_log
台账 / eid_crawl_batch 批次), DemoPipeline 只提供最小业务(记录 text + DONE
台账, poison 份抛错)。窗口用例: FC100050 真站码哨行验证 _scan_bulletins 起止
双界(上界缺月3行), 倒走月窗(月3窗→月1-2窗)并集全覆盖 + 台账防重 —— 前向开窗
(start 有界无终界)结构性漏早月行的回归锚。
"""
import datetime as dt

import fitz
import pytest
import sqlalchemy as sa

from funddm.collectors import document_pdf as dpdf
from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import (t_bulletin, t_crawl_batch, t_process_log,
                              t_raw_fetch)
from funddm.eid.client import FetchResult
from funddm.pipelines.document_base import DocumentPipeline
from funddm.raw_store import RawStore

FC, FID = "ZZDB01", "ZZFIDDB"
RCODE = "ZZDB001"
RC_MAN = "FC100050"  # 真站码: 窗口上界用例(与真站 FC100050 行混扫, 断言按哨行过滤)
UDIDS = [999701, 999702, 999711, 999712, 999713, 999714, 999715, 999716]
UIDS = [999801, 999802, 999811, 999812, 999813, 999814, 999815, 999816]
TARGETS = [str(u) for u in UDIDS]
PTYPE = "zzdocbase_parse"
DOM = "zz_docbase"
BASE = "https://eid.csrc.gov.cn"
D1, D2 = dt.date(2026, 1, 10), dt.date(2026, 6, 20)  # 旧/新两份(排序用)
# 窗口用例三个月(各两行): W1/W2 在扫描窗内, W3 在上界外
W1, W2, W3 = dt.date(2026, 3, 10), dt.date(2026, 4, 10), dt.date(2026, 5, 10)
START = "2000-01-01"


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


class FakeClient:
    """EidClient.get 契约模拟(instance_show_pdf_id 单参数下载)。"""

    def __init__(self, payloads=None):
        self.payloads = payloads or {}
        self.pdf_calls: list[int] = []

    def get(self, path, params=None):
        uid = int(params["instanceid"])
        self.pdf_calls.append(uid)
        return FetchResult(self.payloads[uid], 200, "application/pdf", BASE + path)


class DemoPipeline(DocumentPipeline):
    """最小具体子类: 业务=记录 (UDID, text) + DONE 台账; poison 份抛错(毒份
    隔离/台账 FAILED 由基类兜)。scan_rows 演示 gaiyao 型口径: limit 不下推
    SQL, 由基类截断待处理清单(SQL 侧截断口径由 dividend 测试覆盖); end_date
    透传 _scan_bulletins 上界。"""

    ledger_type = PTYPE
    domain = DOM
    success_key = "processed"

    def __init__(self, engine, client, store, settings, poison=()):
        super().__init__(engine, client, store, settings)
        self.poison = set(poison)
        self.seen: list[tuple[str, str | None]] = []

    def scan_rows(self, start_date, end_date, limit):
        return self._scan_bulletins([RCODE], start_date, end_date)

    def process_doc(self, row, text):
        udid = str(row["ANNOUNCE_DETAIL_ID"])
        if udid in self.poison:
            raise RuntimeError(f"poison {udid}")
        self.seen.append((udid, text))
        with self.engine.begin() as c:
            self._ledger(c, udid, "DONE", f"text:{len(text or '')}")
        return {"rows": 1}


def _brow(udid, uid, udate, pdf_path=None, rcode=RCODE):
    return {"UPLOAD_INFO_DETAIL_ID": udid, "UPLOAD_INFO_ID": uid,
            "XBRL_INSTANCE_ID": None, "FUND_ID": FID, "FUND_CODE": FC,
            "FUND_SHORT_NAME": "ZZDB基类测试基金", "ORGAN_NAME": "ZZDB测试机构",
            "REPORT_CODE": rcode, "REPORT_NAME": "ZZDB01测试公告",
            "REPORT_DESC": None, "REPORT_YEAR": None, "UPLOAD_DATE": udate,
            "REPORT_SEND_DATE": udate, "TABLE_NAME": "PDF",
            "CORRECTIONS_NUM": 0, "PDF_PATH": pdf_path, "XBRL_PATH": None,
            "FETCH_ID": 1}


def _wipe(engine):
    """哨兵条件清理(前后各一次); 目录按 RAW_PATH 哨兵前缀, 批次按专域。"""
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(sa.or_(
            t_bulletin.c.FUND_CODE == FC,
            t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_(UDIDS))))
        c.execute(t_process_log.delete().where(
            t_process_log.c.PROCESS_TYPE == PTYPE,
            t_process_log.c.TARGET_ID.in_(TARGETS)))
        c.execute(t_raw_fetch.delete().where(
            t_raw_fetch.c.RAW_PATH.like(f"{DOM}/9997%")))
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == DOM))


def _wipe_ledger(engine):
    """只清台账(排序用例两轮跑同一批公告)。"""
    with engine.begin() as c:
        c.execute(t_process_log.delete().where(
            t_process_log.c.PROCESS_TYPE == PTYPE,
            t_process_log.c.TARGET_ID.in_(TARGETS)))


def _residual(engine) -> int:
    """残留哨兵行数(公告/台账/目录/批次四个落点全查)。"""
    with engine.begin() as c:
        return sum(
            c.execute(sa.text(q)).scalar() for q in (
                f"SELECT COUNT(*) FROM eid_bulletin WHERE FUND_CODE='{FC}'",
                f"SELECT COUNT(*) FROM eid_process_log WHERE PROCESS_TYPE='{PTYPE}'",
                f"SELECT COUNT(*) FROM eid_raw_fetch_catalog WHERE RAW_PATH LIKE '{DOM}/9997%'",
                f"SELECT COUNT(*) FROM eid_crawl_batch WHERE DOMAIN='{DOM}'",
            ))


@pytest.fixture
def clean_db():
    engine = get_engine()
    _wipe(engine)
    yield engine
    _wipe(engine)
    assert _residual(engine) == 0  # 0 残留断言


def _seed_disk_pdfs(engine, store, rows):
    """在盘 PDF + 公告行(PDF_PATH 指向归档件 → 零下载)。"""
    seeds = []
    for udid, uid, udate in rows:
        rel = store.save(DOM, f"{udid}.pdf",
                         _make_pdf(f"ZZDB01公告{udid}测试文本行"), meta={"src": "t"}).rel_path
        seeds.append(_brow(udid, uid, udate, pdf_path=rel))
    with engine.begin() as c:
        insert_rows(c, t_bulletin, seeds, ["PDF_PATH", "XBRL_PATH"])


def test_antijoin_done_skipped(clean_db, tmp_path):
    """反连接防重: 预置 DONE 台账 → 扫描 LEFT JOIN 标 DONE_SEEN → 基类跳过
    (skipped_done 计数, 不处理不重跑); 重跑全跳过, 台账行数不翻倍。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    _seed_disk_pdfs(engine, store, [(999701, 999801, D1), (999702, 999802, D2)])
    with engine.begin() as c:  # 预置 999701 DONE 台账(真 SQL 反连接命中)
        insert_rows(c, t_process_log,
                    [{"PROCESS_TYPE": PTYPE, "TARGET_ID": "999701",
                      "STATUS": "DONE", "DETAIL": "prev"}], ["DETAIL"])

    pipe = DemoPipeline(engine, FakeClient(), store, S)
    stats = pipe.run(START, "2027-01-01")

    assert stats["status"] == "DONE" and stats["error"] is None
    assert stats["announcements"] == 2 and stats["skipped_done"] == 1
    assert stats["processed"] == 1 and stats["failed"] == []
    assert [u for u, _ in pipe.seen] == ["999702"]  # 只有未 DONE 的 999702 进待处理
    assert pipe.seen[0][1].startswith("ZZDB01公告999702")  # 在盘 PDF 文本已提取传入
    with engine.begin() as c:
        n = c.execute(sa.text(f"SELECT COUNT(*) FROM eid_process_log "
                              f"WHERE PROCESS_TYPE='{PTYPE}'")).scalar()
    assert n == 2  # 999701 旧 DONE 保留(ODKU) + 999702 新 DONE

    # 重跑: 两行均 DONE → 全跳过, 零处理零失败
    stats2 = DemoPipeline(engine, FakeClient(), store, S).run(START, "2027-01-01")
    assert stats2["announcements"] == 2 and stats2["skipped_done"] == 2
    assert stats2["processed"] == 0 and stats2["failed"] == []


def test_failure_isolation_failed_ledger_continue(clean_db, tmp_path):
    """毒份隔离: 单份抛错 → 台账 FAILED(独立事务)+ failed 清单, 好份 DONE 继续,
    不中止整批; 批次终态 DONE + ERROR_MSG 毒份清单 + 簿记计数; FAILED 下轮
    重试, DONE 防重复(防重复只挡成功件)。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    _seed_disk_pdfs(engine, store, [(999701, 999801, D1), (999702, 999802, D2)])
    pipe = DemoPipeline(engine, FakeClient(), store, S, poison={"999701"})

    stats = pipe.run(START, "2027-01-01")

    assert stats["status"] == "DONE"                    # 单份失败不中止整批
    assert stats["announcements"] == 2 and stats["processed"] == 1
    assert [u for u, _ in stats["failed"]] == ["999701"]
    assert "poison 999701" in stats["failed"][0][1]
    assert stats["error"] == ("failed announcements: "
                              "999701: poison 999701")  # 毒份清单进运维信号
    assert [u for u, _ in pipe.seen] == ["999702"]      # 毒份后的好份照常处理
    with engine.begin() as c:
        led = {r["TARGET_ID"]: r for r in c.execute(t_process_log.select().where(
            t_process_log.c.PROCESS_TYPE == PTYPE)).mappings().all()}
        bat = c.execute(sa.text(f"SELECT STATUS, ERROR_MSG, ROWS_DONE, REQUESTS_DONE "
                                f"FROM eid_crawl_batch WHERE DOMAIN='{DOM}'")).mappings().one()
    assert led["999701"]["STATUS"] == "FAILED" and "poison" in led["999701"]["DETAIL"]
    assert led["999702"]["STATUS"] == "DONE"
    assert "999701: poison 999701" in (bat["ERROR_MSG"] or "")
    assert bat["STATUS"] == "DONE"
    assert bat["ROWS_DONE"] == 1 and bat["REQUESTS_DONE"] == 2

    # 重跑: DONE 跳过, FAILED 重试(再毒再记) —— 防重复只挡成功件
    stats2 = DemoPipeline(engine, FakeClient(), store, S, poison={"999701"}).run(START, "2027-01-01")
    assert stats2["announcements"] == 2 and stats2["skipped_done"] == 1
    assert stats2["processed"] == 0
    assert [u for u, _ in stats2["failed"]] == ["999701"]


class SkipDemoPipeline(DemoPipeline):
    """skip_doc 钩子演示子类: skip_udids 内的份返回跳过原因(结构性不可处理)。"""

    def __init__(self, *a, skip_udids=(), **kw):
        super().__init__(*a, **kw)
        self._skip = set(skip_udids)

    def skip_doc(self, row):
        udid = str(row["ANNOUNCE_DETAIL_ID"])
        return f"结构不可处理 {udid}" if udid in self._skip else None


def test_skip_doc_hook_ledger_done_no_retry(clean_db, tmp_path):
    """skip_doc 钩子: 命中份不经 ensure_pdf/process_doc 直接跳过, 台账 DONE
    (skip: 原因) 留痕防重扫(noevent 同口径, 不产 FAILED 重试循环), stats 按
    需计 skipped_precheck; 重跑 DONE_SEEN 反连接排除全跳过。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    _seed_disk_pdfs(engine, store, [(999701, 999801, D1), (999702, 999802, D2)])
    pipe = SkipDemoPipeline(engine, FakeClient(), store, S, skip_udids={"999701"})

    stats = pipe.run(START, "2027-01-01")

    assert stats["status"] == "DONE" and stats["error"] is None
    assert stats["announcements"] == 2 and stats["skipped_precheck"] == 1
    assert stats["processed"] == 1 and stats["failed"] == []
    assert [u for u, _ in pipe.seen] == ["999702"]  # 跳过份不进 process_doc
    with engine.begin() as c:
        led = {r["TARGET_ID"]: r for r in c.execute(t_process_log.select().where(
            t_process_log.c.PROCESS_TYPE == PTYPE)).mappings().all()}
    assert led["999701"]["STATUS"] == "DONE"
    assert led["999701"]["DETAIL"].startswith("skip:")
    assert led["999702"]["STATUS"] == "DONE"

    # 重跑: 跳过份已 DONE_SEEN → 反连接排除, 无重试循环; 本轮零跳过键不出现
    stats2 = SkipDemoPipeline(engine, FakeClient(), store, S,
                              skip_udids={"999701"}).run(START, "2027-01-01")
    assert stats2["skipped_done"] == 2 and stats2["processed"] == 0
    assert stats2["failed"] == [] and "skipped_precheck" not in stats2


def test_order_desc_and_limit(clean_db, tmp_path):
    """排序: order_desc=True 最新优先(既有 pipeline 缺省口径), False 最旧优先;
    limit 截断待处理清单(排序后取前 N, 最新优先时保最新)。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    _seed_disk_pdfs(engine, store, [(999701, 999801, D1), (999702, 999802, D2)])

    pipe = DemoPipeline(engine, FakeClient(), store, S)
    stats = pipe.run(START, "2027-01-01", order_desc=True)
    assert stats["processed"] == 2
    assert [u for u, _ in pipe.seen] == ["999702", "999701"]  # 新→旧

    _wipe_ledger(engine)
    pipe2 = DemoPipeline(engine, FakeClient(), store, S)
    stats2 = pipe2.run(START, "2027-01-01", order_desc=False)
    assert stats2["processed"] == 2
    assert [u for u, _ in pipe2.seen] == ["999701", "999702"]  # 旧→新

    _wipe_ledger(engine)
    pipe3 = DemoPipeline(engine, FakeClient(), store, S)
    stats3 = pipe3.run(START, "2027-01-01", order_desc=True, limit=1)
    assert stats3["announcements"] == 2 and stats3["skipped_done"] == 0
    assert stats3["processed"] == 1
    assert [u for u, _ in pipe3.seen] == ["999702"]           # 最新优先截断


def test_budget_guard_stops_early(clean_db, tmp_path):
    """预算护栏: budget_min=0 → 首份处理前即停, 零处理零失败, status 仍 DONE
    (正常收尾非灾难), stats["budget_stop"]=True, 批次簿记 0/0; 不设预算全处理
    且无 budget_stop 键。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    _seed_disk_pdfs(engine, store, [(999701, 999801, D1), (999702, 999802, D2)])

    pipe = DemoPipeline(engine, FakeClient(), store, S)
    stats = pipe.run(START, "2027-01-01", budget_min=0)

    assert stats["status"] == "DONE" and stats["error"] is None
    assert stats["announcements"] == 2 and stats["processed"] == 0
    assert stats["failed"] == [] and stats.get("budget_stop") is True
    assert pipe.seen == []                                   # 一份未处理
    with engine.begin() as c:
        bat = c.execute(sa.text(f"SELECT ROWS_DONE, REQUESTS_DONE FROM eid_crawl_batch "
                                f"WHERE DOMAIN='{DOM}'")).mappings().one()
    assert (bat["ROWS_DONE"], bat["REQUESTS_DONE"]) == (0, 0)

    # 不设预算: 全部处理, 无 budget_stop 键
    stats2 = DemoPipeline(engine, FakeClient(), store, S).run(START, "2027-01-01")
    assert stats2["processed"] == 2 and "budget_stop" not in stats2


def test_stats_shape_summary_and_download(clean_db, tmp_path, monkeypatch):
    """stats 形状: 基础键 + success_key + process_doc 数值摘要(rows)并入;
    ensure_pdf 下载分支: PDF_PATH 空 → FakeClient 下载 → 归档/登记/DATA_DATE
    取 UPLOAD_DATE/PDF_PATH 回填。"""
    engine = clean_db
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)  # 合成 PDF 数百字节过不了默认 10KB
    store = RawStore(str(tmp_path))
    rel = store.save(DOM, "999701.pdf", _make_pdf("ZZDB01在盘件测试文本行"),
                     meta={"src": "t"}).rel_path
    with engine.begin() as c:
        insert_rows(c, t_bulletin, [_brow(999701, 999801, D2, pdf_path=rel),
                                    _brow(999702, 999802, D1)],  # 999702 无 PDF → 下载
                    ["PDF_PATH", "XBRL_PATH"])
    fc = FakeClient(payloads={999802: _make_pdf("ZZDB01下载件测试文本行")})
    pipe = DemoPipeline(engine, fc, store, S)

    stats = pipe.run(START, "2027-01-01", order_desc=True)

    assert set(stats) == {"status", "announcements", "processed", "failed",
                          "skipped_done", "error", "rows"}
    assert stats["status"] == "DONE" and stats["error"] is None
    assert stats["announcements"] == 2 and stats["processed"] == 2
    assert stats["failed"] == [] and stats["skipped_done"] == 0
    assert stats["rows"] == 2                                # process_doc 摘要并入
    assert fc.pdf_calls == [999802]                          # 仅缺件触发下载
    assert (tmp_path / DOM / "999702.pdf").exists()          # 归档 <domain>/<UDID>.pdf
    with engine.begin() as c:
        p = c.execute(sa.text("SELECT PDF_PATH FROM eid_bulletin "
                              "WHERE UPLOAD_INFO_DETAIL_ID=999702")).scalar()
        cat = c.execute(sa.text(f"SELECT DOMAIN, DATA_DATE, BATCH_ID FROM "
                                f"eid_raw_fetch_catalog "
                                f"WHERE RAW_PATH='{DOM}/999702.pdf'")).mappings().one()
        n_led = c.execute(sa.text(f"SELECT COUNT(*) FROM eid_process_log "
                                  f"WHERE PROCESS_TYPE='{PTYPE}' "
                                  f"AND STATUS='DONE'")).scalar()
    assert p == f"{DOM}/999702.pdf"                          # PDF_PATH 回填
    assert cat["DOMAIN"] == DOM and cat["BATCH_ID"]
    assert cat["DATA_DATE"] == D1                            # 登记取公告 UPLOAD_DATE
    assert n_led == 2


def _seed_window_rows(engine, rcode):
    """窗口用例 6 行(三月各两行, FC100050 或哨兵码, 无 PDF 也可扫)。"""
    rows = [_brow(999711, 999811, W1, rcode=rcode), _brow(999712, 999812, W1, rcode=rcode),
            _brow(999713, 999813, W2, rcode=rcode), _brow(999714, 999814, W2, rcode=rcode),
            _brow(999715, 999815, W3, rcode=rcode), _brow(999716, 999816, W3, rcode=rcode)]
    with engine.begin() as c:
        insert_rows(c, t_bulletin, rows, ["PDF_PATH", "XBRL_PATH"])


def test_scan_end_bound_excludes_later_months(clean_db, tmp_path):
    """扫描上界: _scan_bulletins start~end 双界只返回窗口内行(W3 月行被排除),
    end 缺省(None)开放上界向后兼容(全部可见) —— 前向开窗结构性漏行的修复点。
    真站 FC100050 码混扫: 断言只对哨行(UDID 集合)。"""
    engine = clean_db
    _seed_window_rows(engine, RC_MAN)
    pipe = DemoPipeline(engine, FakeClient(), RawStore(str(tmp_path)), S)

    got = pipe._scan_bulletins([RC_MAN], "2026-03-01", "2026-04-30")
    ids = {r["ANNOUNCE_DETAIL_ID"] for r in got}
    assert {999711, 999712, 999713, 999714} <= ids           # W1+W2 月行在内
    assert 999715 not in ids and 999716 not in ids           # W3 月行被上界排除

    open_ids = {r["ANNOUNCE_DETAIL_ID"] for r in
                pipe._scan_bulletins([RC_MAN], "2026-03-01")}  # 无上界(向后兼容)
    assert {999711, 999712, 999713, 999714, 999715, 999716} <= open_ids


def test_backward_windows_full_coverage_ledger_dedupe(clean_db, tmp_path):
    """倒走月窗全覆盖: 先月3窗(上界收口, announcements 恰 2)再月1-2窗(恰 4)
    → 并集覆盖全部行; 大窗重跑全 skipped_done(台账防重, 零重处理) —— 与前向
    开窗(月1行被后续窗起点排除)互为镜像的回归锚。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    _seed_disk_pdfs(engine, store, [(999711, 999811, W1), (999712, 999812, W1),
                                    (999713, 999813, W2), (999714, 999814, W2),
                                    (999715, 999815, W3), (999716, 999816, W3)])
    pipe = DemoPipeline(engine, FakeClient(), store, S)

    r3 = pipe.run("2026-05-01", "2026-05-31", order_desc=True)
    assert r3["announcements"] == 2 and r3["processed"] == 2
    assert [u for u, _ in pipe.seen] == ["999716", "999715"]  # 月3窗恰含月3行(新→旧)

    r12 = pipe.run("2026-03-01", "2026-04-30", order_desc=True)
    assert r12["announcements"] == 4 and r12["processed"] == 4
    assert [u for u, _ in pipe.seen] == ["999716", "999715", "999714", "999713",
                                         "999712", "999711"]  # 4~3 月降序补齐

    r_all = pipe.run(START, None, order_desc=True)            # 开放大窗重跑
    assert r_all["announcements"] == 6 and r_all["skipped_done"] == 6
    assert r_all["processed"] == 0 and r_all["failed"] == []
    assert len(pipe.seen) == 6                                # 台账防重: 无重复处理
