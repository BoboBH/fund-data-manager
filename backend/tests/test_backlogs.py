"""PDF/XBRL backlog 归档采集测试: fake client 注入, 无 HTTP, 走 dev 库。

覆盖三块验收:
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
清理纪律: 只按 UPLOAD_INFO_DETAIL_ID IN (999001, 999002) 与 DOMAIN IN (两域)
条件删除。
"""
import sqlalchemy as sa
import fitz

from funddm.collectors.document_pdf import validate_pdf, pdf_backlog
from funddm.collectors.xbrl_instance import xbrl_backlog
from funddm.db.dao import insert_rows
from funddm.db.engine import get_engine
from funddm.db.models import t_bulletin, t_crawl_batch, t_raw_fetch

BASE = "https://eid.csrc.gov.cn"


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


BULL = {"UPLOAD_INFO_DETAIL_ID": 999001, "UPLOAD_INFO_ID": 888001, "XBRL_INSTANCE_ID": 24694989,
        "FUND_ID": "10781", "FUND_CODE": "863001", "FUND_SHORT_NAME": "t", "ORGAN_NAME": "t",
        "REPORT_CODE": "FB030030", "REPORT_NAME": "t2025Q3", "REPORT_DESC": None,
        "REPORT_YEAR": "2025", "UPLOAD_DATE": "2025-10-30", "REPORT_SEND_DATE": None,
        "TABLE_NAME": "PDF", "CORRECTIONS_NUM": 0, "PDF_PATH": None, "XBRL_PATH": None,
        "FETCH_ID": 1}


def _clean(engine):
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID.in_([999001, 999002])))
        c.execute(t_raw_fetch.delete().where(t_raw_fetch.c.DOMAIN.in_(["document_pdf", "xbrl_instance"])))
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN.in_(["document_pdf", "xbrl_instance"])))


def test_pdf_and_xbrl_backlog(tmp_path, monkeypatch):
    import funddm.collectors.document_pdf as dpdf
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)  # tiny pdf 518B 过不了默认 10KB
    engine = get_engine()
    _clean(engine)
    with engine.begin() as c:
        insert_rows(c, t_bulletin, [BULL], ["PDF_PATH", "XBRL_PATH"])
    fc = FakeClient(_tiny_pdf())          # xbrl 用独立实例, 故 fc.calls 只含 pdf 请求
    s = type("S", (), {"base_url": BASE})()
    r1 = pdf_backlog(engine, fc, str(tmp_path), s, limit=10)
    r2 = xbrl_backlog(engine, FakeClient(HTML), str(tmp_path), s, limit=10)
    assert r1["status"] == "DONE" and r2["status"] == "DONE"
    assert r1["done"] == 1 and r2["done"] == 1
    # 归档文件真实落盘
    assert (tmp_path / "document_pdf" / "888001.pdf").exists()
    assert (tmp_path / "xbrl_instance" / "24694989.html").exists()
    with engine.begin() as c:
        row = c.execute(sa.text("SELECT PDF_PATH, XBRL_PATH, UPLOAD_DATE FROM eid_bulletin "
                                "WHERE UPLOAD_INFO_DETAIL_ID=:u"), {"u": 999001}).mappings().one()
        cat = c.execute(sa.text("SELECT DOMAIN, DATA_DATE, BATCH_ID, CONTENT_SHA256, PARAM_JSON "
                                "FROM eid_raw_fetch_catalog "
                                "WHERE DOMAIN IN ('document_pdf','xbrl_instance') ORDER BY DOMAIN")).mappings().all()
        bstat = c.execute(sa.text("SELECT DOMAIN, STATUS FROM eid_crawl_batch "
                                  "WHERE DOMAIN IN ('document_pdf','xbrl_instance')")).mappings().all()
    assert row["PDF_PATH"] and "888001.pdf" in row["PDF_PATH"]
    assert row["XBRL_PATH"] and "24694989.html" in row["XBRL_PATH"]
    # 每下载文件一条 catalog 行
    assert {r["DOMAIN"] for r in cat} == {"document_pdf", "xbrl_instance"}
    assert all(r["DATA_DATE"] is not None and r["DATA_DATE"].isoformat() == "2025-10-30" for r in cat)
    assert all(r["BATCH_ID"] and r["CONTENT_SHA256"] for r in cat)
    assert {r["DOMAIN"]: r["PARAM_JSON"] for r in cat} == {
        "document_pdf": '{"instanceid": 888001, "uploadInfoDetailId": 999001}',
        "xbrl_instance": '{"instanceid": 24694989, "uploadInfoDetailId": 999001}'}
    # 批次簿记: 两域各一 DONE
    assert {r["DOMAIN"]: r["STATUS"] for r in bstat} == {"document_pdf": "DONE", "xbrl_instance": "DONE"}
    # pdf 客户端单次命中(校验一次通过, 无重下)
    assert fc.calls == [("/fund/disclose/instance_show_pdf_id.do",
                         {"instanceid": 888001, "uploadInfoDetailId": 999001})]


def test_bad_pdf_skips(tmp_path, monkeypatch):
    import funddm.collectors.document_pdf as dpdf
    monkeypatch.setattr(dpdf, "_MIN_BYTES", 100)
    engine = get_engine()
    _clean(engine)
    with engine.begin() as c:
        insert_rows(c, t_bulletin, [BULL], ["PDF_PATH", "XBRL_PATH"])
    fc = FakeClient(b"%PDF-garbage")  # 魔数对但仅 12B, 阈值 100 下校验必败
    s = type("S", (), {"base_url": BASE})()
    r = pdf_backlog(engine, fc, str(tmp_path), s, limit=10)
    assert r["done"] == 0 and r["status"] == "DONE" and len(fc.calls) == 2  # 重下 1 次后放弃
    with engine.begin() as c:
        p = c.execute(sa.text("SELECT PDF_PATH FROM eid_bulletin WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                      {"u": 999001}).scalar()
        ncat = c.execute(sa.text("SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                                 "WHERE DOMAIN='document_pdf'")).scalar()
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
    r = pdf_backlog(engine, fc, str(tmp_path), s, limit=10)
    assert r["done"] == 1 and r["status"] == "DONE"
    assert r["error"] and "invalid docs skipped" in r["error"]  # 毒行台账随 stats 穿透
    with engine.begin() as c:
        pmap = {r["udid"]: r["p"] for r in c.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID udid, PDF_PATH p FROM eid_bulletin "
            "WHERE UPLOAD_INFO_DETAIL_ID IN (999001, 999002)")).mappings().all()}
        ncat = c.execute(sa.text("SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                                 "WHERE DOMAIN='document_pdf'")).scalar()
        b = c.execute(sa.text("SELECT STATUS, ERROR_MSG, ROWS_DONE, REQUESTS_DONE "
                              "FROM eid_crawl_batch WHERE DOMAIN='document_pdf'")).mappings().one()
    assert pmap[999001] and "888001.pdf" in pmap[999001]   # 好行回填
    assert pmap[999002] is None                            # 毒行不回填
    assert ncat == 1                                       # 只登记好行
    assert b["STATUS"] == "DONE"
    assert "invalid docs skipped" in (b["ERROR_MSG"] or "") and "888002" in (b["ERROR_MSG"] or "")
    assert b["ROWS_DONE"] == 1 and b["REQUESTS_DONE"] == 2
    assert len(fc.calls) == 3  # 好行 1 次 + 毒行首下+重下共 2 次
