"""PDF/XBRL backlog 归档采集测试: fake client 注入, 无 HTTP, 走 dev 库。

覆盖四块验收:
- validate_pdf 三重校验(魔数/最小体积/fitz 可开且页数>0)。fitz 生成的空白 PDF
  仅 ~500 字节, 默认阈值 10KB 必拒之 —— 故阈值提为模块常量 _MIN_BYTES,
  测试 monkeypatch 到 100 后"魔数+页数"分支才可测。
- pdf/xbrl_backlog 全链路: 下载→校验→RawStore 归档→catalog 登记(每文件一行)
  →eid_bulletin 路径回填→批次 DONE。fake 载荷 518B/1547B, monkeypatch 阈值后
  均单次命中。
- 坏载荷: 校验失败重下 1 次后放弃(log.error), 不归档/不登记/不回填,
  PDF_PATH 保持 NULL; 批次仍正常收尾 DONE(毒行台账入 ERROR_MSG, 见混合行测试)。
- 混合行: 好行归档登记回填 + 毒行留痕同批共存 → done==1, 毒行 ERROR_MSG 含
  "invalid docs skipped", 计数 ROWS_DONE=成功数 / REQUESTS_DONE=扫描行数。
- 定向过滤: report_codes 传事件类代码时扫描只命中目标类型行, 非目标行
  (PDF_PATH 仍 NULL)不被触碰;fund_codes 传基金代码同款(FUND_CODE IN),
  与 report_codes 叠加为 AND 交集。
- order_desc: ORDER BY ID DESC 时扫描自最新行起, 申赎状态类公告(FC190系)
  按此下载保证部分下载时每只基金的最新状态先入库(下载序反转)。

隔离纪律(dev 库有真站积压行, ORDER BY ID 排在 fake 行之前):
- fake 行 REPORT_CODE 一律用 ZZTESTxx 哨兵码(真站码表无 Z 前缀), pdf_backlog
  调用一律传 report_codes=[哨兵] —— 无论真站积压多少行, 扫描只命中 fake 行。
- xbrl_backlog 暂无过滤参数, 依赖真站行 XBRL_INSTANCE_ID 为空的现状(2026-12);
  若将来真站出现 XBRL 行, 该测试需先加同款过滤参数。
清理纪律(只删测试自留痕, 不碰真站历史簿记):
- bulletin 按 fake UPLOAD_INFO_DETAIL_ID (999001-999006 / 990107-990108) 条件删除;
- catalog 按 fake 参数前缀(pdf 行仅含 instanceid: LIKE '%"instanceid": 88800_%';
  xbrl 行含 uploadInfoDetailId: LIKE '%"uploadInfoDetailId": 99900_%');
- 台账/批次查询一律按 fake 参数或测试形态 scope 过滤 —— dev 库已有真站
  document_pdf 批次行(2026-12-17 实证跑), 不按形态过滤会误命中;
- 批次行按测试形态删除: 本会话新建(TIME_ADD >= _T0)或 scope n∈{1,2,3} ——
  get_or_create_batch 对同 (domain, scope) 会跨会话 ODKU 复用旧行(TIME_ADD 不变),
  仅时间窗抓不住复用行; 真站 backlog 实操 limit ≥ 20, n≤3 不会撞真站批次。
"""
import datetime as dt

import pytest
import sqlalchemy as sa
from sqlalchemy import bindparam
import fitz

from funddm.collectors.document_pdf import validate_pdf, pdf_backlog
from funddm.collectors.xbrl_instance import xbrl_backlog
from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import t_bulletin, t_crawl_batch, t_raw_fetch

BASE = "https://eid.csrc.gov.cn"

_T0 = dt.datetime.now()  # 会话起点: 批次行清理只删本会话新建行, 真站历史批次不受影响


def _tiny_pdf() -> bytes:
    doc = fitz.open()
    doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


def test_validate_pdf(monkeypatch):
    import funddm.collectors.document_pdf as dpdf
    data = _tiny_pdf()
    if len(data) < dpdf._MIN_BYTES:  # fitz 空白 PDF ~500B < 10KB → 默认阈值下过小拒绝
        assert validate_pdf(data) is False
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 1)  # 阈值旁路后只测魔数+解析分支
    assert validate_pdf(data) is True          # 魔数对 + fitz 可开 + 页数>0
    assert validate_pdf(b"%PDF-1.4 broken") is False   # 魔数对但 fitz 解析失败
    assert validate_pdf(b"<html>not pdf</html>") is False  # 无魔数
    assert validate_pdf(b"") is False          # 空体


