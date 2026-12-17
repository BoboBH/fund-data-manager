from __future__ import annotations
import abc, datetime as dt, hashlib, json, logging
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import insert
from funddm.db.models import t_raw_fetch, t_crawl_batch
from funddm.raw_store import RawStore

log = logging.getLogger("funddm.collectors")

class PagedCollector(abc.ABC):
    """模板：建批 → 逐页(登记→落盘→处理→游标) → 终态。子类实现 scope/fetch_page/handle_page。

    约定：fetch_page 里记录 self._last_params = params（供登记 PARAM_JSON/PARAM_SHA256）。
    """
    domain = ""
    endpoint = ""

    def __init__(self, client, store: RawStore, engine: sa.Engine, settings):
        self.client, self.store, self.engine = client, store, engine
        self.settings = settings
        self.batch_id: str | None = None
        self.log = logging.getLogger(f"funddm.{self.domain}")

    @abc.abstractmethod
    def scope(self) -> dict: ...

    @abc.abstractmethod
    def fetch_page(self, cursor: dict | None) -> tuple[dict, dict | None]:
        """返回 (payload, next_cursor)。next_cursor=None 表示结束。"""

    @abc.abstractmethod
    def handle_page(self, payload: dict, page_meta: dict) -> None:
        """page_meta: {fetch_id, cursor, rel_path}。业务入库在此。"""

    def data_date(self, payload: dict, cursor: dict) -> str | None:
        return None

    def relkey(self, payload: dict, cursor: dict) -> str:
        return f"page_{(cursor or {}).get('start', 0):06d}.json"

    def run(self, resume: bool = True) -> dict:
        from funddm.db.dao import is_backed_off
        stats = {"requests": 0, "rows": 0, "status": "DONE", "error": None}
        if is_backed_off(self.engine, self.domain, self.endpoint):
            self.log.warning("endpoint in backoff window, skip: %s", self.endpoint)
            stats["status"] = "SKIPPED_BACKOFF"
            return stats
        batch = None
        try:
            with self.engine.begin() as conn:
                batch = self._get_or_create_batch(conn, resume)
                cursor = json.loads(batch["CURSOR_JSON"]) if batch["CURSOR_JSON"] else None
            while True:
                payload, nxt = self.fetch_page(cursor)
                n_rows = len(payload.get("aaData") or [])
                rel = self.relkey(payload, cursor)
                with self.engine.begin() as conn:
                    fetch_id = self._record_and_store(conn, payload, cursor, rel)
                    self.handle_page(payload, {"fetch_id": fetch_id, "cursor": cursor,
                                               "rel_path": f"{self.domain}/{rel}"})
                    stats["rows"] += n_rows
                    stats["requests"] += 1
                    cursor = nxt
                    self._update_cursor(conn, batch["BATCH_ID"], cursor,
                                        stats["rows"], stats["requests"])
                if nxt is None:
                    break
        except Exception as e:
            stats.update(status="FAILED", error=str(e))
            log.exception("batch failed")
        if batch is not None:
            with self.engine.begin() as conn:
                self._finish(conn, batch["BATCH_ID"], stats)
        return stats

    def _record_and_store(self, conn, payload: dict, cursor, relkey: str) -> int:
        params = getattr(self, "_last_params", {}) or {}
        content = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        stored = self.store.save(self.domain, relkey, content, meta={
            "url": self.settings.base_url + self.endpoint, "params": params,
            "batch_id": self.batch_id, "http_status": 200, "content_type": "application/json"})
        param_sha = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
        stmt = insert(t_raw_fetch).values(
            BATCH_ID=self.batch_id, DOMAIN=self.domain, ENDPOINT=self.endpoint,
            PARAM_JSON=json.dumps(params, ensure_ascii=False), PARAM_SHA256=param_sha,
            URL=self.settings.base_url + self.endpoint,
            HTTP_STATUS=200, CONTENT_TYPE="application/json", CONTENT_BYTES=len(content),
            CONTENT_SHA256=stored.sha256, RAW_PATH=stored.rel_path, META_PATH=stored.meta_path,
            DATA_DATE=self.data_date(payload, cursor), FETCHED_AT=dt.datetime.now())
        conn.execute(stmt.on_duplicate_key_update(
            HTTP_STATUS=200, CONTENT_BYTES=len(content), CONTENT_SHA256=stored.sha256,
            RAW_PATH=stored.rel_path, META_PATH=stored.meta_path, ERROR_MSG=None))
        row = conn.execute(sa.select(t_raw_fetch.c.ID).where(
            t_raw_fetch.c.DOMAIN == self.domain, t_raw_fetch.c.PARAM_SHA256 == param_sha,
            t_raw_fetch.c.BATCH_ID == self.batch_id)).scalar()
        return int(row)

    def _get_or_create_batch(self, conn, resume):
        from funddm.db.dao import get_or_create_batch
        b = get_or_create_batch(conn, self.domain, self.scope())
        self.batch_id = b["BATCH_ID"]
        return b

    def _update_cursor(self, conn, batch_id, cursor, rows_done, requests_done):
        from funddm.db.dao import update_batch_cursor
        update_batch_cursor(conn, batch_id, cursor, rows_done, requests_done)

    def _finish(self, conn, batch_id, stats):
        from funddm.db.dao import finish_batch
        finish_batch(conn, batch_id, stats["status"] if stats["status"] != "SKIPPED_BACKOFF" else "PAUSED",
                     stats["error"])
