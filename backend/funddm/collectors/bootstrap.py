from __future__ import annotations
import logging
from funddm.collectors.nav_snapshot import NavSnapshotCollector

log = logging.getLogger("funddm.bootstrap")

def bootstrap_funds(engine, client, store, settings, dates: list[str]) -> dict:
    """引导：对每个日期跑一次快照采集（第一个日期=最近交易日，第二个=D-1 补 QDII 延迟披露漏）。"""
    stats = {"dates_done": 0, "status": "DONE", "error": None}
    for d in dates:
        col = NavSnapshotCollector(client=client, store=store, engine=engine,
                                   settings=settings, mode="snapshot")
        r = col.run_with_date(d)
        if r["status"] != "DONE":
            stats.update(status="FAILED",
                         error=f"{d}: status={r.get('status')} error={r.get('error')}")
            break
        stats["dates_done"] += 1
        log.info("bootstrap %s done: %s", d, r)
    return stats