HTML = b"<html><title>XBRL</title><table>x</table>" + b"pad" * 500 + b"</html>"  # 1547B ≥ 1024


class FakeClient:
    """模拟 EidClient.get 契约(任意状态码原样返回, 调用方校验内容)。
    payloads 为 bytes(每请求同载荷)或 {instanceid: bytes}(按实例 id 分发)。
    calls 记 (path, params)。"""

    def __init__(self, payloads):
        self.payloads = payloads
        self.calls = []

    def get(self, path, params=None):
        self.calls.append((path, dict(params) if params else None))
        body = (self.payloads[params["instanceid"]] if isinstance(self.payloads, dict)
                else self.payloads)
        return type("R", (), {"content": body, "status_code": 200,
                              "content_type": "application/pdf" if body[:4] == b"%PDF" else "text/html",
                              "url": BASE + path})()


# REPORT_CODE 用 ZZTESTxx 哨兵码: 真站积压行含真实事件码(如 FC130050 数百条),
# 且 ORDER BY ID 时真站行排 fake 行之前 —— 哨兵码保证 report_codes 过滤后扫描只命中 fake 行
BULL = {"UPLOAD_INFO_DETAIL_ID": 999001, "UPLOAD_INFO_ID": 888001, "XBRL_INSTANCE_ID": 24694989,
        "FUND_ID": "10781", "FUND_CODE": "863001", "FUND_SHORT_NAME": "t", "ORGAN_NAME": "t",
        "REPORT_CODE": "ZZTEST01", "REPORT_NAME": "t2025Q3", "REPORT_DESC": None,
        "REPORT_YEAR": "2025", "UPLOAD_DATE": "2025-10-30", "REPORT_SEND_DATE": None,
        "TABLE_NAME": "PDF", "CORRECTIONS_NUM": 0, "PDF_PATH": None, "XBRL_PATH": None,
        "FETCH_ID": 1}


def _clean(engine):
    """只清测试自留痕: bulletin 按 fake 主键(含未跑到的 fixture 行); catalog 按
    fake 参数前缀; 批次行按测试形态(本会话新建或 scope n≤3 的复用行) ——
    真站历史簿记一概不动。"""
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(
            t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_([999001, 999002, 999003, 999004,
                                                    999005, 999006, 990107, 990108])))
        c.execute(t_raw_fetch.delete().where(sa.or_(
            t_raw_fetch.c.PARAM_JSON.like('%"instanceid": 88800_%'),  # pdf 行: 仅 instanceid
            # order_desc 测试行(999001-999006 段之外的另一哨兵段), 全串精确匹配零误伤
            t_raw_fetch.c.PARAM_JSON.in_(["{\"instanceid\": 990107}", "{\"instanceid\": 990108}"]),
            t_raw_fetch.c.PARAM_JSON.like('%"uploadInfoDetailId": 99900_%'))))  # xbrl 行
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN.in_(["document_pdf", "xbrl_instance"]))
                  .where(sa.or_(t_crawl_batch.c.TIME_ADD >= _T0,
                                t_crawl_batch.c.SCOPE_JSON.in_(_TEST_SCOPES))))


# 测试形态批次 scope: fake 行最多 3 条(xbrl 扫描上限), 真站 backlog 实操 limit ≥ 20
_TEST_SCOPES = ('{"mode": "pending", "n": 1}', '{"mode": "pending", "n": 2}', '{"mode": "pending", "n": 3}')


@pytest.fixture(autouse=True)
def _sweep_session_batches():
    """每测收尾再清一遍(_clean 同款条件): 失败用例残留的 fixture 行/批次行
    也能被下一测或下一会话回收, 不给 dev 库留簿记噪声。"""
    yield
    try:
        _clean(get_engine())
    except Exception:  # noqa: BLE001 — 收尾清理失败不影响测试结果判定
        pass


