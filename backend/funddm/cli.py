"""funddm CLI。真站操作只允许人工执行；测试不打真站。"""
import argparse
import datetime as dt
import sys
from funddm.config import get_settings
from funddm.db.engine import get_engine
from funddm.coord.ratelimit import LocalRateLimiter
from funddm.eid.client import EidClient
from funddm.raw_store import RawStore
from funddm.utils.logger import get_logger

def make_runtime(settings=None):
    s = settings or get_settings()
    engine = get_engine(s.db_url)
    limiter = LocalRateLimiter(s.min_interval, s.max_interval)

    def _on_health(domain, endpoint, ok, note):
        """EID 健康回调 → eid_endpoint_health 簿记(激活退避梯度)。独立短连接,失败不影响采集。"""
        try:
            with engine.begin() as conn:
                from funddm.db.dao import record_health
                record_health(conn, domain, endpoint, ok, note)
        except Exception:  # noqa: BLE001
            get_logger().exception("record_health failed: %s %s", domain, endpoint)

    client = EidClient(s, limiter, on_health=_on_health)
    store = RawStore(s.data_root)
    return s, engine, client, store

def main():
    ap = argparse.ArgumentParser("funddm")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("bootstrap-funds")
    p1.add_argument("--dates", nargs="+", required=True,
                    help="快照日期 YYYY-MM-DD，如最近交易日与前一交易日")
    args = ap.parse_args()
    # --dates 先验格式, 拼写错误在发出首个节流真站请求前即退出
    for d in args.dates:
        try:
            dt.datetime.strptime(d, "%Y-%m-%d")
        except ValueError:
            ap.error(f"--dates 无效日期 {d!r}，期望 YYYY-MM-DD")
    s, engine, client, store = make_runtime()
    log = get_logger()
    if args.cmd == "bootstrap-funds":
        from funddm.collectors.bootstrap import bootstrap_funds
        stats = bootstrap_funds(engine=engine, client=client, store=store, settings=s,
                                dates=args.dates)
        log.info("bootstrap result: %s", stats)
        print(stats)
    # 退出码约定(Task 16 起所有子命令沿用): 各 handler 返回含 "status" 的 stats dict, main 统一转退出码
    sys.exit(0 if stats.get("status") == "DONE" else 1)

if __name__ == "__main__":
    main()
