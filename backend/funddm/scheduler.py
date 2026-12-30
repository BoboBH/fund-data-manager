"""容器内常驻定时调度器: 三条串行链 + 上交所交易日历 + 全局单飞行避让。

链(全部 Asia/Shanghai, 串行——前一任务成功/失败退出后才 start 下一个):
- 22:00 em_div_split: em_div_daily(10) → em_split_daily(10)   (T±7 分红拆分窗口)
- 23:00 nav_eid_em:   nav_catchup(T-1..T, keep-going) → em_nav_daily(T) → em_nav_daily(T-1)
- 05:00 nav_eid_em:   nav_catchup(T-2..T-1, keep-going) → em_nav_daily(T-1) → em_nav_daily(T-2)
  (EID 净值走 nav_more 单日循环 ~14分钟/日, 快照端点钳20行/页4小时/日已弃用于日常)
- 07:00/19:00 bulletin: bulletin_daily(T-2/T-1/T 三单日)  (公告索引全类型码, 一切事件流的根;
                      一天两次=当日公告当晚入库+07:00 轮异常页被 19:00 轮自动自愈)
- 08:00 mgr_change:   manager_change_pipeline(days=10)  (经理变更公告 T-10 窗口)
- 10:00 gaiyao:       gaiyao_pipeline(days=10)          (概要更新公告 T-10 窗口)
- 12:00 subs:         subs_pipeline(days=10)            (申赎公告 FC190090/100/110 三类)
  (EM 全量净值惯例 T+1 晚才齐, 双日拉保证收敛; T=最近交易日, chinese_calendar
  工作日−法定假日口径, 库数据未覆盖年份回退"工作日即交易日"并告警——节假日
  误判后果仅是多拉一次空快照, 无害)

触发时若单飞行被占(其他任务在跑)→ 60s 间隔等待至 max_busy_s(默认30分钟),
仍占则该任务记 SKIPPED_BUSY 链继续。单任务 FAILED 不中断链(失败隔离)。
成败判定沿用项目口径: 进程退出后读日志末行 stats JSON 的 status 字段
(EXIT_CODE 恒 null)。漏触发(容器重启错过时点)不补跑过期任务
(misfire_grace_time=6h, 宿主机休眠唤醒后仍补跑)。FUND_DM_SCHEDULER=1 时随 app startup 启动。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

log = logging.getLogger("funddm.scheduler")

TZ = "Asia/Shanghai"


# ---- 上交所交易日历 ----

def _is_trading_day(d: dt.date) -> bool:
    """交易日=周一~周五且非法定假日(补班周六is_workday=True但股市不开, 用 is_holiday)。"""
    if d.weekday() >= 5:
        return False
    try:
        from chinese_calendar import is_holiday
        return not is_holiday(d)
    except (ImportError, NotImplementedError, ValueError):
        # 库数据未覆盖该年份/未安装 → 回退工作日口径
        return True


def latest_trading_day(ref: dt.date, strict_before: bool = False) -> dt.date:
    """≤ref(或严格早于 ref)的最近交易日。"""
    d = ref - dt.timedelta(days=1) if strict_before else ref
    guard = 0
    while not _is_trading_day(d):
        d -= dt.timedelta(days=1)
        guard += 1
        if guard > 400:  # 日历数据损坏护栏
            raise RuntimeError(f"no trading day found near {ref}")
    return d


def _prev(d: dt.date) -> dt.date:
    return latest_trading_day(d, strict_before=True)


# ---- 链参数计算(now 的 date 口径) ----

def nav_day_2300(today: dt.date) -> dt.date:
    return latest_trading_day(today)


def nav_day_0500(today: dt.date) -> dt.date:
    return latest_trading_day(today, strict_before=True)


def _cd(d: dt.date) -> dict:
    return {"start": f"{d:%Y-%m-%d}", "end": f"{d:%Y-%m-%d}"}


def _day_offset(today: dt.date, n: int) -> dt.date:
    """自然日偏移(公告索引按自然日扫描: 周末也有披露, 不用交易日历)。"""
    return today + dt.timedelta(days=n)


def _em_date_2300(today: dt.date) -> dict:
    return {"date": f"{latest_trading_day(today):%Y-%m-%d}"}


def _em_date_2300_prev(today: dt.date) -> dict:
    return {"date": f"{_prev(latest_trading_day(today)):%Y-%m-%d}"}


def _em_date_0500(today: dt.date) -> dict:
    return {"date": f"{latest_trading_day(today, strict_before=True):%Y-%m-%d}"}


def _em_date_0500_prev(today: dt.date) -> dict:
    return {"date": f"{_prev(latest_trading_day(today, strict_before=True)):%Y-%m-%d}"}


# ---- 调度链定义 ----

CHAINS: list[dict] = [
    {"name": "em_div_split_2200",
     "cron": {"hour": 22, "minute": 0},
     "jobs": [{"task": "em_div_daily", "params": {"lookback": 10}},
              {"task": "em_split_daily", "params": {"lookback": 10}}]},
    {"name": "nav_eid_em_2300",
     "cron": {"hour": 23, "minute": 0},
     "jobs": [{"task": "nav_catchup", "keep_going": True,
               "params_fn": lambda today: {"start": f"{_prev(nav_day_2300(today)):%Y-%m-%d}",
                                           "end": f"{nav_day_2300(today):%Y-%m-%d}"}},
              {"task": "em_nav_daily", "params_fn": _em_date_2300},
              {"task": "em_nav_daily", "params_fn": _em_date_2300_prev}]},
    {"name": "nav_eid_em_0500",
     "cron": {"hour": 5, "minute": 0},
     "jobs": [{"task": "nav_catchup", "keep_going": True,
               "params_fn": lambda today: {"start": f"{_prev(nav_day_0500(today)):%Y-%m-%d}",
                                           "end": f"{nav_day_0500(today):%Y-%m-%d}"}},
              {"task": "em_nav_daily", "params_fn": _em_date_0500},
              {"task": "em_nav_daily", "params_fn": _em_date_0500_prev}]},
    {"name": "bulletin_index",
     "cron": {"hour": "7,19", "minute": 0},  # 一天两次: 当日公告当晚入库+异常页自愈
     "jobs": [{"task": "bulletin_daily", "params_fn": lambda today: _cd(latest_trading_day(today, strict_before=False) - dt.timedelta(days=2) if False else _day_offset(today, -2))},
              {"task": "bulletin_daily", "params_fn": lambda today: _cd(_day_offset(today, -1))},
              {"task": "bulletin_daily", "params_fn": lambda today: _cd(today)}]},
    {"name": "manager_change_0800",
     "cron": {"hour": 8, "minute": 0},
     "jobs": [{"task": "manager_change_pipeline", "params": {"days": 10}}]},
    {"name": "gaiyao_1000",
     "cron": {"hour": 10, "minute": 0},
     "jobs": [{"task": "gaiyao_pipeline", "params": {"days": 10}}]},
    {"name": "dividend_1115",
     "cron": {"hour": "11,15", "minute": 0},  # 一天两次: EID分红公告增量(FC130050/60;
     # 公告由 bulletin 07:00/19:00 入库, 11:00/15:00 解析兜住当日与隔夜积压)
     "jobs": [{"task": "dividend_pipeline", "params": {"days": 10}}]},
    {"name": "subs_1200",
     "cron": {"hour": 12, "minute": 0},
     "jobs": [{"task": "subs_pipeline", "params": {"days": 10}}]},
]


# ---- 链执行 ----

def _default_runner(engine, task, params) -> dict:
    from funddm.task_runner import start_task
    return start_task(engine, task, params)


def parse_stats_from_log_tail(tail: str) -> dict | None:
    """日志尾部找末条 stats 字典行并解析。CLI 打印的是 Python dict repr
    (单引号), 必须 ast.literal_eval——json.loads 只认双引号必失败。"""
    import ast
    for line in reversed([l for l in tail.splitlines() if l.strip()]):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                return ast.literal_eval(s)
            except (ValueError, SyntaxError, MemoryError):
                continue
    return None


def _default_poller(engine, task, handle: dict, timeout_s: float = 2700,
                    sleep=time.sleep) -> dict:
    """轮询任务退出并读日志末行 stats(status 字段为准, EXIT_CODE 恒 null)。"""
    from funddm.task_runner import task_status, tail_log
    waited = 0.0
    while True:
        runs = task_status(engine, task)
        run = next((r for r in runs if r["run_id"] == handle["run_id"]), None)
        if run and run["FINISHED_AT"] is not None:
            break
        if waited >= timeout_s:
            return {"status": "FAILED_TIMEOUT", "log": handle.get("log", "")}
        sleep(15)
        waited += 15
    stats = parse_stats_from_log_tail(tail_log(handle["log"], tail=8))
    return {"status": (stats or {}).get("status", "UNKNOWN"), "log": handle["log"]}


def run_chain(engine, jobs: list[dict], now: dt.datetime | None = None, *,
              runner=None, poller=None, sleep=time.sleep,
              max_busy_s: int = 1800, job_timeout_s: float = 2700) -> list[dict]:
    """串行执行链: 前一任务退出后才 start 下一个; 单任务失败/忙超时不中断链。

    runner(engine, task, params)→handle; poller(engine, task, handle)→{"status":...}。
    测试可注入 fake 以避开真进程/真网络。
    """
    now = now or dt.datetime.now()
    runner = runner or _default_runner
    poller = poller or (lambda e, t, h: _default_poller(e, t, h, sleep=sleep,
                                                         timeout_s=job_timeout_s))
    results: list[dict] = []
    today = now.date()
    for job in jobs:
        params = (job["params_fn"](today) if "params_fn" in job
                  else dict(job.get("params", {})))
        if job.get("keep_going"):
            params["keep_going"] = True
        waited = 0
        handle = None
        while True:
            try:
                handle = runner(engine, job["task"], params)
                break
            except RuntimeError as e:  # 全局单飞行被占
                if waited >= max_busy_s:
                    log.warning("chain job %s skipped (busy >%ds): %s",
                                job["task"], max_busy_s, e)
                    results.append({"task": job["task"], "params": params,
                                    "status": "SKIPPED_BUSY"})
                    break
                sleep(60)
                waited += 60
        if handle is None:
            continue
        verdict = poller(engine, job["task"], handle)
        results.append({"task": job["task"], "params": params, **verdict})
        if verdict["status"] != "DONE":
            log.warning("chain job %s finished non-DONE: %s (params=%s)",
                        job["task"], verdict["status"], params)
    return results


# ---- APScheduler 集成 ----

_scheduler: BackgroundScheduler | None = None


def start_scheduler(engine, enabled: bool | None = None) -> BackgroundScheduler | None:
    """FUND_DM_SCHEDULER=1 时注册三条链并启动后台调度器; 其余返回 None。"""
    global _scheduler
    enabled = (os.environ.get("FUND_DM_SCHEDULER") == "1") if enabled is None else enabled
    if not enabled:
        log.info("scheduler disabled (FUND_DM_SCHEDULER!=1)")
        return None
    _scheduler = BackgroundScheduler(timezone=TZ)
    for chain in CHAINS:
        _scheduler.add_job(
            run_chain, CronTrigger(timezone=TZ, **chain["cron"]),
            args=[engine, chain["jobs"]],
            id=chain["name"], name=chain["name"],
            # 有限宽限 6h: 宿主机深夜休眠冻结容器跨过触发点(12-29 夜实证,
            # 22/23/05 三链连失) → 唤醒后 6h 内仍补跑, 单飞行互斥保证串行消化
            misfire_grace_time=21600,
            coalesce=True, max_instances=1, replace_existing=True)
    _scheduler.start()
    log.info("scheduler started: %d chains", len(CHAINS))
    return _scheduler


def schedule_snapshot() -> list[dict]:
    """/schedules 观测: 链定义 + 下次触发时间。"""
    out = []
    for chain in CHAINS:
        nxt = None
        if _scheduler is not None:
            job = _scheduler.get_job(chain["name"])
            nxt = str(job.next_run_time) if job and job.next_run_time else None
        out.append({"name": chain["name"], "cron": chain["cron"],
                    "tasks": [j["task"] for j in chain["jobs"]], "next_run": nxt})
    return out
