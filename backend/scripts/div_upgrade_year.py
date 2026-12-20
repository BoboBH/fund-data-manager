# -*- coding: utf-8 -*-
"""分红 XBRL 全年升级(2026-12-20): 12 月切片回填 id(重置台账) → 全年窗口重处理。
XBRL 优先单请求模式(prefer_xbrl); PDF 兜底自动覆盖无实例公告。
用法: python div_upgrade_year.py [预算分钟, 默认无限]"""
import sys
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import time
from funddm.cli import make_runtime
from funddm.collectors.xbrl_ids import backfill_xbrl_ids
from funddm.pipelines.dividend import dividend_pipeline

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
    st = backfill_xbrl_ids(engine, client, 'FC130050', ws, we)
    print(f'BACKFILL {ws}: xbrl={st["xbrl_rows"]} matched={st["matched"]} '
          f'ledger_reset={st["ledger_reset"]} unmatched={len(st["unmatched"])}', flush=True)

for ws, we in WINDOWS:
    if (time.time() - t0) / 60 > BUDGET_MIN:
        print(f'BUDGET stop before pipeline {ws}', flush=True)
        sys.exit(3)
    r = dividend_pipeline(engine, client, store, s, start_date=ws, end_date=we, limit=None)
    print(f'PIPELINE {ws}: status={r.get("status")} announce={r.get("announcements")} '
          f'events={r.get("events")} failed={len(r.get("failed") or [])}', flush=True)

print('=== DIV YEAR UPGRADE DONE ===', flush=True)
import pymysql
conn = pymysql.connect(host='host.docker.internal', user='root', password='123456',
                       database='funddm', cursorclass=pymysql.cursors.DictCursor)
cur = conn.cursor()
val = ('SHARE_NAV IS NOT NULL OR TOTAL_NAV IS NOT NULL OR ASSET_NAV IS NOT NULL '
       'OR GAIN_PER IS NOT NULL OR GAIN_PER_WAN IS NOT NULL OR SEVEN_DAY_YIELD IS NOT NULL')
cur.execute(f"SELECT COUNT(*) n, SUM(PER_UNIT_AMOUNT IS NULL) nullpu, "
            f"SUM(CONFIDENCE='HIGH') h, SUM(SOURCE_TYPE='XBRL') x, SUM(NOT ({val})) allnull "
            f"FROM eid_event_dividend d JOIN eid_bulletin b ON b.UPLOAD_INFO_DETAIL_ID=d.ANNOUNCE_DETAIL_ID "
            f"WHERE b.UPLOAD_DATE >= '2026-01-01'")
r = cur.fetchone()
print(f'SENTINEL: 2026 分红行={r["n"]} NULL={r["nullpu"]} HIGH={r["h"]} XBRL={r["x"]} 全NULL={r["allnull"]}', flush=True)
conn.close()
print('=== ALL OK ===', flush=True)
