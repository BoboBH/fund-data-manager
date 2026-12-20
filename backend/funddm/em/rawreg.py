"""天天基金 pipeline 共用: raw 落盘 + eid_raw_fetch_catalog 登记(页事务内调用)。

幂等键 (DOMAIN, BATCH_ID, PARAM_SHA256): 参数含固定 dt=0(dt=1 实证 2026-12-20,
服务端忽略该缓存击穿参数), 同页跨次运行 PARAM_SHA256 稳定 → 目录 ODKU 不增殖。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json

from sqlalchemy.dialects.mysql import insert

from funddm.db.models import t_raw_fetch


def register_page(conn, store, batch_id: str, domain: str, endpoint: str,
                  params: dict, res, data_date, relkey: str) -> str:
    """res: EmFetchResult(content/status_code/content_type/url)。返回 RAW_PATH。"""
    stored = store.save(domain, relkey, res.content, meta={
        "url": res.url, "params": params, "batch_id": batch_id,
        "http_status": res.status_code, "content_type": res.content_type})
    param_json = json.dumps(params, ensure_ascii=False, sort_keys=True)
    param_sha = hashlib.sha256(param_json.encode("utf-8")).hexdigest()
    stmt = insert(t_raw_fetch).values(
        BATCH_ID=batch_id, DOMAIN=domain, ENDPOINT=endpoint,
        PARAM_JSON=param_json, PARAM_SHA256=param_sha, URL=res.url,
        HTTP_STATUS=res.status_code, CONTENT_TYPE=res.content_type,
        CONTENT_BYTES=len(res.content), CONTENT_SHA256=stored.sha256,
        RAW_PATH=stored.rel_path, META_PATH=stored.meta_path,
        DATA_DATE=data_date, FETCHED_AT=dt.datetime.now())
    conn.execute(stmt.on_duplicate_key_update(
        HTTP_STATUS=res.status_code, CONTENT_BYTES=len(res.content),
        CONTENT_SHA256=stored.sha256, RAW_PATH=stored.rel_path,
        META_PATH=stored.meta_path, ERROR_MSG=None))
    return stored.rel_path
