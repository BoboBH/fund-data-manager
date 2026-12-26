"""任务运行器(2026-12-20, 部署 v1): 注册表 + 子进程管理 + t_task_run 状态表。

- 注册表 TASK_REGISTRY: 任务名 → {argv 模板, 描述}; 参数占位符 {start}/{end}/
  {limit}/{dates} 由 start_task 的 params 替换(缺失占位符=原样保留错误, 显式报错)。
- 单实例: 同名任务同时只允许一个 running(t_task_run 查验)。**并发池**(2026-12-25
  用户指定): 最多 MAX_CONCURRENT=4 个任务进程并存——调度按表触发, 多进程提高吞吐;
  同任务互斥 + EM 限流任务(em_*)彼此互斥(EM 站点并发有封禁史)为仅存硬约束。
  宿主机手工跑的队列不受本表管辖, 由操作者自律(跨命名空间 PID 互不可见)。
- 状态: t_task_run(见 migration 0014) running → exited/stopped/failed;
  PID 存活检测用 psutil(Windows/Linux 通用); API 进程重启后仍能靠 PID 对账。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import psutil
import sqlalchemy as sa

from funddm.db.engine import get_engine

log = logging.getLogger("funddm.task_runner")

BACKEND_DIR = Path(__file__).resolve().parent.parent
LOG_DIR = BACKEND_DIR / "logs"
MAX_CONCURRENT = 4               # 并发池上限(用户 2026-12-25 指定); 同任务/EM 任务仍互斥

TASK_REGISTRY: dict[str, dict] = {
    "manager_change_upgrade": {
        "argv": ["{python}", "scripts/mc_xbrl_upgrade.py"],
        "desc": "经理变更全年 XBRL 升级(含 4/5 月缺口)",
    },
    "dividend_upgrade": {
        "argv": ["{python}", "scripts/div_upgrade_year.py"],
        "desc": "分红全年 XBRL 升级",
    },
    "nav_daily": {
        "argv": ["{python}", "-m", "funddm.cli", "nav-daily", "--dates", "{dates}"],
        "desc": "宇宙引导用净值(快照端点钳20行/页约4小时/日, 仅 bootstrap 场景; 日常净值用 nav_catchup)",
    },
    "nav_catchup": {
        "argv": ["{python}", "-m", "funddm.cli", "nav-catchup", "--start", "{start}", "--end", "{end}"],
        "desc": "每日净值主路径(nav_more 单日循环, 300行/页约14分钟/日; 传单日 start==end)",
    },
    "bulletin_daily": {
        "argv": ["{python}", "-m", "funddm.cli", "bulletin-daily",
                 "--start", "{start}", "--end", "{end}"],
        "desc": "公告日链(全类型码增量索引)",
    },
    "fund_info_backfill": {
        "argv": ["{python}", "-m", "funddm.cli", "fund-info-backfill",
                 "--limit", "{limit}", "--days", "{days}"],
        "desc": "基金详情页补齐(SKELETON→FULL; days=增量窗口天数如 10(仅近N天有公告活动"
                "的骨架基金), 0/空=全量骨架; limit 如 200)",
    },
    "shareclass_refresh": {
        "argv": ["{python}", "-m", "funddm.cli", "shareclass-refresh"],
        "desc": "份额主档重建(纯DB/文件, 无HTTP)",
    },
    "manager_info_refresh": {
        "argv": ["{python}", "-m", "funddm.cli", "manager-info-refresh"],
        "desc": "经理主档刷新(纯DB, 无HTTP)",
    },
    "gaiyao_pipeline": {
        "argv": ["{python}", "-m", "funddm.cli", "gaiyao-pipeline", "--days", "{days}"],
        "desc": "市场全量概要解析(FA010070/80 概要更新公告; 台账防重复; days 如 10)",
    },
    "dividend_pipeline": {
        "argv": ["{python}", "-m", "funddm.cli", "dividend-pipeline", "--days", "{days}"],
        "desc": "分红公告pipeline(FC130050/60, PDF/XBRL→eid_event_dividend 按公告先删后插; 台账防重复; days 如 10)",
    },
    "fund_rpt_parse": {
        "argv": ["{python}", "-m", "funddm.cli", "fund-rpt-parse", "--start",
                 "{start}", "--end", "{end}"],
        "desc": "EID 季报/年报解析(XBRL优先, 五表落地; start/end 扫描窗口)",
    },
    "manager_change_pipeline": {
        "argv": ["{python}", "-m", "funddm.cli", "manager-change-pipeline",
                 "--days", "{days}"],
        "desc": "经理变更公告pipeline(FC100050, XBRL优先/PDF回退; 台账防重复; days 如 10)",
    },
    "subs_pipeline": {
        "argv": ["{python}", "-m", "funddm.cli", "subs-pipeline", "--days", "{days}"],
        "desc": "申赎状态公告(FC190090/100/110 三类; 台账防重复; days 如 10)",
    },
    # ---- EM(天天基金)任务(2026-12-20): 源站限流任务, 全局单飞行兜底不可并发 ----
    "em_nav_daily": {
        "argv": ["{python}", "-m", "funddm.cli", "em-nav-daily", "--date", "{date}"],
        "desc": "EM全市场净值快照(53页≈5分钟限流; date 如 2026-12-20, 惯例T+1晚跑)",
    },
    "em_div_daily": {
        "argv": ["{python}", "-m", "funddm.cli", "em-div-daily", "--lookback", "{lookback}"],
        "desc": "EM分红增量(除息日降序至水位线; lookback 天数如 10)",
    },
    "em_split_daily": {
        "argv": ["{python}", "-m", "funddm.cli", "em-split-daily", "--lookback", "{lookback}"],
        "desc": "EM拆分/份额折算增量(dt=9; 拆分日降序至水位线; lookback 天数如 10)",
    },
    "em_nav_history": {
        "argv": ["{python}", "-m", "funddm.cli", "em-nav-history",
                 "--fund-code", "{codes}", "--start", "{start}", "--end", "{end}"],
        "desc": "EM按基金历史净值(codes逗号分隔如 000032,110022; ≈80s/基金/年)",
    },
    "em_div_history": {
        "argv": ["{python}", "-m", "funddm.cli", "em-div-history",
                 "--fund-code", "{codes}", "--start", "{start}", "--end", "{end}"],
        "desc": "EM按基金历史分红(codes逗号分隔; 1请求/基金, 秒级)",
    },
}


def _now() -> dt.datetime:
    return dt.datetime.now().replace(microsecond=0)


def _sync_running(engine) -> None:
    """对账: running 行的 PID 已死 → 按 exit 状态翻新(僵尸行清理, 幂等)。"""
    with engine.begin() as c:
        rows = c.execute(sa.text(
            "SELECT ID, TASK_NAME, PID FROM t_task_run WHERE STATUS='running'")).mappings().all()
        for r in rows:
            alive = False
            if r["PID"]:
                try:
                    p = psutil.Process(r["PID"])
                    alive = p.is_running() and p.status() != psutil.STATUS_ZOMBIE
                except psutil.NoSuchProcess:
                    alive = False
            if not alive:
                c.execute(sa.text(
                    "UPDATE t_task_run SET STATUS='exited', FINISHED_AT=:f "
                    "WHERE ID=:i AND STATUS='running'"), {"f": _now(), "i": r["ID"]})
                log.warning("task %s(pid=%s) 进程消失 → exited(退出码未知)", r["TASK_NAME"], r["PID"])


def running_tasks(engine) -> list[dict]:
    """当前全部 running 任务行(PID 判活对账后)。"""
    _sync_running(engine)
    with engine.connect() as c:
        rows = c.execute(sa.text(
            "SELECT ID, TASK_NAME, PID, STARTED_AT, LOG_PATH, PARAMS_JSON FROM t_task_run "
            "WHERE STATUS='running' ORDER BY ID DESC")).mappings().all()
    return [dict(r) for r in rows]


def running_task(engine) -> dict | None:
    """当前最新 running 任务(无则 None; 兼容旧单数口径, API 已改用复数)。"""
    rows = running_tasks(engine)
    return rows[0] if rows else None


def start_task(engine, name: str, params: dict | None = None,
               python_exe: str | None = None) -> dict:
    """启动注册表任务(并发池: 最多 MAX_CONCURRENT 个进程并存; 同任务互斥;
    EM 限流任务彼此互斥)。返回 {run_id, pid}。"""
    if name not in TASK_REGISTRY:
        raise KeyError(name)
    busy = running_tasks(engine)
    if any(r["TASK_NAME"] == name for r in busy):
        raise RuntimeError(f"同名任务已在运行: {name}(run {busy[0]['ID']}) —— 同任务互斥")
    if name.startswith("em_") and any(r["TASK_NAME"].startswith("em_") for r in busy):
        raise RuntimeError(f"EM 限流任务彼此互斥: {busy[0]['TASK_NAME']} 运行中 "
                           f"(EM 站点并发请求有封禁风险)")
    if len(busy) >= MAX_CONCURRENT:
        raise RuntimeError(f"并发池已满 {len(busy)}/{MAX_CONCURRENT}: "
                           f"{[r['TASK_NAME'] for r in busy]} —— 请稍后再试")
    entry = TASK_REGISTRY[name]
    params = dict(params or {})
    fmt = {"python": python_exe or sys.executable, **{k: str(v) for k, v in params.items()}}
    argv = []
    for a in entry["argv"]:
        try:
            argv.append(a.format(**fmt))
        except KeyError as e:
            raise ValueError(f"任务 {name} 缺参数 {e} (可用: {sorted(fmt)})") from None
    LOG_DIR.mkdir(exist_ok=True)
    log_path = LOG_DIR / f"task_{name}_{_now():%Y%m%d_%H%M%S}.log"
    started = _now()
    log_fh = open(log_path, "ab")
    proc = subprocess.Popen(argv, cwd=str(BACKEND_DIR), stdout=log_fh,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    log_fh.close()
    with engine.begin() as c:
        c.execute(sa.text(
            "INSERT INTO t_task_run (TASK_NAME, PID, STATUS, STARTED_AT, LOG_PATH, PARAMS_JSON) "
            "VALUES (:n, :p, 'running', :s, :l, :j)"),
            {"n": name, "p": proc.pid, "s": started, "l": str(log_path.relative_to(BACKEND_DIR)),
             "j": json.dumps(params, ensure_ascii=False)})
    run_id = engine.connect().execute(
        sa.text("SELECT ID FROM t_task_run WHERE TASK_NAME=:n AND STARTED_AT=:s "
                "ORDER BY ID DESC LIMIT 1"), {"n": name, "s": started}).scalar()
    log.info("task %s started: run=%s pid=%s log=%s", name, run_id, proc.pid, log_path.name)
    return {"run_id": run_id, "pid": proc.pid, "log": str(log_path.relative_to(BACKEND_DIR))}


def stop_task(engine, name: str | None = None, run_id: int | None = None) -> dict:
    """终止任务(进程树), 状态置 stopped。"""
    _sync_running(engine)
    with engine.connect() as c:
        if run_id:
            r = c.execute(sa.text("SELECT ID, TASK_NAME, PID, STATUS FROM t_task_run "
                                  "WHERE ID=:i"), {"i": run_id}).mappings().first()
        else:
            r = c.execute(sa.text("SELECT ID, TASK_NAME, PID, STATUS FROM t_task_run "
                                  "WHERE STATUS='running' AND TASK_NAME=:n "
                                  "ORDER BY ID DESC LIMIT 1"), {"n": name}).mappings().first()
    if not r:
        raise LookupError("没有匹配的运行")
    if r["STATUS"] != "running":
        raise RuntimeError(f"任务已结束: {r['STATUS']}")
    try:
        parent = psutil.Process(r["PID"])
        kids = parent.children(recursive=True)
        for p in [parent, *kids]:
            p.terminate()
        _, alive = psutil.wait_procs([parent, *kids], timeout=8)
        for p in alive:
            p.kill()
    except psutil.NoSuchProcess:
        pass
    with engine.begin() as c:
        c.execute(sa.text("UPDATE t_task_run SET STATUS='stopped', FINISHED_AT=:f "
                          "WHERE ID=:i"), {"f": _now(), "i": r["ID"]})
    log.info("task %s (run %s) stopped", r["TASK_NAME"], r["ID"])
    return {"run_id": r["ID"], "task": r["TASK_NAME"], "status": "stopped"}


def task_status(engine, name: str | None = None) -> list[dict]:
    """注册表+最近运行(全部或按任务名)。"""
    _sync_running(engine)
    with engine.connect() as c:
        base = ("SELECT ID run_id, TASK_NAME task_name, PID, STATUS, EXIT_CODE, "
                "STARTED_AT, FINISHED_AT, LOG_PATH, PARAMS_JSON FROM t_task_run")
        if name:
            rows = c.execute(sa.text(base + " WHERE TASK_NAME=:n ORDER BY ID DESC LIMIT 5"),
                             {"n": name}).mappings().all()
        else:
            rows = c.execute(sa.text(base + " ORDER BY ID DESC LIMIT 30")).mappings().all()
    return [dict(r) for r in rows]


def tail_log(log_rel: str, tail: int = 100) -> str:
    """读任务日志尾部(tail 行)。"""
    p = BACKEND_DIR / log_rel
    if not p.exists():
        return "(日志不存在)"
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-max(1, tail):])
