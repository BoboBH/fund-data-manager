"""PDF 公告归档采集(backlog 型)。domain=document_pdf。

扫描 eid_bulletin 待下载行(TABLE_NAME='PDF' 且 PDF_PATH 为空且 UPLOAD_INFO_ID
非空), 逐条下载 → 三重校验(%PDF 魔数 / 最小体积 / fitz 可开且页数>0)
→ RawStore 归档 → eid_raw_fetch_catalog 登记(每下载文件一行, ODKU 幂等)
→ 回填 eid_bulletin.PDF_PATH。批次经 get_or_create_batch 簿记, 结束置 DONE。

校验失败的行重下 1 次后放弃并 log.error: 不归档/不登记/不回填, 待下次扫描
自然重试。与其他 PagedCollector 不同, 本采集器无翻页游标, 以 bulletin 为
待办队列(backlog), limit 控制单批下载量。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging

import fitz
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import insert

from funddm.db.dao import get_or_create_batch, finish_batch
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


def pdf_backlog(engine, client, data_root: str, settings, limit: int = 200) -> int:
    """扫描待下载公告(TABLE_NAME='PDF' 且 PDF_PATH 空且 UPLOAD_INFO_ID 非空),
    下载→三重校验→归档→登记→回填。返回成功归档数。"""
    store = RawStore(data_root)
    with engine.begin() as c:
        rows = c.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID udid, UPLOAD_INFO_ID uid, UPLOAD_DATE udate "
            "FROM eid_bulletin WHERE TABLE_NAME='PDF' AND PDF_PATH IS NULL "
            "AND UPLOAD_INFO_ID IS NOT NULL ORDER BY ID LIMIT :l"), {"l": limit}).mappings().all()
    if not rows:
        return 0
    with engine.begin() as c:
        batch = get_or_create_batch(c, "document_pdf", {"mode": "pending", "n": len(rows)})
    done = 0
    for r in rows:
        params = {"instanceid": r["uid"], "uploadInfoDetailId": r["udid"]}
        res = client.get(ENDPOINTS["pdf"], params)
        ok = validate_pdf(res.content)
        if not ok:  # 校验失败重下 1 次
            res = client.get(ENDPOINTS["pdf"], params)
            ok = validate_pdf(res.content)
        if not ok:
            log.error("bad pdf instanceid=%s (%d bytes) after retry", r["uid"], len(res.content))
            continue
        url = settings.base_url + ENDPOINTS["pdf"]
        stored = store.save("document_pdf", f"{r['uid']}.pdf", res.content, meta={
            "url": url, "params": params, "batch_id": batch["BATCH_ID"],
            "http_status": res.status_code, "content_type": res.content_type})
        with engine.begin() as c:
            _register(c, batch["BATCH_ID"], "document_pdf", ENDPOINTS["pdf"], params,
                      url, res, stored, r["udate"])
            c.execute(sa.text("UPDATE eid_bulletin SET PDF_PATH=:p WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                      {"p": stored.rel_path, "u": r["udid"]})
        done += 1
    with engine.begin() as c:
        finish_batch(c, batch["BATCH_ID"], "DONE")
    return done
