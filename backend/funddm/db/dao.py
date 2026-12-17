from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging

from sqlalchemy import func, select
from sqlalchemy.dialects.mysql import insert

from funddm.db.models import t_crawl_batch

log = logging.getLogger("funddm.dao")


def insert_rows(conn, table, rows: list[dict], update_cols: list[str]) -> None:
    """批量幂等 upsert（ON DUPLICATE KEY UPDATE）。rows 为空直接返回；每 500 行一批。

    多行 VALUES 时 stmt.inserted[c] 渲染为 VALUES(c)，MySQL 会按冲突行逐一取新值；
    冲突判定依赖 DDL 层唯一键（alembic 维护），本函数不重复声明。
    """
    if not rows:
        return
    for i in range(0, len(rows), 500):
        chunk = rows[i:i + 500]
        stmt = insert(table).values(chunk)
        update = {c: stmt.inserted[c] for c in update_cols}
        conn.execute(stmt.on_duplicate_key_update(**update))


def get_or_create_batch(conn, domain: str, scope: dict) -> dict:
    """同 (DOMAIN, SCOPE_SHA256) 且状态可续(RUNNING/PAUSED/FAILED)则复用(断点续采)；否则建新批次。

    返回整行 dict（含 BATCH_ID/CURSOR_JSON/STATUS 等）。
    """
    scope_json = json.dumps(scope, ensure_ascii=False, sort_keys=True)
    scope_sha = hashlib.sha256(scope_json.encode("utf-8")).hexdigest()
    row = conn.execute(select(t_crawl_batch).where(
        t_crawl_batch.c.DOMAIN == domain,
        t_crawl_batch.c.SCOPE_SHA256 == scope_sha)).mappings().first()
    if row and row["STATUS"] in ("RUNNING", "PAUSED", "FAILED"):
        conn.execute(t_crawl_batch.update().where(t_crawl_batch.c.ID == row["ID"]).values(
            STATUS="RUNNING", ERROR_MSG=None))
        return {**dict(row), "STATUS": "RUNNING", "ERROR_MSG": None}
    today = dt.date.today().strftime("%Y%m%d")
    n = conn.execute(select(func.count()).select_from(t_crawl_batch).where(
        t_crawl_batch.c.BATCH_ID.like(f"{today}_{domain}%"))).scalar()
    batch_id = f"{today}_{domain}_{n + 1:03d}"
    conn.execute(insert(t_crawl_batch).values(
        BATCH_ID=batch_id, DOMAIN=domain, SCOPE_JSON=scope_json, SCOPE_SHA256=scope_sha,
        PRIORITY=100, STATUS="RUNNING", CURSOR_JSON=None,
        STARTED_AT=dt.datetime.now()).on_duplicate_key_update(STATUS="RUNNING"))
    # 回读整行，保证返回值字段完整（含 STATUS）且与库内一致
    created = conn.execute(select(t_crawl_batch).where(
        t_crawl_batch.c.BATCH_ID == batch_id)).mappings().one()
    return dict(created)


def update_batch_cursor(conn, batch_id: str, cursor: dict | None,
                        rows_done: int, requests_done: int) -> None:
    conn.execute(t_crawl_batch.update().where(t_crawl_batch.c.BATCH_ID == batch_id).values(
        CURSOR_JSON=json.dumps(cursor, ensure_ascii=False) if cursor else None,
        ROWS_DONE=rows_done, REQUESTS_DONE=requests_done))


def finish_batch(conn, batch_id: str, status: str, error: str | None = None) -> None:
    conn.execute(t_crawl_batch.update().where(t_crawl_batch.c.BATCH_ID == batch_id).values(
        STATUS=status, FINISHED_AT=dt.datetime.now(), ERROR_MSG=error))
