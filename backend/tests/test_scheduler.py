"""调度器纯逻辑测试: 交易日历/链参数计算/串行编排(fake runner/poller, 无真站无真进程)。"""
import datetime as dt

from funddm.scheduler import (CHAINS, latest_trading_day, nav_day_0500,
                              nav_day_2300, run_chain)


# ---- 交易日历(chinese_calendar 2026 数据覆盖内; 越界年份回退工作日口径) ----

def test_latest_trading_day_weekday():
    assert latest_trading_day(dt.date(2026, 12, 21)) == dt.date(2026, 12, 21)  # 周一
    assert latest_trading_day(dt.date(2026, 12, 21), strict_before=True) == dt.date(2026, 12, 18)  # 前周五


def test_latest_trading_day_weekend():
    assert latest_trading_day(dt.date(2026, 12, 19)) == dt.date(2026, 12, 18)  # 周六→周五
    assert latest_trading_day(dt.date(2026, 12, 20)) == dt.date(2026, 12, 18)  # 周日
    assert latest_trading_day(dt.date(2026, 12, 20), strict_before=True) == dt.date(2026, 12, 18)


def test_latest_trading_day_newyear_holiday():
    # 元旦法定假日(周四): ≤口径回 12-31 周三; strict< 同
    assert latest_trading_day(dt.date(2026, 1, 1)) == dt.date(2025, 12, 31)
    assert latest_trading_day(dt.date(2026, 1, 2), strict_before=True) == dt.date(2025, 12, 31)


# ---- 链参数计算 ----

def test_nav_day_2300():
    # 23:00: T=最近交易日(≤今天)
    assert nav_day_2300(dt.date(2026, 12, 21)) == dt.date(2026, 12, 21)  # 周一晚 T=周一
    assert nav_day_2300(dt.date(2026, 12, 19)) == dt.date(2026, 12, 18)  # 周六晚 T=周五


def test_nav_day_0500():
    # 05:00: T=已完成最近交易日(严格早于今天)
    assert nav_day_0500(dt.date(2026, 12, 22)) == dt.date(2026, 12, 21)  # 周二早 T=周一
    assert nav_day_0500(dt.date(2026, 12, 21)) == dt.date(2026, 12, 18)  # 周一早 T=上周五


# ---- 调度 spec ----

def test_chains_spec():
    assert [(c["name"], c["cron"]["hour"]) for c in CHAINS] == [
        ("em_div_split_2200", 22), ("nav_eid_em_2300", 23), ("nav_eid_em_0500", 5),
        ("bulletin_index", "7,19"), ("manager_change_0800", 8), ("gaiyao_1000", 10),
        ("dividend_1115", "11,15"), ("subs_1200", 12)]
    by = {c["name"]: [j["task"] for j in c["jobs"]] for c in CHAINS}
    assert by["bulletin_index"] == ["bulletin_daily", "bulletin_daily", "bulletin_daily"]
    assert by["em_div_split_2200"] == ["em_div_daily", "em_split_daily"]
    assert by["nav_eid_em_2300"] == ["nav_catchup", "em_nav_daily", "em_nav_daily"]
    assert by["nav_eid_em_0500"] == ["nav_catchup", "em_nav_daily", "em_nav_daily"]
    assert by["manager_change_0800"] == ["manager_change_pipeline"]
    assert by["gaiyao_1000"] == ["gaiyao_pipeline"]
    assert by["dividend_1115"] == ["dividend_pipeline"]
    assert by["subs_1200"] == ["subs_pipeline"]


# ---- 守卫: 链引用任务必须已注册 ----

def test_chain_tasks_all_registered():
    """CHAINS 引用的每个任务必须在 TASK_REGISTRY 注册 —— 防调度链引用未注册
    任务(2026-12-23 实证: manager_change_0800 引用未注册的 manager_change_
    pipeline, 每天 08:00 start_task KeyError 静默失败, 仅 docker log 一行,
    无 run 记录, /schedules 照常推进 next_run)。"""
    from funddm.task_runner import TASK_REGISTRY
    missing = sorted({j["task"] for c in CHAINS for j in c["jobs"]}
                     - set(TASK_REGISTRY))
    assert missing == [], f"CHAINS 引用了未注册任务: {missing}"


