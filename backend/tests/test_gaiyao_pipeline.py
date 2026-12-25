"""gaiyao_market_pipeline 市场全量概要解析测试: fake client 全链路, dev MySQL。

链路: 扫描 eid_bulletin 近 N 天 FA010070/80 哨兵公告(eid_process_log LEFT JOIN,
仅 DONE 台账防重复, FAILED 下轮重试) → PDF_PATH 已有且在盘直接复用(零下载)/缺失
则 instance_show_pdf_id 单参数下载 fake PDF(fitz 现制, 含概要标准标签文本) →
parse_gaiyao → apply_gaiyao_result(份额费率+家族字段落地) → 台账 DONE;
损坏 PDF(空字节) → 台账 FAILED 后继续下一份(重试友好: 下轮重扫重下)。

哨兵与清理纪律: 基金族 ZZGF02(FUND_ID='ZZFID02'), 公告 UPLOAD_INFO_DETAIL_ID
999420~999424 / UPLOAD_INFO_ID 999520~999524, 份额码 990110~990113(库中先验不
存在, 测试内断言), 前后条件 DELETE(台账按 PROCESS_TYPE='gaiyao_parse' + 哨兵
TARGET_ID); 批次/目录按 RAW_PATH 'gaiyao_market/99942%' 定位 BATCH_ID 删除并
断言 0 残留; RAW 落盘在 tmp_path, 无 HTTP(不触碰真站)。pipeline 扫描传
fund_codes=['ZZGF02'] 定向哨兵族 —— dev 库近 7 天有真站概要公告千余行, 不定向
会把真站公告卷进测试事务写台账。
"""
import datetime as dt

import fitz
import pytest
import sqlalchemy as sa

from funddm.collectors import document_pdf as dpdf
from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import (t_bulletin, t_crawl_batch, t_fund_info,
                              t_process_log, t_raw_fetch, t_shareclass)
from funddm.eid.client import FetchResult
from funddm.pipelines.gaiyao_market import gaiyao_market_pipeline
from funddm.raw_store import RawStore

FC, FID = "ZZGF02", "ZZFID02"
C_D, C_E, C_M, C_F = "990110", "990111", "990112", "990113"  # 哨兵份额码
UDIDS = [999420, 999421, 999422, 999423, 999424]
CODES = [C_D, C_E, C_M, C_F]
TODAY = dt.date.today()
BASE = "https://eid.csrc.gov.cn"
TARGETS = [str(u) for u in UDIDS]


class S:
    base_url = BASE


def _gaiyao_text(cls: str, code: str, manager: str, cdate: str, sales: bool = True) -> str:
    """合成概要文本(真站同构标签)。主份额代码 ZZGF02 非纯 6 数字, 有意令
    MAIN_CODE 解析为 None —— 落地键恒取下属基金代码(6 位哨兵码)。"""
    lines = [f"{cls}基金产品资料概要更新", f"编制日期：{cdate}", "一、产品概况",
             "基金简称", "ZZGF市场测试基金", "基金代码", "ZZGF02",
             "下属基金简称", cls, "下属基金代码", code,
             "基金管理人", "ZZGF市场测试基金管理有限公司", "基金托管人",
             "ZZGF市场测试银行股份有限公司", "基金合同生效日", "2015-01-30",
             "上市交易所", "上海证券交易所", "上市日期", "-",
             "基金类型", "债券型", "交易币种", "人民币",
             "运作方式", "普通开放式", "开放频率", "每个开放日",
             "基金经理", manager, "开始担任本基金", "基金经理的日期 2016-02-01",
             "证券从业日期", "2008-03-01", "二、基金投资与净值表现",
             "(一) 投资目标与投资策略", "投资目标", "本基金追求长期稳健回报。",
             "投资范围", "境内债券及货币市场工具等。", "主要投资策略",
             "久期配置与类属配置相结合。", "业绩比较基准", "中债-市场测试基准指数",
             "风险收益特征", "本基金为债券型基金,预期风险低于股票型基金。",
             "三、投资本基金涉及的费用", "（二） 基金运作相关费用",
             "管理费", "年费率0.50%", "托管费", "年费率0.10%"]
    if sales:
        lines += ["销售服务费", "年费率0.20%"]
    return "\n".join(lines)


