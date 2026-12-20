# -*- coding: utf-8 -*-
"""经理变更全年 XBRL 升级(2026-12-20): 全年 id 回填(重置台账) → 逐月窗口重处理。
三列模型(xbrl_manager_parser)首次在真实数据上激活; PDF 兜底覆盖无实例公告。
含 4/5 月缺口补齐(与升级同轮完成)。用法: python mc_xbrl_upgrade.py [预算分钟]"""
import sys
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import time
from funddm.cli import make_runtime
from funddm.collectors.xbrl_ids import backfill_xbrl_ids
from funddm.pipelines.manager_change import manager_change_pipeline

BUDGET_MIN = float(sys.argv[1]) if len(sys.argv) > 1 else 10**6
WINDOWS = [('2026-01-01', '2026-01-31'), ('2026-02-01', '2026-02-28'),
           ('2026-03-01', '2026-03-31'), ('2026-04-01', '2026-04-30'),
           ('2026-05-01', '2026-05-31'), ('2026-06-01', '2026-06-30'),
           ('2026-07-01', '2026-07-31'), ('2026-08-01', '2026-08-31'),
           ('2026-09-01', '2026-09-30'), ('2026-10-01', '2026-10-31'),
           ('2026-11-01', '2026-11-30'), ('2026-12-01', '2026-12-18')]

s, engine, client, store = make_runtime()
t0 = time.time()

for ws, we in WINDOWS:
    if (time.time() - t0) / 60 > BUDGET_MIN - 5:
        print(f'BUDGET stop before backfill {ws}', flush=True)
        sys.exit(3)
    st = backfill_xbrl_ids(engine, client, 'FC100050', ws, we)
    print(f'BACKFILL {ws}: xbrl={st["xbrl_rows"]} matched={st["matched"]} '
          f'ledger_reset={st["ledger_reset"]} unmatched={len(st["unmatched"])}', flush=True)

grand = {"runs": 0, "processed": 0, "high": 0, "medium": 0, "low": 0, "xbrl": 0, "failed": 0}
for ws, we in WINDOWS:
    if (time.time() - t0) / 60 > BUDGET_MIN:
        print(f'BUDGET stop before pipeline {ws}', flush=True)
        sys.exit(3)
    for it in range(1, 30):
        if (time.time() - t0) / 60 > BUDGET_MIN:
            print(f'BUDGET stop in pipeline {ws} iter{it}', flush=True)
            sys.exit(3)
        r = manager_change_pipeline(engine, client, store, s, days=0,
                                    start_date=ws, end_date=we, limit=500)
        processed = r.get("processed", 0)
        failed = len(r.get("failed") or [])
        for k in ("processed", "high", "medium", "low"):
            grand[k] += r.get(k, 0) or 0
        grand["failed"] += failed
        grand["runs"] += 1
        print(f'WINDOW {ws} iter{it}: status={r.get("status")} announce={r.get("announcements")} '
              f'processed={processed} high={r.get("high")} medium={r.get("medium")} '
              f'failed={failed} cum={grand}', flush=True)
        if processed == 0:
            break

print('=== MC YEAR UPGRADE DONE ===', grand, flush=True)
import pymysql
conn = pymysql.connect(host='host.docker.internal', user='root', password='123456',
                       database='funddm', cursorclass=pymysql.cursors.DictCursor)
cur = conn.cursor()
cur.execute("SELECT COUNT(*) n, SUM(SOURCE_KIND='XBRL') x, SUM(CONFIDENCE='HIGH') h, "
            "SUM(CONFIDENCE='MEDIUM') m FROM eid_fund_manager_change_ann WHERE ANNOUNCE_DATE >= '2026-01-01'")
r = cur.fetchone()
print(f'SENTINEL: 2026 ann={r["n"]} XBRL源={r["x"]} HIGH={r["h"]} MEDIUM={r["m"]}', flush=True)
cur.execute("SELECT COUNT(*) n FROM eid_bulletin WHERE REPORT_CODE='FC100050'")
print(f'SENTINEL: bulletin FC100050={cur.fetchone()["n"]}', flush=True)
conn.close()
print('=== ALL OK ===', flush=True)
