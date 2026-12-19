"""gaiyao_refresh 流程测试: fake client 全链路(索引→分组→下载→解析→落地), dev MySQL。

链路: BulletinIndexCollector 逐月×双码索引(fake 仅在 reportType∈{FA010070,FA010080}
且 aoData fundCode=='ZZGF01' 时回 4 行合成概要公告 —— 反向证明 fund_code 随请求发出)
→ 按标题括注分组每类取最新(D 类两份取 06-01 那份, 陈旧 05-01 那份不下载;
标题无括注的主份额概要归组键 fund_code) → instance_show_pdf_id.do 单参数下载
fake PDF(fitz 现制, 含概要标准标签文本) → parse_gaiyao → shareclass/fund_info
ODKU 落地。

哨兵与清理纪律: 基金族 ZZGF01(FUND_ID='ZZFID01'), 公告 UPLOAD_INFO_DETAIL_ID
999410~999413 / UPLOAD_INFO_ID 999510~999513, 份额码 990100/990101/990102/990103
(库中先验不存在, 测试内断言), 前后按上述键条件 DELETE, 批次/目录按
SCOPE_JSON LIKE '%ZZGF01%' 定位 BATCH_ID 删除并断言 0 残留; RAW 落盘在
tmp_path, 不触碰仓库与真站数据。
"""
import datetime as dt
import json

import fitz
import pytest
import sqlalchemy as sa

from funddm.collectors import document_pdf as dpdf
from funddm.collectors.gaiyao import gaiyao_refresh, month_slices
from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import t_bulletin, t_crawl_batch, t_fund_info, t_raw_fetch, t_shareclass
from funddm.eid.client import FetchResult
from funddm.eid.endpoints import ENDPOINTS
from funddm.raw_store import RawStore

FC, FID = "ZZGF01", "ZZFID01"
C_M, C_D, C_E, C_Z = "990100", "990101", "990102", "990103"  # 主份额/D/E 哨兵码 + 守护行
UDIDS = [999410, 999411, 999412, 999413]
UIDS = [999510, 999511, 999512, 999513]
CODES = [C_M, C_D, C_E, C_Z]
BASE = "https://eid.csrc.gov.cn"


class S:
    page_size_bulletin = 200
    base_url = BASE


def _brow(udid, uid, cls_label, udate):
    return {"uploadInfoDetailId": udid, "uploadInfoId": uid, "idStr": None,
            "fundId": FID, "fundCode": FC, "fundShortName": "ZZGF测试基金",
            "organName": "ZZGF测试机构", "reportCode": "FA010080",
            "reportName": f"ZZGF测试基金（{cls_label}）基金产品资料概要更新",
            "reportDespNew": None, "reportDesp": None, "reportYear": "2026",
            "uploadDate": udate, "reportSendDate": udate, "tableName": "PDF",
            "correctionsNum": 0}


ROWS = [
    _brow(999410, 999510, "ZZGF测试D", "2026-05-01"),  # D 类陈旧一份 → 不下载
    _brow(999411, 999511, "ZZGF测试D", "2026-06-01"),  # D 类最新一份 → 下载
    _brow(999412, 999512, "ZZGF测试E", "2026-04-01"),  # E 类唯一一份 → 下载
    # 主份额概要: 标题无（X）类后缀 → 归组键 fund_code(主份额), 单独下载落地
    {"uploadInfoDetailId": 999413, "uploadInfoId": 999513, "idStr": None,
     "fundId": FID, "fundCode": FC, "fundShortName": "ZZGF测试基金",
     "organName": "ZZGF测试机构", "reportCode": "FA010080",
     "reportName": "ZZGF测试基金基金产品资料概要更新",
     "reportDespNew": None, "reportDesp": None, "reportYear": "2026",
     "uploadDate": "2026-07-01", "reportSendDate": "2026-07-01",
     "tableName": "PDF", "correctionsNum": 0},
]