_PDF_TEXT = {
    999520: _gaiyao_text("ZZGF市场测试D", C_D, "张三", "2026年12月10日"),
    999521: _gaiyao_text("ZZGF市场测试E", C_E, "李四", "2026年12月5日"),
    999522: _gaiyao_text("ZZGF市场测试基金", C_M, "张三", "2026年12月15日", sales=False),
    999523: _gaiyao_text("ZZGF市场测试F", C_F, "王五", "2026年12月1日"),
}


def _make_pdf(text: str) -> bytes:
    """fitz 现制概要 PDF(逐行插入, fontsize=7 保整句落页内)。"""
    doc = fitz.open()
    page = doc.new_page()
    for i, line in enumerate(text.splitlines()):
        page.insert_text((40, 72 + 12 * i), line, fontname="china-s", fontsize=7)
    data = doc.tobytes()
    doc.close()
    return data


class FakeClient:
    """EidClient.get 契约模拟(instance_show_pdf_id 单参数下载)。
    bad_uids 中的码回空字节(损坏 PDF); pdf_calls 记每次 instanceid。"""

    def __init__(self, bad_uids=()):
        self.pdf_calls: list[int] = []
        self.bad_uids = set(bad_uids)

    def get(self, path, params=None):
        uid = int(params["instanceid"])
        self.pdf_calls.append(uid)
        if uid in self.bad_uids:
            return FetchResult(b"", 200, "application/pdf", BASE + path)
        return FetchResult(_make_pdf(_PDF_TEXT[uid]), 200, "application/pdf", BASE + path)


def _brow(udid, uid, cls_label, pdf_path=None, udate=None):
    rname = (f"ZZGF市场测试基金（{cls_label}）基金产品资料概要更新" if cls_label
             else "ZZGF市场测试基金基金产品资料概要更新")
    return {"UPLOAD_INFO_DETAIL_ID": udid, "UPLOAD_INFO_ID": uid,
            "XBRL_INSTANCE_ID": None, "FUND_ID": FID, "FUND_CODE": FC,
            "FUND_SHORT_NAME": "ZZGF市场测试基金", "ORGAN_NAME": "ZZGF市场测试机构",
            "REPORT_CODE": "FA010080", "REPORT_NAME": rname, "REPORT_DESC": None,
            "REPORT_YEAR": "2026", "UPLOAD_DATE": udate or TODAY,
            "REPORT_SEND_DATE": udate or TODAY, "TABLE_NAME": "PDF",
            "CORRECTIONS_NUM": 0, "PDF_PATH": pdf_path, "XBRL_PATH": None,
            "FETCH_ID": None}


ROWS_MAIN = [_brow(999420, 999520, "ZZGF市场测试D"),
             _brow(999421, 999521, "ZZGF市场测试E"),
             _brow(999422, 999522, None)]  # 无类后缀 = 主份额概要


def _seed(engine, rows, shareclass_d=False):
    with engine.begin() as c:
        insert_rows(c, t_bulletin, rows, ["PDF_PATH"])
        if shareclass_d:  # D 类既有行: 验 ODKU 只补不洗(INCEPTION/CLASS_CODE 恒不动)
            insert_rows(c, t_shareclass, [
                {"CODE": C_D, "EID_FUND_ID": FID, "CLASS_CODE": "2030-8888",
                 "NAME": "旧份额名", "SHARE_SEQ": "D",
                 "INCEPTION_DATE": dt.date(2018, 5, 20),
                 "MGMT_FEE_RATE": 0.30, "SALES_FEE_RATE": 0.40}],
                ["NAME", "SHARE_SEQ", "MGMT_FEE_RATE", "SALES_FEE_RATE"])


