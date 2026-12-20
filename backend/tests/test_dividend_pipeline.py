"""dividend_pipeline 分红 pipeline 测试: fake client 全链路, dev MySQL, 无 HTTP。

链路: 扫描 eid_bulletin 近 N 天 FC130050/FC130060 分红公告(eid_process_log
LEFT JOIN 只排除 DONE 台账, FAILED 下轮重试) → PDF 确保已下载(PDF_PATH 在盘
直接复用零下载 / 缺失则 instance_show_pdf_id 单参数下载 fitz 现制真 PDF →
三重校验 → RawStore 归档 document_pdf/<UDID>.pdf → catalog 登记 → PDF_PATH
回填) → fitz 文本 → extract_events(无 PDF 时标题规则 LOW 占位行兜底) →
按公告先删后插 eid_event_dividend(SOURCE_TYPE='ANNOUNCE', EX_DATE 缺失置
'1000-01-01' 占位) → 台账 DONE(DETAIL='events:N src=PDF pdf:有/无'(xbrl 源为 src=XBRL))。

隔离纪律(dev 库窗口内有真站 FC130050 公告数百条): 扫描 ORDER BY UPLOAD_DATE
DESC + LIMIT → 哨兵公告 UPLOAD_DATE 一律置未来(今日+365d)恒排最前, 且 pipeline
调用一律用显式窗口 SD_WIN~ED_WIN(今日+364~+370)恰覆盖哨兵邻域 —— 扫描上下界
双收口, 真站行(<=今日)不进扫描结果集, 不写真站台账/事件行。

哨兵与清理纪律: FUND_CODE='ZZDV01'(FUND_ID='ZZFID01'), 公告
UPLOAD_INFO_DETAIL_ID 999201~999203 / UPLOAD_INFO_ID 999301~999303, 前后条件
DELETE(台账按 PROCESS_TYPE='dividend_parse' + 哨兵 TARGET_ID; 目录按
RAW_PATH 'document_pdf/9992%'; 批次按 DOMAIN='dividend_pipeline'), 收尾断言
0 残留; RAW 落盘在 tmp_path, FakeClient 不发真站请求。
"""
import datetime as dt

import fitz
import pytest
import sqlalchemy as sa

from funddm.collectors import document_pdf as dpdf
from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import (t_bulletin, t_crawl_batch, t_event_dividend,
                              t_process_log, t_raw_fetch)
from funddm.eid.client import FetchResult
from funddm.pipelines.dividend import dividend_pipeline
from funddm.raw_store import RawStore

FC, FID = "ZZDV01", "ZZFID01"
UDIDS = [999201, 999202, 999203]
TARGETS = [str(u) for u in UDIDS]
# 未来日期: LIMIT 截断的扫描(UPLOAD_DATE DESC)恒先命中哨兵行, 真站行不进结果集
UDATE = dt.date.today() + dt.timedelta(days=365)
# 显式窗口(今日+364~+370)恰覆盖哨兵邻域: 扫描上下界双收口, 真站行(<=今日)不进窗
SD_WIN = (UDATE - dt.timedelta(days=1)).isoformat()
ED_WIN = (UDATE + dt.timedelta(days=5)).isoformat()
BASE = "https://eid.csrc.gov.cn"
DIV_TEXT = ("ZZDV01基金分红公告\n每10份基金份额派发现金红利0.50元\n"
            "权益登记日：2026年12月25日\n除息日：2027年1月5日\n红利发放日：2027年1月8日")


class S:
    base_url = BASE


def _make_pdf(text: str) -> bytes:
    """fitz 现制分红 PDF(逐行插入, china-s 中文字体)。"""
    doc = fitz.open()
    page = doc.new_page()
    for i, line in enumerate(text.splitlines()):
        page.insert_text((40, 72 + 14 * i), line, fontname="china-s", fontsize=10)
    data = doc.tobytes()
    doc.close()
    return data


class FakeClient:
    """EidClient.get 契约模拟(instance_show_pdf_id 单参数下载)。
    payloads 按 instanceid 分发字节; raise_uids 中的码直接抛错(网络层灾难)。"""

    def __init__(self, payloads=None, raise_uids=()):
        self.payloads = payloads or {}
        self.raise_uids = set(raise_uids)
        self.pdf_calls: list[int] = []

    def get(self, path, params=None):
        uid = int(params["instanceid"])
        self.pdf_calls.append(uid)
        if uid in self.raise_uids:
            raise RuntimeError(f"boom download {uid}")
        return FetchResult(self.payloads[uid], 200, "application/pdf", BASE + path)