# ---- 串行编排(fake runner/poller, 无进程无网络) ----

def _mk_runner(fail_tasks=(), busy_tasks=()):
    calls = []
    def runner(engine, task, params):
        if task in busy_tasks:
            raise RuntimeError(f"已有任务在运行: other(run 1) —— 单飞行互斥")
        calls.append((task, params))
        return {"run_id": len(calls), "log": f"logs/{task}.log"}
    runner.calls = calls
    return runner


def _ok_poller(engine, task, handle):
    return {"status": "DONE"}


def test_run_chain_serial_with_dates():
    calls_log = []
    def runner(engine, task, params):
        calls_log.append((task, params))
        return {"run_id": 1, "log": "x"}
    jobs = CHAINS[1]["jobs"]
    results = run_chain(None, jobs, now=dt.datetime(2026, 12, 21, 23, 0),
                        runner=runner, poller=_ok_poller, sleep=lambda s: None)
    assert [c[0] for c in calls_log] == ["nav_catchup", "em_nav_daily", "em_nav_daily"]
    # 区间 2 天(端点多日窗口实证缩水, CLI 内部按单日循环 + keep-going)
    assert calls_log[0][1] == {"start": "2026-12-18", "end": "2026-12-21",
                               "keep_going": True}
    assert calls_log[1][1]["date"] == "2026-12-21"
    assert calls_log[2][1]["date"] == "2026-12-18"
    assert all(r["status"] == "DONE" for r in results)


def test_run_chain_failed_job_continues():
    calls = []
    def runner(engine, task, params):
        calls.append(task)
        return {"run_id": len(calls), "log": "x"}  # 自增 run_id, 供 poller 区分次序
    def poller(engine, task, handle):
        # 只让第一个任务 FAILED, 验证失败不中断链
        return {"status": "FAILED"} if handle["run_id"] == 1 else {"status": "DONE"}
    results = run_chain(None, CHAINS[1]["jobs"], now=dt.datetime(2026, 12, 21, 23, 0),
                        runner=runner, poller=poller, sleep=lambda s: None)
    assert calls == ["nav_catchup", "em_nav_daily", "em_nav_daily"]  # 失败不中断链
    assert results[0]["status"] == "FAILED"
    assert results[1]["status"] == "DONE"
    assert results[2]["status"] == "DONE"


def test_run_chain_busy_skips_job():
    runner = _mk_runner(busy_tasks={"em_nav_daily"})
    results = run_chain(None, CHAINS[1]["jobs"], now=dt.datetime(2026, 12, 21, 23, 0),
                        runner=runner, poller=_ok_poller,
                        sleep=lambda s: None, max_busy_s=0)
    assert [c[0] for c in runner.calls] == ["nav_catchup"]  # 忙的 em 跳过, 链继续
    assert results[0]["status"] == "DONE"
    assert results[1]["status"] == "SKIPPED_BUSY"
    assert results[2]["status"] == "SKIPPED_BUSY"


def test_parse_stats_from_log_tail():
    # 真实日志形态: stats dict repr(单引号) 可能前有进度行、后有 warning 行
    from funddm.scheduler import parse_stats_from_log_tail
    tail = ("#8 1.958 Looking in indexes: ...\n"
            "{'requests': 5, 'rows': 500, 'pages_failed': [], 'status': 'DONE', 'error': None}\n"
            "FutureWarning: The `fitz` API is deprecated\n")
    stats = parse_stats_from_log_tail(tail)
    assert stats and stats["status"] == "DONE"
    # 无 stats 行 → None
    assert parse_stats_from_log_tail("only warnings\n") is None
    # 非法字典行跳过继续找
    tail2 = "{'broken': 1}\n{'status': 'FAILED', 'error': 'x'}\n"
    assert parse_stats_from_log_tail(tail2)["status"] == "FAILED"