def _wipe(engine):
    """哨兵条件清理(前后各一次); 批次/目录按 RAW_PATH 哨兵前缀定位。"""
    with engine.begin() as c:
        bids = [r[0] for r in c.execute(sa.text(
            "SELECT DISTINCT BATCH_ID FROM eid_raw_fetch_catalog "
            "WHERE RAW_PATH LIKE :pat"), {"pat": "gaiyao_market/99942%"})]
        c.execute(t_bulletin.delete().where(sa.or_(
            t_bulletin.c.FUND_CODE == FC,
            t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_(UDIDS))))
        c.execute(t_process_log.delete().where(
            t_process_log.c.PROCESS_TYPE == "gaiyao_parse",
            t_process_log.c.TARGET_ID.in_(TARGETS)))
        c.execute(t_shareclass.delete().where(t_shareclass.c.CODE.in_(CODES)))
        c.execute(t_fund_info.delete().where(sa.or_(
            t_fund_info.c.EID_FUND_ID == FID, t_fund_info.c.FUND_CODE == FC)))
        if bids:
            c.execute(t_raw_fetch.delete().where(t_raw_fetch.c.BATCH_ID.in_(bids)))
            c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.BATCH_ID.in_(bids)))


def _residual(engine) -> int:
    """残留哨兵行数(公告/家族按基金码, 份额按码, 台账按哨兵 TARGET_ID,
    目录按 RAW_PATH 哨兵前缀, 市场批次按哨兵 RAW_PATH 关联的 BATCH_ID ——
    不按 DOMAIN 全域计数: 与真站概要补跑批次共存, 哨兵化治理 2026-12-25)。"""
    with engine.begin() as c:
        return sum(
            c.execute(sa.text(q), {"fc": FC, "pat": "gaiyao_market/99942%"}).scalar()
            for q in (
                "SELECT COUNT(*) FROM eid_bulletin WHERE FUND_CODE=:fc",
                "SELECT COUNT(*) FROM eid_fund_info WHERE FUND_CODE=:fc",
                "SELECT COUNT(*) FROM eid_raw_fetch_catalog WHERE RAW_PATH LIKE :pat",
                "SELECT COUNT(*) FROM eid_crawl_batch WHERE DOMAIN='gaiyao_market' "
                "AND BATCH_ID IN (SELECT BATCH_ID FROM eid_raw_fetch_catalog "
                "WHERE RAW_PATH LIKE :pat)")
        ) + c.execute(sa.text(
            "SELECT COUNT(*) FROM eid_process_log WHERE PROCESS_TYPE='gaiyao_parse' "
            "AND TARGET_ID IN :ts").bindparams(sa.bindparam("ts", expanding=True)),
            {"ts": TARGETS}).scalar()


@pytest.fixture
def clean_db():
    engine = get_engine()
    _wipe(engine)
    with engine.begin() as c:  # 哨兵份额码先验不存在(6 位数字码必须无撞库风险)
        n = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_shareclass_info "
                              "WHERE CODE IN :cs").bindparams(
            sa.bindparam("cs", expanding=True)), {"cs": CODES}).scalar()
    assert n == 0, "哨兵份额码与真站既有行相撞, 换码再测"
    yield engine
    _wipe(engine)
    assert _residual(engine) == 0  # 0 残留断言
    with engine.begin() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_shareclass_info "
                              "WHERE CODE IN :cs").bindparams(
            sa.bindparam("cs", expanding=True)), {"cs": CODES}).scalar()
    assert n == 0


