from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging

from sqlalchemy import func, select
from sqlalchemy.dialects.mysql import insert

from funddm.db.models import t_crawl_batch, t_endpoint_health

log = logging.getLogger("funddm.dao")

_CHUNK = 500


def insert_rows(conn, table, rows: list[dict], update_cols: list[str]) -> None:
    """批量幂等 upsert（ON DUPLICATE KEY UPDATE）。rows 为空直接返回；每 500 行一批。

    多行 VALUES 的列集取自该批首行 dict, 后续行多出的键会被 SQLAlchemy 静默丢弃、
    缺失的键会报错。故先按全部行的键并集(保持首见顺序)归一化, 缺失键补 None,
    使列集与 chunk 边界无关。update_cols 提及但所有行都缺的键同样就地补 None
    (ODKU 安全网: INSERT 列表缺列时 new.列 别名无法解析, 1054)。
    注意: 缺键补 None 会就地修改调用方传入的 row dict — 内部调用方均为
    临时构造的 dict, 可接受。
    """
    if not rows:
        return
    needed = set(update_cols)
    for r in rows:
        missing = needed - r.keys()
        for k in missing:
            r[k] = None  # ODKU 安全网: update 列全行缺键 → INSERT 列表缺列 → 别名解析失败
    keys: list[str] = []
    seen: set[str] = set()
    for r in rows:
        for k in r:
            if k not in seen:
                seen.add(k)
                keys.append(k)
    norm = [{k: r.get(k) for k in keys} for r in rows]
    for i in range(0, len(norm), _CHUNK):
        chunk = norm[i:i + _CHUNK]
        stmt = insert(table).values(chunk)
        # MySQL 8.0.20+ 弃用 VALUES(); SQLAlchemy 2.1 MySQL 方言暂无 row-alias 替代, 保留现行写法
        update = {c: stmt.inserted[c] for c in update_cols}
        conn.execute(stmt.on_duplicate_key_update(**update))


def get_or_create_batch(conn, domain: str, scope: dict) -> dict:
    """取/建采集批次。任何已见 (domain, scope) 均复用同一行：
    RUNNING/PAUSED/FAILED 走显式续采(保留游标)；DONE 走 ODKU 重激活并清零簿记。

    注意: scope 必须键序稳定——dict 由 sort_keys 保证；scope 内若含 list,
    顺序敏感, 调用方须自行预排序, 否则视为不同 scope。
    返回整行 dict（含 BATCH_ID/CURSOR_JSON/STATUS 等）。
    """
    scope_json = json.dumps(scope, ensure_ascii=False, sort_keys=True)
    scope_sha = hashlib.sha256(scope_json.encode("utf-8")).hexdigest()
    row = conn.execute(select(t_crawl_batch).where(
        t_crawl_batch.c.DOMAIN == domain,
        t_crawl_batch.c.SCOPE_SHA256 == scope_sha)).mappings().first()
    if row and row["STATUS"] in ("RUNNING", "PAUSED", "FAILED"):
        log.info("reuse batch %s (prev status=%s)", row["BATCH_ID"], row["STATUS"])
        conn.execute(t_crawl_batch.update().where(t_crawl_batch.c.ID == row["ID"]).values(
            STATUS="RUNNING", ERROR_MSG=None))
        return {**dict(row), "STATUS": "RUNNING", "ERROR_MSG": None}
    now = dt.datetime.now()
    today = now.strftime("%Y%m%d")
    n = conn.execute(select(func.count()).select_from(t_crawl_batch).where(
        t_crawl_batch.c.BATCH_ID.like(f"{today}_{domain}%"))).scalar()
    # 序号空间按 domain 共享, 从 count+1 起步, 被其他 scope 占用的序号顺延跳过,
    # 避免顺序重跑时 ODKU 误伤他人行(并发真冲突仍由下方回读守卫兜底)
    while True:
        batch_id = f"{today}_{domain}_{n + 1:03d}"
        occupied = conn.execute(select(t_crawl_batch.c.SCOPE_SHA256).where(
            t_crawl_batch.c.BATCH_ID == batch_id)).scalar()
        if occupied is None or occupied == scope_sha:
            break
        n += 1
    conn.execute(insert(t_crawl_batch).values(
        BATCH_ID=batch_id, DOMAIN=domain, SCOPE_JSON=scope_json, SCOPE_SHA256=scope_sha,
        PRIORITY=100, STATUS="RUNNING", CURSOR_JSON=None, STARTED_AT=now,
    ).on_duplicate_key_update(
        # BATCH_ID 或 (DOMAIN, SCOPE_SHA256) 任一唯一键冲突: DONE 旧行重激活, 簿记清零
        STATUS="RUNNING", STARTED_AT=now, FINISHED_AT=None, ERROR_MSG=None,
        CURSOR_JSON=None, ROWS_DONE=0, REQUESTS_DONE=0))
    # 回读: 新建行按新 BATCH_ID; DONE 重激活经 SCOPE 唯一键命中旧行(BATCH_ID 保持旧值)则按 scope 回读
    created = conn.execute(select(t_crawl_batch).where(
        t_crawl_batch.c.BATCH_ID == batch_id)).mappings().first()
    if created is None:
        created = conn.execute(select(t_crawl_batch).where(
            t_crawl_batch.c.DOMAIN == domain,
            t_crawl_batch.c.SCOPE_SHA256 == scope_sha)).mappings().first()
    if created is None:
        raise RuntimeError(f"batch insert did not persist: {batch_id}")
    if created["SCOPE_SHA256"] != scope_sha:
        raise RuntimeError(f"BATCH_ID collision: {batch_id} belongs to another scope")
    return dict(created)


