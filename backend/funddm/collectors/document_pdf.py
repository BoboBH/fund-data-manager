"""PDF 公告归档采集(backlog 型)。domain=document_pdf。

扫描 eid_bulletin 待下载行(TABLE_NAME='PDF' 且 PDF_PATH 为空且 UPLOAD_INFO_ID
非空), 逐条下载 → 三重校验(%PDF 魔数 / 最小体积 / fitz 可开且页数>0)
→ RawStore 归档 → eid_raw_fetch_catalog 登记(每下载文件一行, ODKU 幂等)
→ 回填 eid_bulletin.PDF_PATH。批次经 get_or_create_batch 簿记, 结束置 DONE。

异常边界仿 PagedCollector: 扫描循环异常(如 EidFetchError — client 内部已重试
3 次)→ 批次 FAILED + 摘要(str[:1000]), done 计数仍返回; 终态在 finally 写出,
finish 失败不外抛、不掩盖原错误。毒行(重下 1 次后仍校验失败)不中止批次:
不归档/不登记/不回填, 台账入批次 ERROR_MSG("invalid docs skipped: ...") —
"STATUS='DONE' AND ERROR_MSG IS NOT NULL" 即运维补查口径, 否则 ORDER BY ID
会令毒行在队首永久复现。收尾以 update_batch_cursor 写计数:
ROWS_DONE=成功归档数, REQUESTS_DONE=本批扫描行数。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging

import fitz
import sqlalchemy as sa
from sqlalchemy import bindparam
from sqlalchemy.dialects.mysql import insert

from funddm.db.dao import get_or_create_batch, update_batch_cursor, finish_batch, is_backed_off
from funddm.db.models import t_raw_fetch
from funddm.eid.endpoints import ENDPOINTS
from funddm.raw_store import RawStore

log = logging.getLogger("funddm.pdf")

# 最小体积阈值: 正常公告 PDF 远超 10KB; 提为常量供测试 monkeypatch 调低,
# 使"魔数+解析"分支可用小载荷直测
_MIN_BYTES = 10240


def validate_pdf(content: bytes) -> bool:
    """三重校验: %PDF 魔数 + 最小体积 + fitz 可开且页数>0。任何 MuPDF 异常=无效。"""
    if not content.startswith(b"%PDF") or len(content) < _MIN_BYTES:
        return False
    try:
        doc = fitz.open(stream=content, filetype="pdf")
        ok = doc.page_count > 0
        doc.close()
        return ok
    except Exception:  # noqa: BLE001 — 损坏文档的任何解析异常都视为无效
        return False


class BadPdfError(ValueError):
    """下载件三重校验不过(重下 1 次后仍失败): 携带 instanceid 与末次字节数,
    供 pdf_backlog 毒行台账与事件 pipeline FAILED 台账共用同一摘要文案。"""

    def __init__(self, uid, nbytes: int):
        super().__init__(f"bad pdf instanceid={uid} {nbytes}B")
        self.uid = uid
        self.nbytes = nbytes


def ensure_bulletin_pdf(engine, client, store, settings, batch_id: str, udid,
                        uid, data_date, stem=None, pdf_path: str | None = None,
                        domain: str = "document_pdf") -> tuple[bytes | None, str | None]:
    """确保单份公告 PDF 已归档, 返回 (PDF 字节, RAW 相对路径)。

    pdf_backlog 与文档 pipeline 基类(pipelines/document_base.ensure_pdf)共用:
    PDF_PATH 已有且文件在盘 → 直接读盘复用(零下载, 路径=既有 PDF_PATH); 否则
    下载 instance_show_pdf_id.do?instanceid=UPLOAD_INFO_ID(单参数, 实证
    (2026-12-17)带 uploadInfoDetailId 反被 404) → 三重校验(魔数/体积/fitz,
    失败重下 1 次) → RawStore 归档 domain=<stem>.pdf → eid_raw_fetch_catalog
    登记 → 回填 eid_bulletin.PDF_PATH(登记+回填同一事务: 后续解析失败不丢已
    下载件)。UID 空(且无在盘件)→ 返回 (None, None)(调用方走标题规则兜底);
    校验仍失败抛 BadPdfError(调用方决定台账/跳过策略)。stem 缺省按 uid 命名
    (pdf_backlog 历史口径), 文档 pipeline 传 udid(公告唯一, UPLOAD_INFO_ID
    可复用会串档)。domain 缺省 document_pdf; 概要市场 pipeline 传
    gaiyao_market(归档子目录与 catalog DOMAIN 同值)。pdf_backlog 亦按 udid
    命名(2026-12-21: uid 命名与文档 pipeline 的 udid 命名空间重叠互覆,
    实证受损 10 份分红公告)。"""
    if pdf_path and (store.root / pdf_path).is_file():  # 已归档件直接复用
        return (store.root / pdf_path).read_bytes(), pdf_path
    if not uid:
        return None, None
    params = {"instanceid": uid}
    res = client.get(ENDPOINTS["pdf"], params)
    if not validate_pdf(res.content):  # 校验失败重下 1 次
        res = client.get(ENDPOINTS["pdf"], params)
    if not validate_pdf(res.content):
        raise BadPdfError(uid, len(res.content))
    url = settings.base_url + ENDPOINTS["pdf"]
    stored = store.save(domain, f"{stem if stem is not None else uid}.pdf",
                        res.content, meta={
                            "url": url, "params": params, "batch_id": batch_id,
                            "http_status": res.status_code, "content_type": res.content_type})
    with engine.begin() as c:
        _register(c, batch_id, domain, ENDPOINTS["pdf"], params, url, res,
                  stored, data_date)
        c.execute(sa.text("UPDATE eid_bulletin SET PDF_PATH=:p WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                  {"p": stored.rel_path, "u": udid})
    return res.content, stored.rel_path


def _register(conn, batch_id: str, domain: str, endpoint: str, params: dict,
              url: str, res, stored, data_date) -> None:
    """eid_raw_fetch_catalog 每下载文件一行; UK(DOMAIN, PARAM_SHA256, BATCH_ID)
    冲突时 ODKU 更新落盘指针与响应簿记(同文件同批次重跑幂等)。"""
    param_sha = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
    stmt = insert(t_raw_fetch).values(
        BATCH_ID=batch_id, DOMAIN=domain, ENDPOINT=endpoint,
        PARAM_JSON=json.dumps(params, ensure_ascii=False), PARAM_SHA256=param_sha,
        URL=url, HTTP_STATUS=res.status_code, CONTENT_TYPE=res.content_type,
        CONTENT_BYTES=len(res.content), CONTENT_SHA256=stored.sha256,
        RAW_PATH=stored.rel_path, META_PATH=stored.meta_path,
        DATA_DATE=data_date, FETCHED_AT=dt.datetime.now())
    conn.execute(stmt.on_duplicate_key_update(
        HTTP_STATUS=res.status_code, CONTENT_BYTES=len(res.content),
        CONTENT_SHA256=stored.sha256, RAW_PATH=stored.rel_path,
        META_PATH=stored.meta_path))


def pdf_backlog(engine, client, data_root: str, settings, limit: int = 200,
                report_codes: list[str] | None = None,
                fund_codes: list[str] | None = None,
                order_desc: bool = False) -> dict:
    """扫描待下载公告(TABLE_NAME='PDF' 且 PDF_PATH 空且 UPLOAD_INFO_ID 非空),
    下载→三重校验→归档→登记→回填。report_codes 传入事件类代码可定向优先下载
    (如分红/经理变更),不受全队列 ORDER BY 顺序约束;fund_codes 传入基金代码
    (FUND_CODE IN, 可多码)按基金定向 — 两者叠加为 AND 交集。
    order_desc=True 最新优先——申赎状态类公告(FC190系)按此下载,保证部分下载时
    每只基金的最新状态先入库。返回 stats dict:
    {"status": DONE|FAILED, "done": 归档数, "error": 摘要} — 中途异常批次
    FAILED 时 CLI 据此退出码非 0, 不再以 done 计数掩盖。"""
    if is_backed_off(engine, "document_pdf", ENDPOINTS["pdf"]):  # 批次级退避让路
        return {"status": "SKIPPED_BACKOFF", "done": 0, "error": None}
    store = RawStore(data_root)
    sql = ("SELECT UPLOAD_INFO_DETAIL_ID udid, UPLOAD_INFO_ID uid, UPLOAD_DATE udate "
           "FROM eid_bulletin WHERE TABLE_NAME='PDF' AND PDF_PATH IS NULL "
           "AND UPLOAD_INFO_ID IS NOT NULL")
    params: dict = {"l": limit}
    expanding: list[str] = []
    if report_codes:  # 定向事件类代码(分红/经理变更等): 只扫目标类型行
        sql += " AND REPORT_CODE IN :codes"
        params["codes"] = list(report_codes)
        expanding.append("codes")
    if fund_codes:  # 定向基金(按基金处理): 只扫该基金(多码 IN)的待下载行
        sql += " AND FUND_CODE IN :fund_codes"
        params["fund_codes"] = list(fund_codes)
        expanding.append("fund_codes")
    sql += " ORDER BY ID DESC LIMIT :l" if order_desc else " ORDER BY ID LIMIT :l"
    stmt = sa.text(sql)
    if expanding:
        stmt = stmt.bindparams(*(bindparam(n, expanding=True) for n in expanding))
    with engine.begin() as c:
        rows = c.execute(stmt, params).mappings().all()
    if not rows:
        return {"status": "DONE", "done": 0, "error": None}
    with engine.begin() as c:
        batch = get_or_create_batch(c, "document_pdf", {"mode": "pending", "n": len(rows)})
    done = 0
    failures: list[tuple[int, int]] = []  # 毒行台账 (instanceid, bytes)
    status, error = "DONE", None
    try:
        for r in rows:
            # 只传 instanceid——实证(2026-12-17)带 uploadInfoDetailId 会被服务端 404;
            # stem 按 udid 命名(2026-12-21: uid 命名与文档 pipeline 的 udid 命名空间
            # 重叠互覆, 实证受损 10 份分红公告 document_pdf/1596107.pdf 案例)
            try:
                ensure_bulletin_pdf(engine, client, store, settings, batch["BATCH_ID"],
                                    r["udid"], r["uid"], r["udate"], stem=r["udid"])
            except BadPdfError as e:  # 毒行: 重下 1 次后仍校验失败, 不中止批次
                log.error("bad pdf instanceid=%s (%d bytes) after retry", e.uid, e.nbytes)
                failures.append((e.uid, e.nbytes))
                continue
            done += 1
    except Exception as e:  # noqa: BLE001 — EidFetchError 等, 网络层已重试过, 中止本批
        status, error = "FAILED", str(e)[:1000]
        log.exception("pdf_backlog aborted, batch %s", batch["BATCH_ID"])
    finally:
        if failures and status == "DONE":  # 毒行信号; FAILED 时异常摘要优先
            note = "; ".join(f"instanceid={u} {n}B" for u, n in failures)
            error = f"invalid docs skipped: {note[:900]}"
        try:  # 终态写出: 计数 + 状态; 失败不外抛、不掩盖原结果
            with engine.begin() as c:
                update_batch_cursor(c, batch["BATCH_ID"], None, rows_done=done,
                                    requests_done=len(rows))
                finish_batch(c, batch["BATCH_ID"], status, error)
        except Exception:  # noqa: BLE001
            log.exception("finish failed for batch %s", batch["BATCH_ID"])
    return {"status": status, "done": done, "error": error}