def test_market_flow_ledger_and_rerun(clean_db, tmp_path, monkeypatch):
    """全链路: 扫描→下载→解析→落地→台账 DONE; 重跑 skipped_done=3 防重复(零下载)。"""
    engine = clean_db
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)  # 合成 PDF 数百字节过不了默认 10KB
    _seed(engine, ROWS_MAIN, shareclass_d=True)
    fc = FakeClient()
    store = RawStore(str(tmp_path))

    stats = gaiyao_market_pipeline(engine, fc, store, S, days=7, fund_codes=[FC])

    assert stats["status"] == "DONE"
    assert stats["announcements"] == 3
    assert stats["parsed"] == 3 and stats["failed"] == [] and stats["skipped_done"] == 0
    assert sorted(fc.pdf_calls) == [999520, 999521, 999522]

    # 台账: 3 行 DONE, DETAIL=落地份额码
    with engine.begin() as c:
        led = {r["TARGET_ID"]: r for r in c.execute(t_process_log.select().where(
            t_process_log.c.PROCESS_TYPE == "gaiyao_parse",
            t_process_log.c.TARGET_ID.in_(TARGETS[:3]))).mappings().all()}
    assert set(led) == {"999420", "999421", "999422"}
    assert all(r["STATUS"] == "DONE" for r in led.values())
    assert led["999422"]["DETAIL"] == f"code={C_M}"

    # RAW 归档 + 公告 PDF_PATH 回填
    for udid in UDIDS[:3]:
        assert (tmp_path / "gaiyao_market" / f"{udid}.pdf").exists()
    with engine.begin() as c:
        paths = {r[0]: r[1] for r in c.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID, PDF_PATH FROM eid_bulletin "
            "WHERE UPLOAD_INFO_DETAIL_ID IN :i").bindparams(
            sa.bindparam("i", expanding=True)), {"i": UDIDS[:3]})}
        sc = {r["CODE"]: r for r in c.execute(t_shareclass.select().where(
            t_shareclass.c.CODE.in_(CODES))).mappings().all()}
        info = c.execute(t_fund_info.select().where(
            t_fund_info.c.FUND_CODE == FC)).mappings().one()
    assert paths[999420] == "gaiyao_market/999420.pdf"
    assert paths[999421] == "gaiyao_market/999421.pdf"
    assert paths[999422] == "gaiyao_market/999422.pdf"

    # shareclass: D 既有行只补不洗(INCEPTION/CLASS_CODE 恒不动), E/主份额新建
    d, e, m = sc[C_D], sc[C_E], sc[C_M]
    assert (d["NAME"], d["SHARE_SEQ"]) == ("ZZGF市场测试D", "D")
    assert float(d["MGMT_FEE_RATE"]) == 0.50 and float(d["CUSTODY_FEE_RATE"]) == 0.10
    assert float(d["SALES_FEE_RATE"]) == 0.20
    assert d["CLASS_CODE"] == "2030-8888"                     # 恒不触碰
    assert d["INCEPTION_DATE"] == dt.date(2018, 5, 20)        # 恒不触碰
    assert d["EID_FUND_ID"] == FID
    assert d["EXCHANGE"] == "SSE"                             # 上市交易所落地(563130 规则)
    assert (e["NAME"], e["SHARE_SEQ"], e["CLASS_CODE"]) == ("ZZGF市场测试E", "E", "-")
    assert float(e["MGMT_FEE_RATE"]) == 0.50 and float(e["SALES_FEE_RATE"]) == 0.20
    assert (m["NAME"], m["SHARE_SEQ"]) == ("ZZGF市场测试基金", None)  # 主份额无类后缀
    assert m["SALES_FEE_RATE"] is None                        # 主份额概要无销售服务费行

    # fund_info: 家族行自动建(EID_FUND_ID=公告 FUND_ID); 同族字段同值;
    # GAIYAO_DATE last-write-wins(扫描 DESC → 窗口内最旧一份 999420/D 最后写)
    assert info["EID_FUND_ID"] == FID
    assert info["MANAGER_NAME"] == "张三"
    assert info["BENCHMARK"] == "中债-市场测试基准指数"
    assert info["INVESTMENT_SCOPE"] == "境内债券及货币市场工具等。"
    assert info["OPERATION_MODE"] == "普通开放式" and info["CURRENCY"] == "人民币"
    assert info["GAIYAO_DATE"] == dt.date(2026, 12, 10)
    assert info["FOUND_DATE"] == dt.date(2015, 1, 30)         # 概要合同生效日建行带入
    # 家族字段落地(2026-12-25 扩展: 概要披露的字段都应入 fund_info)
    assert info["SHORT_NAME"] == "ZZGF市场测试基金"
    assert info["ORGAN_NAME"] == "ZZGF市场测试基金管理有限公司"
    assert info["CUSTODIAN_NAME"] == "ZZGF市场测试银行股份有限公司"
    assert info["FUND_TYPE_NAME"] == "债券型"

    # 重跑: 台账防重复 —— 公告仍在窗口(announcements=3)但全部 skipped, 零下载零重解析
    stats2 = gaiyao_market_pipeline(engine, fc, store, S, days=7, fund_codes=[FC])
    assert stats2["status"] == "DONE"
    assert stats2["announcements"] == 3 and stats2["skipped_done"] == 3
    assert stats2["parsed"] == 0 and stats2["failed"] == []
    assert sorted(fc.pdf_calls) == [999520, 999521, 999522]   # 无新增下载
    with engine.begin() as c:
        n_led = c.execute(sa.text(
            "SELECT COUNT(*) FROM eid_process_log WHERE PROCESS_TYPE='gaiyao_parse' "
            "AND TARGET_ID IN :ts").bindparams(
            sa.bindparam("ts", expanding=True)), {"ts": TARGETS}).scalar()
    assert n_led == 3                                          # 台账行数不翻倍