def test_pdf_and_xbrl_backlog(tmp_path, monkeypatch):
    import funddm.collectors.document_pdf as dpdf
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)  # tiny pdf 518B 过不了默认 10KB
    engine = get_engine()
    _clean(engine)
    with engine.begin() as c:
        insert_rows(c, t_bulletin, [BULL], ["PDF_PATH", "XBRL_PATH"])
    fc = FakeClient(_tiny_pdf())          # xbrl 用独立实例, 故 fc.calls 只含 pdf 请求
    s = type("S", (), {"base_url": BASE})()
    r1 = pdf_backlog(engine, fc, str(tmp_path), s, limit=10, report_codes=["ZZTEST01"])
    r2 = xbrl_backlog(engine, FakeClient(HTML), str(tmp_path), s, limit=10)
    assert r1["status"] == "DONE" and r2["status"] == "DONE"
    assert r1["done"] == 1 and r2["done"] == 1
    # 归档文件真实落盘(udid 命名, 2026-12-21 起 pdf_backlog 不再用 uid)
    assert (tmp_path / "document_pdf" / "999001.pdf").exists()
    assert (tmp_path / "xbrl_instance" / "24694989.html").exists()
    with engine.begin() as c:
        row = c.execute(sa.text("SELECT PDF_PATH, XBRL_PATH, UPLOAD_DATE FROM eid_bulletin "
                                "WHERE UPLOAD_INFO_DETAIL_ID=:u"), {"u": 999001}).mappings().one()
        cat = c.execute(sa.text("""SELECT DOMAIN, DATA_DATE, BATCH_ID, CONTENT_SHA256, PARAM_JSON
                                FROM eid_raw_fetch_catalog
                                WHERE DOMAIN IN ('document_pdf','xbrl_instance')
                                AND (PARAM_JSON LIKE '%"instanceid": 88800_%'
                                OR PARAM_JSON LIKE '%"uploadInfoDetailId": 99900_%')
                                ORDER BY DOMAIN""")).mappings().all()
        bstat = c.execute(sa.text("SELECT DOMAIN, STATUS FROM eid_crawl_batch "
                                  "WHERE DOMAIN IN ('document_pdf','xbrl_instance') "
                                  "AND SCOPE_JSON IN :scopes")  # 排除真站批次行(dev 库已有)
                          .bindparams(bindparam("scopes", expanding=True)),
                          {"scopes": list(_TEST_SCOPES)}).mappings().all()
    assert row["PDF_PATH"] and "999001.pdf" in row["PDF_PATH"]
    assert row["XBRL_PATH"] and "24694989.html" in row["XBRL_PATH"]
    # 每下载文件一条 catalog 行
    assert {r["DOMAIN"] for r in cat} == {"document_pdf", "xbrl_instance"}
    assert all(r["DATA_DATE"] is not None and r["DATA_DATE"].isoformat() == "2025-10-30" for r in cat)
    assert all(r["BATCH_ID"] and r["CONTENT_SHA256"] for r in cat)
    assert {r["DOMAIN"]: r["PARAM_JSON"] for r in cat} == {
        "document_pdf": '{"instanceid": 888001}',
        "xbrl_instance": '{"instanceid": 24694989, "uploadInfoDetailId": 999001}'}
    # 批次簿记: 两域各一 DONE
    assert {r["DOMAIN"]: r["STATUS"] for r in bstat} == {"document_pdf": "DONE", "xbrl_instance": "DONE"}
    # pdf 客户端单次命中(校验一次通过, 无重下)
    assert fc.calls == [("/fund/disclose/instance_show_pdf_id.do", {"instanceid": 888001})]