def _gaiyao_text(cls: str, code: str, manager: str, cdate: str,
                 sales: bool, allin: bool) -> str:
    """合成概要文本(真站同构标签, 逐行落 PDF)。主份额代码 ZZGF01 非纯 6 数字,
    有意令 MAIN_CODE 解析为 None —— 落地键恒取下属基金代码(6 位哨兵码)。"""
    lines = [f"{cls}基金产品资料概要更新", f"编制日期：{cdate}", "一、产品概况",
             "基金简称", "ZZGF测试基金", "基金代码", "ZZGF01",
             "下属基金简称", cls, "下属基金代码", code,
             "基金管理人", "ZZGF测试基金管理有限公司", "基金托管人",
             "ZZGF测试银行股份有限公司", "基金合同生效日", "2015-01-30",
             "基金类型", "债券型", "交易币种", "人民币",
             "运作方式", "普通开放式", "开放频率", "每个开放日",
             "基金经理", manager, "开始担任本基金", "基金经理的日期 2016-02-01",
             "证券从业日期", "2008-03-01", "二、基金投资与净值表现",
             "(一) 投资目标与投资策略", "投资目标", "本基金追求长期稳健回报。",
             "投资范围", "境内债券及货币市场工具等。", "主要投资策略",
             "久期配置与类属配置相结合。", "业绩比较基准", "中债-测试业绩基准指数",
             "风险收益特征", "本基金为债券型基金,预期风险低于股票型基金。",
             "三、投资本基金涉及的费用", "（二） 基金运作相关费用",
             "管理费", "年费率0.50%", "托管费", "年费率0.10%"]
    if sales:
        lines += ["销售服务费", "年费率0.20%"]
    if allin:
        lines += ["（三） 基金运作综合费用测算", "基金运作综合费率（年化）", "0.80%"]
    return "\n".join(lines)


_PDF_TEXT = {
    999513: _gaiyao_text("ZZGF测试基金", C_M, "张三", "2026年7月1日", False, True),
    999511: _gaiyao_text("ZZGF测试基金D", C_D, "张三", "2026年6月20日", True, True),
    999512: _gaiyao_text("ZZGF测试基金E", C_E, "李四", "2026年4月10日", False, False),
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
    """EidClient 契约模拟: get_json(公告搜索, 带 fundCode 定向门禁) + get(PDF 下载)。
    pdf_calls 记每次 instanceid; search_fundcodes 记每次 aoData fundCode。"""

    def __init__(self):
        self.calls, self.pdf_calls, self.search_fundcodes = [], [], []
        self._last_result = None

    def get_json(self, path, params=None):
        self.calls.append(BASE + path)
        ao = json.loads(params["aoData"])
        fcv = next(x["value"] for x in ao if x["name"] == "fundCode")
        rt = next(x["value"] for x in ao if x["name"] == "reportType")
        start = int(next(x["value"] for x in ao if x["name"] == "iDisplayStart"))
        self.search_fundcodes.append(fcv)
        body = {"iTotalDisplayRecords": len(ROWS), "aaData": ROWS} \
            if (rt in ("FA010070", "FA010080") and fcv == FC and start == 0) \
            else {"iTotalDisplayRecords": 0, "aaData": []}
        self._last_result = FetchResult(
            json.dumps(body, ensure_ascii=False).encode("utf-8"),
            200, "application/json;charset=UTF-8", BASE + path)
        return body

    def get(self, path, params=None):
        self.calls.append(BASE + path)
        uid = int(params["instanceid"])
        self.pdf_calls.append(uid)
        data = _make_pdf(_PDF_TEXT[uid]) if uid in _PDF_TEXT else b"not a pdf"
        return FetchResult(data, 200, "application/pdf", BASE + path)


def _seed(engine):
    """哨兵行预置: D 类份额既有行(验只补不洗/INCEPTION 恒不动) + Z 行(无文档守护)
    + 家族 fund_info 骨架行。"""
    with engine.begin() as c:
        insert_rows(c, t_shareclass, [
            {"CODE": C_D, "EID_FUND_ID": FID, "CLASS_CODE": "2030-9999",
             "NAME": "旧份额名", "SHARE_SEQ": "D", "INCEPTION_DATE": dt.date(2019, 6, 30),
             "MGMT_FEE_RATE": 0.30, "SALES_FEE_RATE": 0.40},
            {"CODE": C_Z, "EID_FUND_ID": FID, "CLASS_CODE": "-", "NAME": "守护行",
             "SALES_FEE_RATE": 0.33},
        ], ["NAME", "SHARE_SEQ", "MGMT_FEE_RATE", "SALES_FEE_RATE"])
        insert_rows(c, t_fund_info, [
            {"EID_FUND_ID": FID, "FUND_CODE": FC, "SHORT_NAME": "ZZGF测试基金",
             "FOUND_DATE": dt.date(2015, 1, 30)},
        ], ["SHORT_NAME", "FOUND_DATE"])


def _wipe(engine):
    """哨兵条件清理(前后各一次); 批次/目录按 SCOPE 内哨兵基金码定位。"""
    with engine.begin() as c:
        ids = [r[0] for r in c.execute(sa.text(
            "SELECT BATCH_ID FROM eid_crawl_batch WHERE SCOPE_JSON LIKE :pat"),
            {"pat": f"%{FC}%"})]
        c.execute(t_bulletin.delete().where(t_bulletin.c.FUND_CODE == FC))
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_(UDIDS)))
        c.execute(t_shareclass.delete().where(t_shareclass.c.CODE.in_(CODES)))
        c.execute(t_fund_info.delete().where(t_fund_info.c.EID_FUND_ID == FID))
        if ids:
            c.execute(t_raw_fetch.delete().where(t_raw_fetch.c.BATCH_ID.in_(ids)))
            c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.BATCH_ID.in_(ids)))