def update_batch_cursor(conn, batch_id: str, cursor: dict | None,
                        rows_done: int, requests_done: int) -> None:
    conn.execute(t_crawl_batch.update().where(t_crawl_batch.c.BATCH_ID == batch_id).values(
        CURSOR_JSON=json.dumps(cursor, ensure_ascii=False) if cursor else None,
        ROWS_DONE=rows_done, REQUESTS_DONE=requests_done))


def finish_batch(conn, batch_id: str, status: str, error: str | None = None) -> None:
    if error and len(error) > 1000:  # ERROR_MSG VARCHAR(1024), 截断防溢出
        error = error[:1000]
    conn.execute(t_crawl_batch.update().where(t_crawl_batch.c.BATCH_ID == batch_id).values(
        STATUS=status, FINISHED_AT=dt.datetime.now(), ERROR_MSG=error))


def record_health(conn, domain: str, endpoint: str, ok: bool, note: str | None) -> None:
    """端点健康簿记：成功清零失败计数；失败按 30s→5m→30m 梯度设 BACKOFF_UNTIL。"""
    now = dt.datetime.now()
    row = conn.execute(select(t_endpoint_health).where(
        t_endpoint_health.c.DOMAIN == domain,
        t_endpoint_health.c.ENDPOINT == endpoint)).mappings().first()
    if ok:
        fails = 0
        values = {"LAST_SUCCESS_AT": now, "CONSECUTIVE_FAILURES": 0, "BACKOFF_UNTIL": None,
                  "NOTES": (note or "")[:500]}
    else:
        fails = (row["CONSECUTIVE_FAILURES"] if row else 0) + 1
        ladder = [30, 300, 1800]
        values = {"LAST_FAILURE_AT": now, "CONSECUTIVE_FAILURES": fails,
                  "BACKOFF_UNTIL": now + dt.timedelta(seconds=ladder[min(fails, 3) - 1]),
                  "NOTES": (note or "")[:500]}
    if row:
        conn.execute(t_endpoint_health.update().where(
            t_endpoint_health.c.ID == row["ID"]).values(**values))
    else:
        conn.execute(insert(t_endpoint_health).values(
            DOMAIN=domain, ENDPOINT=endpoint, **values))


def is_backed_off(engine, domain: str, endpoint: str) -> bool:
    from funddm.db.engine import get_engine
    eng = engine or get_engine()
    with eng.connect() as conn:
        until = conn.execute(select(t_endpoint_health.c.BACKOFF_UNTIL).where(
            t_endpoint_health.c.DOMAIN == domain,
            t_endpoint_health.c.ENDPOINT == endpoint)).scalar()
    return bool(until and until > dt.datetime.now())