def test_bad_pdf_skips(tmp_path, monkeypatch):
    import funddm.collectors.document_pdf as dpdf
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)
    engine = get_engine()
    _clean(engine)
    with engine.begin() as c:
        insert_rows(c, t_bulletin, [BULL], ["PDF_PATH", "XBRL_PATH"])
    fc = FakeClient(b"%PDF-garbage")  # 魔数对但仅 12B, 阈值 100 下校验必败
    s = type("S", (), {"base_url": BASE})()
    r = pdf_backlog(engine, fc, str(tmp_path), s, limit=10, report_codes=["ZZTEST01"])
    assert r["done"] == 0 and r["status"] == "DONE" and len(fc.calls) == 2  # 重下 1 次后放弃
    with engine.begin() as c:
        p = c.execute(sa.text("SELECT PDF_PATH FROM eid_bulletin WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                      {"u": 999001}).scalar()
        ncat = c.execute(sa.text("""SELECT COUNT(*) FROM eid_raw_fetch_catalog
                                 WHERE DOMAIN='document_pdf'
                                 AND PARAM_JSON LIKE '%"instanceid": 88800_%'""")).scalar()
    assert p is None              # 不回填
    assert ncat == 0              # 不归档不登记
    assert not (tmp_path / "document_pdf").exists()  # 不落盘


BULL2 = {**BULL, "UPLOAD_INFO_DETAIL_ID": 999002, "UPLOAD_INFO_ID": 888002}


def test_mixed_rows_poison_signal(tmp_path, monkeypatch):
    """混合行: 好行归档登记回填与毒行留痕同批共存。
    毒行台账入批次 ERROR_MSG("invalid docs skipped", 含 instanceid), 批次仍 DONE;
    计数 ROWS_DONE=成功归档数(1) / REQUESTS_DONE=扫描行数(2)。"""
    import funddm.collectors.document_pdf as dpdf
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)
    engine = get_engine()
    _clean(engine)
    with engine.begin() as c:
        insert_rows(c, t_bulletin, [BULL, BULL2], ["PDF_PATH", "XBRL_PATH"])
    fc = FakeClient({888001: _tiny_pdf(), 888002: b"%PDF-garbage"})  # 888002 仅 12B < 100 必败
    s = type("S", (), {"base_url": BASE})()
    r = pdf_backlog(engine, fc, str(tmp_path), s, limit=10, report_codes=["ZZTEST01"])
    assert r["done"] == 1 and r["status"] == "DONE"
    assert r["error"] and "invalid docs skipped" in r["error"]  # 毒行台账随 stats 穿透
    with engine.begin() as c:
        pmap = {r["udid"]: r["p"] for r in c.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID udid, PDF_PATH p FROM eid_bulletin "
            "WHERE UPLOAD_INFO_DETAIL_ID IN (999001, 999002)")).mappings().all()}
        ncat = c.execute(sa.text("""SELECT COUNT(*) FROM eid_raw_fetch_catalog
                                 WHERE DOMAIN='document_pdf'
                                 AND PARAM_JSON LIKE '%"instanceid": 88800_%'""")).scalar()
        b = c.execute(sa.text("SELECT STATUS, ERROR_MSG, ROWS_DONE, REQUESTS_DONE "
                              "FROM eid_crawl_batch WHERE DOMAIN='document_pdf' "
                              "AND SCOPE_JSON IN :scopes")  # 排除真站批次行(dev 库已有)
                      .bindparams(bindparam("scopes", expanding=True)),
                      {"scopes": list(_TEST_SCOPES)}).mappings().one()
    assert pmap[999001] and "999001.pdf" in pmap[999001]   # 好行回填
    assert pmap[999002] is None                            # 毒行不回填
    assert ncat == 1                                       # 只登记好行
    assert b["STATUS"] == "DONE"
    assert "invalid docs skipped" in (b["ERROR_MSG"] or "") and "888002" in (b["ERROR_MSG"] or "")
    assert b["ROWS_DONE"] == 1 and b["REQUESTS_DONE"] == 2
    assert len(fc.calls) == 3  # 好行 1 次 + 毒行首下+重下共 2 次