def _brow(udid, uid, rcode="FC130050", rname=None, pdf_path=None):
    return {"UPLOAD_INFO_DETAIL_ID": udid, "UPLOAD_INFO_ID": uid,
            "XBRL_INSTANCE_ID": None, "FUND_ID": FID, "FUND_CODE": FC,
            "FUND_SHORT_NAME": "ZZDV分红测试基金", "ORGAN_NAME": "ZZDV测试机构",
            "REPORT_CODE": rcode, "REPORT_NAME": rname or "ZZDV01基金分红公告",
            "REPORT_DESC": None, "REPORT_YEAR": None, "UPLOAD_DATE": UDATE,
            "REPORT_SEND_DATE": UDATE, "TABLE_NAME": "PDF",
            "CORRECTIONS_NUM": 0, "PDF_PATH": pdf_path, "XBRL_PATH": None,
            "FETCH_ID": 1}


def _wipe(engine):
    """哨兵条件清理(前后各一次); 目录/批次按哨兵 RAW_PATH 前缀与专域定位。"""
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(sa.or_(
            t_bulletin.c.FUND_CODE == FC,
            t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_(UDIDS))))
        c.execute(t_event_dividend.delete().where(
            t_event_dividend.c.ANNOUNCE_DETAIL_ID.in_(UDIDS)))
        c.execute(t_process_log.delete().where(
            t_process_log.c.PROCESS_TYPE == "dividend_parse",
            t_process_log.c.TARGET_ID.in_(TARGETS)))
        c.execute(t_raw_fetch.delete().where(
            t_raw_fetch.c.RAW_PATH.like("document_pdf/9992%")))
        c.execute(t_crawl_batch.delete().where(
            t_crawl_batch.c.DOMAIN == "dividend_pipeline"))