def _residual(engine) -> int:
    """残留哨兵行数(公告/批次按基金码, 目录按 RAW_PATH/PARAM_JSON 内基金码)。"""
    with engine.begin() as c:
        return sum(
            c.execute(sa.text(q), {"fc": FC, "pat": f"%{FC}%"}).scalar() for q in (
                "SELECT COUNT(*) FROM eid_bulletin WHERE FUND_CODE=:fc",
                "SELECT COUNT(*) FROM eid_crawl_batch WHERE SCOPE_JSON LIKE :pat",
                "SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                "WHERE RAW_PATH LIKE :pat OR PARAM_JSON LIKE :pat"))


@pytest.fixture
def clean_db():
    engine = get_engine()
    _wipe(engine)
    with engine.begin() as c:  # 哨兵码先验不存在(6 位数字码必须无撞库风险)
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


def test_month_slices():
    """月度切片: 单月/跨年边界/末日收口。"""
    assert month_slices("2025-06-01", "2025-06-30") == [("2025-06-01", "2025-06-30")]
    assert month_slices("2025-06-01", "2025-06-01") == [("2025-06-01", "2025-06-01")]
    assert month_slices("2025-11-15", "2026-02-03") == [
        ("2025-11-15", "2025-11-30"), ("2025-12-01", "2025-12-31"),
        ("2026-01-01", "2026-01-31"), ("2026-02-01", "2026-02-03")]


def test_gaiyao_refresh_flow(clean_db, tmp_path, monkeypatch):
    """全链路: 索引(fundCode 随请求)→每类最新(陈旧不下载)→下载登记→解析落地
    (只补不洗: INCEPTION_DATE/CLASS_CODE 恒不动; 家族字段取编制日期最新一份)。"""
    engine = clean_db
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)  # 合成 PDF 数百字节过不了默认 10KB
    _seed(engine)
    fc = FakeClient()
    store = RawStore(str(tmp_path))

    stats = gaiyao_refresh(engine, fc, store, S, fund_code=FC,
                           start_date="2026-04-01", end_date="2026-06-30")

    # 1) stats: 4~6 月 3 切片×2 码=6 次索引请求; 3 类(含无后缀主份额)各取最新 → 3 份 PDF
    assert stats == {"status": "DONE", "funds": 1, "classes": 3, "pdfs": 3,
                     "error": None}
    assert len(fc.search_fundcodes) == 6 and set(fc.search_fundcodes) == {FC}
    assert sorted(fc.pdf_calls) == [999511, 999512, 999513]  # 陈旧 D(999510) 不下载

    # 2) RAW + 目录 + 公告回填(目录/批次锚定哨兵批次号, 真站 gaiyao 行不受干扰)
    for uid in (999511, 999512, 999513):
        assert (tmp_path / "gaiyao" / FC / f"{uid}.pdf").exists()
    with engine.begin() as c:
        batch_id = c.execute(sa.text("SELECT BATCH_ID FROM eid_crawl_batch "
                                     "WHERE DOMAIN='gaiyao' AND SCOPE_JSON LIKE :pat"),
                             {"pat": f"%{FC}%"}).scalar()
        cat = c.execute(sa.text("SELECT PARAM_JSON, DATA_DATE, DOMAIN, RAW_PATH "
                                "FROM eid_raw_fetch_catalog WHERE BATCH_ID=:b "
                                "ORDER BY DATA_DATE"), {"b": batch_id}).mappings().all()
        paths = {r[0]: r[1] for r in c.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID, PDF_PATH FROM eid_bulletin "
            "WHERE UPLOAD_INFO_DETAIL_ID IN :i").bindparams(
            sa.bindparam("i", expanding=True)), {"i": UDIDS})}
        batch = c.execute(sa.text("SELECT STATUS FROM eid_crawl_batch "
                                  "WHERE BATCH_ID=:b"), {"b": batch_id}).mappings().one()
    assert [r["DATA_DATE"].isoformat() for r in cat] == ["2026-04-01", "2026-06-01",
                                                         "2026-07-01"]
    assert [r["RAW_PATH"] for r in cat] == [f"gaiyao/{FC}/999512.pdf",
                                            f"gaiyao/{FC}/999511.pdf",
                                            f"gaiyao/{FC}/999513.pdf"]
    assert all(str(uid) in r["PARAM_JSON"]
               for r, uid in zip(cat, (999512, 999511, 999513)))
    assert paths[999411] == f"gaiyao/{FC}/999511.pdf"      # 最新 D 已回填
    assert paths[999412] == f"gaiyao/{FC}/999512.pdf"
    assert paths[999413] == f"gaiyao/{FC}/999513.pdf"      # 主份额概要已回填
    assert paths[999410] is None                            # 陈旧 D 不动
    assert batch["STATUS"] == "DONE"

    # 3) shareclass: D 类只补不洗(既有 CLASS_CODE/INCEPTION_DATE 恒不动), E/主份额新建
    with engine.begin() as c:
        rows = {r["CODE"]: r for r in c.execute(t_shareclass.select().where(
            t_shareclass.c.CODE.in_(CODES))).mappings().all()}
    m, d, e, z = rows[C_M], rows[C_D], rows[C_E], rows[C_Z]
    assert (m["NAME"], m["SHARE_SEQ"]) == ("ZZGF测试基金", None)  # 主份额无类后缀
    assert float(m["MGMT_FEE_RATE"]) == 0.50 and float(m["CUSTODY_FEE_RATE"]) == 0.10
    assert m["SALES_FEE_RATE"] is None                      # 主份额概要无销售服务费行
    assert m["CLASS_CODE"] == "-" and m["INCEPTION_DATE"] is None
    assert m["EID_FUND_ID"] == FID
    assert (d["NAME"], d["SHARE_SEQ"]) == ("ZZGF测试基金D", "D")
    assert float(d["MGMT_FEE_RATE"]) == 0.50 and float(d["CUSTODY_FEE_RATE"]) == 0.10
    assert float(d["SALES_FEE_RATE"]) == 0.20
    assert d["CLASS_CODE"] == "2030-9999"                   # 恒不触碰
    assert d["INCEPTION_DATE"] == dt.date(2019, 6, 30)      # 恒不触碰
    assert d["EID_FUND_ID"] == FID
    assert (e["NAME"], e["SHARE_SEQ"], e["CLASS_CODE"]) == ("ZZGF测试基金E", "E", "-")
    assert float(e["MGMT_FEE_RATE"]) == 0.50 and e["SALES_FEE_RATE"] is None  # E 无销售服务费行
    assert e["INCEPTION_DATE"] is None and e["EID_FUND_ID"] == FID  # 新行: 公告 FUND_ID
    assert z["NAME"] == "守护行" and float(z["SALES_FEE_RATE"]) == 0.33  # 无文档类不触碰

    # 4) fund_info: 家族行取编制日期最新一份(D 2026-06-20, 非 E/李四)
    with engine.begin() as c:
        info = c.execute(t_fund_info.select().where(
            t_fund_info.c.FUND_CODE == FC)).mappings().one()
    assert info["MANAGER_NAME"] == "张三"
    assert info["BENCHMARK"] == "中债-测试业绩基准指数"
    assert info["INVESTMENT_OBJECTIVE"] == "本基金追求长期稳健回报。"
    assert info["INVESTMENT_SCOPE"] == "境内债券及货币市场工具等。"
    assert info["INVESTMENT_STRATEGY"] == "久期配置与类属配置相结合。"
    assert info["RISK_PROFILE"].startswith("本基金为债券型基金")
    assert info["OPERATION_MODE"] == "普通开放式"
    assert info["OPEN_FREQ"] == "每个开放日"
    assert info["CURRENCY"] == "人民币"
    assert info["GAIYAO_DATE"] == dt.date(2026, 7, 1)  # 主份额概要编制日期最新 → 家族字段取它
    assert info["FOUND_DATE"] == dt.date(2015, 1, 30)       # 已有成立日不覆盖