def test_pdf_backlog_names_by_udid(tmp_path, monkeypatch):
    """落盘必须按 udid(公告唯一)命名 — uid 与文档 pipeline 的 udid 命名空间重叠
    会互相覆盖(2026-12-21 实证: document_pdf/1596107.pdf 被渤海汇金经理公告内容
    覆盖, 受损 10 份分红公告)。"""
    import funddm.collectors.document_pdf as dpdf
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)
    engine = get_engine()
    _clean(engine)
    with engine.begin() as c:
        insert_rows(c, t_bulletin, [BULL], ["PDF_PATH", "XBRL_PATH"])
    fc = FakeClient(_tiny_pdf())
    s = type("S", (), {"base_url": BASE})()
    r = pdf_backlog(engine, fc, str(tmp_path), s, limit=10, report_codes=["ZZTEST01"])
    assert r["status"] == "DONE" and r["done"] == 1
    assert (tmp_path / "document_pdf" / "999001.pdf").is_file()      # udid 命名
    assert not (tmp_path / "document_pdf" / "888001.pdf").exists()   # 不得 uid 命名
    with engine.begin() as c:
        row = c.execute(sa.text("SELECT PDF_PATH FROM eid_bulletin WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                        {"u": 999001}).scalar()
    assert row and "999001.pdf" in row
    assert len(fc.calls) == 1  # 校验一次通过, 无重下


def test_report_code_filter(tmp_path, monkeypatch):
    """report_codes 定向过滤: 只扫描/下载目标类型行, 非目标行不被触碰。
    哨兵码 ZZTEST02/ZZTEST03(真站码表无 Z 前缀)替代真实事件码 —— dev 库有数千条
    真站积压行(含 FC130050 数百条), 真码会使命中集混入真站行、误写真数据。"""
    import funddm.collectors.document_pdf as dpdf
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)
    engine = get_engine(); _clean(engine)
    b_div = {**BULL, "UPLOAD_INFO_DETAIL_ID": 999003, "UPLOAD_INFO_ID": 888003,
             "REPORT_CODE": "ZZTEST02", "REPORT_NAME": "分红公告", "PDF_PATH": None}
    b_other = {**BULL, "UPLOAD_INFO_DETAIL_ID": 999004, "UPLOAD_INFO_ID": 888004,
               "REPORT_CODE": "ZZTEST03", "REPORT_NAME": "季报", "PDF_PATH": None}
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_([999003, 999004])))
        insert_rows(c, t_bulletin, [b_div, b_other], ["PDF_PATH"])
    fc = FakeClient(_tiny_pdf())
    s = type("S", (), {"base_url": "https://eid.csrc.gov.cn"})()
    n = pdf_backlog(engine, fc, str(tmp_path), s, limit=10, report_codes=["ZZTEST02"])
    assert n["done"] == 1 and len(fc.calls) == 1
    assert fc.calls[0][1]["instanceid"] == 888003  # 只下载了分红公告
    with engine.begin() as c:
        other = c.execute(sa.text("SELECT PDF_PATH FROM eid_bulletin WHERE UPLOAD_INFO_DETAIL_ID=999004")).scalar()
    assert other is None  # 非目标类型未被触碰
    # cleanup (conditional): fixture 收尾会再跑一遍同款 _clean, 此处先行自清
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_([999003, 999004])))
        c.execute(t_raw_fetch.delete().where(sa.or_(
            t_raw_fetch.c.PARAM_JSON.like('%"instanceid": 88800_%'),  # pdf 行: 仅 instanceid
            t_raw_fetch.c.PARAM_JSON.like('%"uploadInfoDetailId": 99900_%'))))  # xbrl 行
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "document_pdf")
                  .where(sa.or_(t_crawl_batch.c.TIME_ADD >= _T0,
                                t_crawl_batch.c.SCOPE_JSON.in_(_TEST_SCOPES))))


def test_pdf_backlog_fund_codes_filter(tmp_path, monkeypatch):
    """fund_codes 定向过滤: 扫描 SQL 加 FUND_CODE IN 只命中目标基金行, 其他基金行
    (PDF_PATH 仍 NULL)不被触碰 — 按基金处理(索引某基金公告后仅补该基金 PDF)。
    哨兵码 ZZTEST04/ZZTEST05 隔离真站积压行; 与 report_codes 同批叠加
    (AND 语义), 命交集仅 1 行。fake id 999005/999006 沿 9900xx 哨兵段,
    fixture 收尾 _clean 同款条件兜底清理。"""
    import funddm.collectors.document_pdf as dpdf
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)
    engine = get_engine()
    _clean(engine)
    b_hit = {**BULL, "UPLOAD_INFO_DETAIL_ID": 999005, "UPLOAD_INFO_ID": 888005,
             "FUND_CODE": "110022", "REPORT_CODE": "ZZTEST04", "REPORT_NAME": "易方达季报",
             "PDF_PATH": None}
    b_skip = {**BULL, "UPLOAD_INFO_DETAIL_ID": 999006, "UPLOAD_INFO_ID": 888006,
              "FUND_CODE": "863001", "REPORT_CODE": "ZZTEST05", "REPORT_NAME": "光大季报",
              "PDF_PATH": None}
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_([999005, 999006])))
        insert_rows(c, t_bulletin, [b_hit, b_skip], ["PDF_PATH"])
    fc = FakeClient(_tiny_pdf())
    s = type("S", (), {"base_url": BASE})()
    r = pdf_backlog(engine, fc, str(tmp_path), s, limit=10,
                    report_codes=["ZZTEST04", "ZZTEST05"], fund_codes=["110022"])
    assert r["done"] == 1 and r["status"] == "DONE" and len(fc.calls) == 1
    assert fc.calls[0][1]["instanceid"] == 888005  # 只下载了 110022 行
    with engine.begin() as c:
        pmap = {x["udid"]: x["p"] for x in c.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID udid, PDF_PATH p FROM eid_bulletin "
            "WHERE UPLOAD_INFO_DETAIL_ID IN (999005, 999006)")).mappings().all()}
    assert pmap[999005] and "999005.pdf" in pmap[999005]  # 目标基金回填
    assert pmap[999006] is None                           # 非目标基金未被触碰
    # cleanup (conditional): fixture 收尾会再跑一遍同款 _clean, 此处先行自清
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_([999005, 999006])))
        c.execute(t_raw_fetch.delete().where(sa.or_(
            t_raw_fetch.c.PARAM_JSON.like('%"instanceid": 88800_%'),  # pdf 行: 仅 instanceid
            t_raw_fetch.c.PARAM_JSON.like('%"uploadInfoDetailId": 99900_%'))))  # xbrl 行
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "document_pdf")
                  .where(sa.or_(t_crawl_batch.c.TIME_ADD >= _T0,
                                t_crawl_batch.c.SCOPE_JSON.in_(_TEST_SCOPES))))