def _residual(engine) -> int:
    """残留哨兵行数(公告/事件/台账/目录/批次五个落点全查)。"""
    with engine.begin() as c:
        return sum(
            c.execute(sa.text(q)).scalar() for q in (
                "SELECT COUNT(*) FROM eid_bulletin WHERE FUND_CODE='ZZDV01'",
                "SELECT COUNT(*) FROM eid_event_dividend "
                "WHERE ANNOUNCE_DETAIL_ID IN (999201,999202,999203)",
                "SELECT COUNT(*) FROM eid_process_log WHERE PROCESS_TYPE='dividend_parse' "
                "AND TARGET_ID IN ('999201','999202','999203')",
                "SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                "WHERE RAW_PATH LIKE 'document_pdf/9992%'",
                "SELECT COUNT(*) FROM eid_crawl_batch WHERE DOMAIN='dividend_pipeline'",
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


def test_dividend_flow_ledger_and_rerun(clean_db, tmp_path):
    """全链路: 在盘 PDF 复用(零下载)解析出 0.05 元/份; 无 PDF 走标题规则 LOW 占位;
    台账 2 行 DONE(DETAIL pdf:有/无); 重跑 skipped_done=2 防重复零新增。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    stored = store.save("document_pdf", "999201.pdf", _make_pdf(DIV_TEXT),
                        meta={"src": "test-seed"})
    _seed(engine, [_brow(999201, 999301, pdf_path=stored.rel_path),  # 在盘 → 复用
                   _brow(999202, None)])                             # 无 PDF → 标题规则
    fc = FakeClient()

    stats = dividend_pipeline(engine, fc, store, S, start_date=SD_WIN, end_date=ED_WIN, limit=2)

    assert stats["status"] == "DONE"
    assert stats["announcements"] == 2
    assert stats["events"] == 2 and stats["failed"] == [] and stats["skipped_done"] == 0
    assert fc.pdf_calls == []                                  # 在盘件复用, 零下载

    with engine.begin() as c:
        dv = {r["ANNOUNCE_DETAIL_ID"]: r for r in c.execute(
            t_event_dividend.select().where(
                t_event_dividend.c.ANNOUNCE_DETAIL_ID.in_(UDIDS[:2]))).mappings().all()}
    a, b = dv[999201], dv[999202]
    assert float(a["PER_UNIT_AMOUNT"]) == 0.05                 # 每10份0.50元 → 每份0.05
    assert a["EX_DATE"] == dt.date(2027, 1, 5)                 # PDF 文本解析除息日
    assert a["PAY_DATE"] == dt.date(2027, 1, 8)
    assert a["RECORD_DATE"] == dt.date(2026, 12, 25)
    assert a["CONFIDENCE"] == "MEDIUM" and a["SOURCE_TYPE"] == "ANNOUNCE"
    assert a["DIVIDEND_TYPE"] == "CASH"
    assert (a["FUND_CODE"], a["EID_FUND_ID"]) == (FC, FID)
    assert a["PARSE_NOTE"].startswith("title=")                # 标题注释留痕
    assert b["CONFIDENCE"] == "LOW" and b["PER_UNIT_AMOUNT"] is None
    assert b["EX_DATE"] == dt.date(1000, 1, 1)                 # 未解析日期哨兵占位
    assert b["DIVIDEND_TYPE"] == "CASH"

    # 台账: 2 行 DONE, DETAIL 记事件数与 pdf 有/无
    with engine.begin() as c:
        led = {r["TARGET_ID"]: r for r in c.execute(t_process_log.select().where(
            t_process_log.c.PROCESS_TYPE == "dividend_parse",
            t_process_log.c.TARGET_ID.in_(TARGETS[:2]))).mappings().all()}
    assert set(led) == {"999201", "999202"}
    assert all(r["STATUS"] == "DONE" for r in led.values())
    assert led["999201"]["DETAIL"] == "events:1 src=PDF pdf:有"
    assert led["999202"]["DETAIL"] == "events:1 src=PDF pdf:无"

    # 重跑: 台账防重复 —— 公告仍在窗口(announcements=2)但全部 skipped,
    # 零下载零重解析, 事件行数不翻倍(先删后插幂等)
    stats2 = dividend_pipeline(engine, fc, store, S, start_date=SD_WIN, end_date=ED_WIN, limit=2)
    assert stats2["status"] == "DONE"
    assert stats2["announcements"] == 2 and stats2["skipped_done"] == 2
    assert stats2["events"] == 0 and stats2["failed"] == []
    assert fc.pdf_calls == []                                  # 无新增下载
    with engine.begin() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM eid_event_dividend "
                              "WHERE ANNOUNCE_DETAIL_ID IN (999201,999202)")).scalar()
    assert n == 2


def test_dividend_pdf_download_backfill(clean_db, tmp_path, monkeypatch):
    """PDF_PATH NULL + UPLOAD_INFO_ID → 下载真 PDF(fitz 现制)→ 校验归档登记 →
    PDF_PATH 回填 document_pdf/<UDID>.pdf → 文本解析 0.05 元/份, 台账 pdf:有。"""
    engine = clean_db
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)  # 合成 PDF 数百字节过不了默认 10KB
    store = RawStore(str(tmp_path))
    _seed(engine, [_brow(999203, 999303)])
    fc = FakeClient(payloads={999303: _make_pdf(DIV_TEXT)})

    stats = dividend_pipeline(engine, fc, store, S, start_date=SD_WIN,
                              end_date=ED_WIN, limit=1)

    assert stats["status"] == "DONE"
    assert stats["announcements"] == 1 and stats["events"] == 1
    assert stats["failed"] == [] and stats["skipped_done"] == 0
    assert fc.pdf_calls == [999303]                            # 单次命中(校验一次过)
    assert (tmp_path / "document_pdf" / "999203.pdf").exists()  # 真实落盘
    with engine.begin() as c:
        p = c.execute(sa.text("SELECT PDF_PATH FROM eid_bulletin "
                              "WHERE UPLOAD_INFO_DETAIL_ID=999203")).scalar()
        row = c.execute(sa.text("SELECT PER_UNIT_AMOUNT, EX_DATE, CONFIDENCE "
                                "FROM eid_event_dividend "
                                "WHERE ANNOUNCE_DETAIL_ID=999203")).mappings().one()
        cat = c.execute(sa.text("SELECT DOMAIN, RAW_PATH, DATA_DATE, BATCH_ID "
                                "FROM eid_raw_fetch_catalog "
                                "WHERE RAW_PATH='document_pdf/999203.pdf'")).mappings().one()
        bat = c.execute(sa.text("SELECT DOMAIN, STATUS FROM eid_crawl_batch "
                                "WHERE DOMAIN='dividend_pipeline'")).mappings().one()
        led = c.execute(sa.text("SELECT STATUS, DETAIL FROM eid_process_log "
                                "WHERE PROCESS_TYPE='dividend_parse' "
                                "AND TARGET_ID='999203'")).mappings().one()
    assert p == "document_pdf/999203.pdf"                      # 回填
    assert float(row["PER_UNIT_AMOUNT"]) == 0.05
    assert row["EX_DATE"] == dt.date(2027, 1, 5) and row["CONFIDENCE"] == "MEDIUM"
    assert cat["DOMAIN"] == "document_pdf" and cat["BATCH_ID"]
    assert cat["DATA_DATE"] == UDATE
    assert bat["STATUS"] == "DONE"
    assert led["STATUS"] == "DONE" and led["DETAIL"] == "events:1 src=PDF pdf:有"


def test_dividend_download_failure_failed_ledger(clean_db, tmp_path):
    """下载抛错(网络层灾难): 该份台账 FAILED + failed 清单, 不落盘不回填;
    好份(在盘 PDF)照常 DONE —— 单份失败不中止整批。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    stored = store.save("document_pdf", "999201.pdf", _make_pdf(DIV_TEXT),
                        meta={"src": "test-seed"})
    _seed(engine, [_brow(999203, 999303),                            # 下载会炸
                   _brow(999201, 999301, pdf_path=stored.rel_path)])  # 在盘 → 正常
    fc = FakeClient(raise_uids={999303})

    stats = dividend_pipeline(engine, fc, store, S, start_date=SD_WIN, end_date=ED_WIN, limit=2)

    assert stats["status"] == "DONE"                           # 单份失败不中止整批
    assert stats["announcements"] == 2 and stats["events"] == 1
    assert [u for u, _ in stats["failed"]] == ["999203"]
    assert "boom download" in stats["failed"][0][1]
    assert not (tmp_path / "document_pdf" / "999203.pdf").exists()  # 不落盘
    with engine.begin() as c:
        led = {r["TARGET_ID"]: r for r in c.execute(t_process_log.select().where(
            t_process_log.c.PROCESS_TYPE == "dividend_parse",
            t_process_log.c.TARGET_ID.in_(TARGETS))).mappings().all()}
        p = c.execute(sa.text("SELECT PDF_PATH FROM eid_bulletin "
                              "WHERE UPLOAD_INFO_DETAIL_ID=999203")).scalar()
        bat = c.execute(sa.text("SELECT STATUS, ERROR_MSG, ROWS_DONE, REQUESTS_DONE "
                                "FROM eid_crawl_batch "
                                "WHERE DOMAIN='dividend_pipeline'")).mappings().one()
    assert led["999203"]["STATUS"] == "FAILED"
    assert "boom download" in led["999203"]["DETAIL"]
    assert led["999201"]["STATUS"] == "DONE"
    assert p is None                                           # 毒份不回填
    assert bat["STATUS"] == "DONE"                             # 批次收尾 DONE+毒份清单
    assert "boom download" in (bat["ERROR_MSG"] or "")
    assert bat["ROWS_DONE"] == 1 and bat["REQUESTS_DONE"] == 2

    # 重跑: DONE 防重复跳过, FAILED 重试(再炸再记) —— 防重复只挡成功件
    stats2 = dividend_pipeline(engine, fc, store, S, start_date=SD_WIN, end_date=ED_WIN, limit=2)
    assert stats2["announcements"] == 2 and stats2["skipped_done"] == 1
    assert stats2["events"] == 0
    assert [u for u, _ in stats2["failed"]] == ["999203"]


def test_dividend_fc130060_money_type(clean_db, tmp_path):
    """FC130060 货币基金收益支付公告: report_codes 可含 FC130060, 行类型为
    货币收益支付(无 PDF 标题规则 LOW 占位)。"""
    engine = clean_db
    store = RawStore(str(tmp_path))
    _seed(engine, [_brow(999202, None, rcode="FC130060",
                         rname="ZZDV01货币基金收益支付公告")])
    fc = FakeClient()

    stats = dividend_pipeline(engine, fc, store, S, start_date=SD_WIN,
                              end_date=ED_WIN, limit=1,
                              report_codes=["FC130050", "FC130060"])

    assert stats["status"] == "DONE"
    assert stats["announcements"] == 1 and stats["events"] == 1
    with engine.begin() as c:
        row = c.execute(sa.text("SELECT DIVIDEND_TYPE, CONFIDENCE FROM eid_event_dividend "
                                "WHERE ANNOUNCE_DETAIL_ID=999202")).mappings().one()
        led = c.execute(sa.text("SELECT STATUS FROM eid_process_log "
                                "WHERE PROCESS_TYPE='dividend_parse' "
                                "AND TARGET_ID='999202'")).mappings().one()
    assert row["DIVIDEND_TYPE"] == "货币收益支付"
    assert row["CONFIDENCE"] == "LOW"
    assert led["STATUS"] == "DONE"