def test_market_corrupt_pdf_failed_ledger(clean_db, tmp_path, monkeypatch):
    """损坏 PDF(空字节): 该份台账 FAILED + failed 清单, 好份正常 DONE;
    FAILED 下轮重试(重扫重下), DONE 防重复。"""
    engine = clean_db
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)
    rows = [_brow(999423, 999523, "ZZGF市场测试F"),
            _brow(999424, 999524, "ZZGF市场测试G")]  # 999524 → FakeClient 回空字节
    _seed(engine, rows)
    fc = FakeClient(bad_uids={999524})
    store = RawStore(str(tmp_path))

    stats = gaiyao_market_pipeline(engine, fc, store, S, days=7, fund_codes=[FC])

    assert stats["status"] == "DONE"                          # 单份失败不中止整批
    assert stats["announcements"] == 2
    assert stats["parsed"] == 1
    assert [u for u, _ in stats["failed"]] == ["999424"]
    assert "bad pdf" in stats["failed"][0][1]
    with engine.begin() as c:
        led = {r["TARGET_ID"]: r["STATUS"] for r in c.execute(t_process_log.select()).mappings()
               if r["PROCESS_TYPE"] == "gaiyao_parse" and r["TARGET_ID"] in TARGETS}
    assert led == {"999423": "DONE", "999424": "FAILED"}
    assert (tmp_path / "gaiyao_market" / "999423.pdf").exists()
    assert not (tmp_path / "gaiyao_market" / "999424.pdf").exists()  # 损坏件不归档
    assert fc.pdf_calls.count(999524) == 2                    # 校验失败重下 1 次

    # 重跑: DONE 跳过, FAILED 重试(再下载再失败) —— 防重复只挡成功件
    stats2 = gaiyao_market_pipeline(engine, fc, store, S, days=7, fund_codes=[FC])
    assert stats2["announcements"] == 2 and stats2["skipped_done"] == 1
    assert stats2["parsed"] == 0
    assert [u for u, _ in stats2["failed"]] == ["999424"]
    # 扫描序 UDID DESC: 999424 先处理(两次尝试), 999423 仅首轮下载一次
    assert fc.pdf_calls == [999524, 999524, 999523, 999524, 999524]


def test_market_reuses_existing_pdf(clean_db, tmp_path, monkeypatch):
    """PDF_PATH 已有且文件在盘 → 直接读取解析(零下载); PATH 悬空(文件缺失) →
    回退下载。"""
    engine = clean_db
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)
    store = RawStore(str(tmp_path))
    stored = store.save("gaiyao_market", "999422.pdf", _make_pdf(_PDF_TEXT[999522]),
                        meta={"src": "test-seed"})
    rows = [_brow(999422, 999522, None, pdf_path=stored.rel_path),   # 在盘 → 复用
            _brow(999421, 999521, "ZZGF市场测试E",
                  pdf_path="gaiyao_market/ghost.pdf")]               # 悬空 → 下载
    _seed(engine, rows)
    fc = FakeClient()

    stats = gaiyao_market_pipeline(engine, fc, store, S, days=7, fund_codes=[FC])

    assert stats["status"] == "DONE"
    assert stats["announcements"] == 2
    assert stats["parsed"] == 2 and stats["failed"] == []
    assert fc.pdf_calls == [999521]                            # 仅悬空件触发下载
    with engine.begin() as c:
        n_m = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_shareclass_info "
                                "WHERE CODE=:c"), {"c": C_M}).scalar()
        n_e = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_shareclass_info "
                                "WHERE CODE=:c"), {"c": C_E}).scalar()
    assert (n_m, n_e) == (1, 1)                                # 复用件照常解析落地