def test_pdf_backlog_order_desc(tmp_path, monkeypatch):
    """order_desc=True 最新优先: 扫描 ORDER BY ID DESC, 同基金两条公告(UPLOAD_DATE
    一旧一新)时新行(id 大)先下载 —— 申赎状态类公告(FC190系)按此补抓, 保证
    limit 截断(部分下载)时每只基金的最新状态先入库, 状态不被旧公告覆盖。
    哨兵码 ZZTEST06/ZZTEST07 隔离真站积压行(DESC 下真站最新行必排 fake 之前,
    不过滤会误下载真站数据); fake id 990107/990108 沿哨兵段, fixture 收尾
    _clean 同款条件兜底清理。"""
    import funddm.collectors.document_pdf as dpdf
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)
    engine = get_engine()
    _clean(engine)
    b_old = {**BULL, "UPLOAD_INFO_DETAIL_ID": 990107, "UPLOAD_INFO_ID": 990107,
             "FUND_CODE": "110022", "REPORT_CODE": "ZZTEST06", "REPORT_NAME": "易方达旧申购公告",
             "UPLOAD_DATE": "2025-11-20", "XBRL_INSTANCE_ID": None, "PDF_PATH": None}
    b_new = {**BULL, "UPLOAD_INFO_DETAIL_ID": 990108, "UPLOAD_INFO_ID": 990108,
             "FUND_CODE": "110022", "REPORT_CODE": "ZZTEST07", "REPORT_NAME": "易方达新申购公告",
             "UPLOAD_DATE": "2025-12-05", "XBRL_INSTANCE_ID": None, "PDF_PATH": None}
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_([990107, 990108])))
        insert_rows(c, t_bulletin, [b_old, b_new], ["PDF_PATH"])  # 先旧后新插入 → 新行 auto-ID 更大
    fc = FakeClient(_tiny_pdf())
    s = type("S", (), {"base_url": BASE})()
    r = pdf_backlog(engine, fc, str(tmp_path), s, limit=10,
                    report_codes=["ZZTEST06", "ZZTEST07"], order_desc=True)
    assert r["done"] == 2 and r["status"] == "DONE"
    # 首个下载请求即 id 更大的新行(990108) —— 最新优先
    assert [call[1]["instanceid"] for call in fc.calls] == [990108, 990107]
    with engine.begin() as c:  # 两行都正常回填, UPLOAD_DATE 各自原样保留
        pmap = {x["udid"]: (x["p"], x["d"]) for x in c.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID udid, PDF_PATH p, UPLOAD_DATE d FROM eid_bulletin "
            "WHERE UPLOAD_INFO_DETAIL_ID IN (990107, 990108)")).mappings().all()}
    assert pmap[990107][0] and "990107.pdf" in pmap[990107][0]
    assert pmap[990108][0] and "990108.pdf" in pmap[990108][0]
    assert pmap[990107][1].isoformat() == "2025-11-20" and pmap[990108][1].isoformat() == "2025-12-05"
    # cleanup (conditional): fixture 收尾会再跑一遍同款 _clean, 此处先行自清
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_([990107, 990108])))
        c.execute(t_raw_fetch.delete().where(sa.or_(
            t_raw_fetch.c.PARAM_JSON.like('%"instanceid": 88800_%'),
            t_raw_fetch.c.PARAM_JSON.in_(["{\"instanceid\": 990107}", "{\"instanceid\": 990108}"]),
            t_raw_fetch.c.PARAM_JSON.like('%"uploadInfoDetailId": 99900_%'))))
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "document_pdf")
                  .where(sa.or_(t_crawl_batch.c.TIME_ADD >= _T0,
                                t_crawl_batch.c.SCOPE_JSON.in_(_TEST_SCOPES))))