def test_gaiyao_refresh_rerun_idempotent(clean_db, tmp_path, monkeypatch):
    """重跑幂等: 同 scope 批次复用, 目录 ODKU 不增行, 落地值稳定。"""
    engine = clean_db
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)
    _seed(engine)
    fc = FakeClient()
    store = RawStore(str(tmp_path))
    assert gaiyao_refresh(engine, fc, store, S, fund_code=FC,
                          start_date="2026-04-01", end_date="2026-06-30")["status"] == "DONE"
    stats = gaiyao_refresh(engine, fc, store, S, fund_code=FC,
                           start_date="2026-04-01", end_date="2026-06-30")
    assert stats == {"status": "DONE", "funds": 1, "classes": 3, "pdfs": 3, "error": None}
    with engine.begin() as c:
        n_cat = c.execute(sa.text("SELECT COUNT(*) FROM eid_raw_fetch_catalog r "
                                  "JOIN eid_crawl_batch b USING (BATCH_ID) "
                                  "WHERE r.DOMAIN='gaiyao' AND b.SCOPE_JSON LIKE :pat"),
                          {"pat": f"%{FC}%"}).scalar()
        n_bat = c.execute(sa.text("SELECT COUNT(*) FROM eid_crawl_batch "
                                  "WHERE SCOPE_JSON LIKE :pat"),
                          {"pat": f"%{FC}%"}).scalar()
        n_row = c.execute(sa.text("SELECT COUNT(*) FROM eid_fund_shareclass_info "
                                  "WHERE CODE IN :cs").bindparams(
            sa.bindparam("cs", expanding=True)), {"cs": [C_M, C_D, C_E]}).scalar()
    assert (n_cat, n_bat, n_row) == (3, 4, 3)  # 目录 3 行不翻倍; 批次 4=3索引切片+1概要域
