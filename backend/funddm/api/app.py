"""任务启停 API(2026-12-20, 部署 v1; 2026-12-21 加常驻调度器)。

GET  /health                    健康检查(含 DB 连通)
GET  /tasks                     注册表 + 最近运行状态
GET  /schedules                 定时链观测(定义+下次触发)
POST /tasks/{name}/start        启动(body 可选参数: start/end/limit/dates)
POST /tasks/{name}/stop         终止(进程树)
GET  /tasks/{name}/logs?tail=N  日志尾部

约束: 并发池最多 4 个任务进程并存(2026-12-25 用户指定); 同任务互斥 + EM 限流任务
(em_*)彼此互斥, 违者 start 一律 409; EID 限流规则由任务内部限速器保证。调度器仅 FUND_DM_SCHEDULER=1 时随 startup 常驻(三条串行链,
见 funddm/scheduler.py)。启动: uvicorn funddm.api.app:app --host 0.0.0.0 --port 8100
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from funddm.db.engine import get_engine
from funddm.task_runner import (TASK_REGISTRY, running_tasks, start_task,
                                stop_task, tail_log, task_status)

log = logging.getLogger("funddm.api")

app = FastAPI(title="fund-data-manager 任务控制", version="1.1")


@app.on_event("startup")
def _start_scheduler() -> None:
    from funddm.scheduler import start_scheduler
    try:
        start_scheduler(get_engine())
    except Exception:  # noqa: BLE001 — 调度器故障不阻断 API 服务
        log.exception("scheduler startup failed")


class StartBody(BaseModel):
    params: dict | None = None


def _db_ok() -> bool:
    try:
        from sqlalchemy import text
        engine = get_engine()
        with engine.connect() as c:
            c.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001
        return False


@app.get("/health")
def health():
    return {"status": "ok", "db": _db_ok()}


@app.get("/tasks")
def list_tasks():
    engine = get_engine()
    runs = task_status(engine)
    latest: dict[str, dict] = {}
    for r in runs:
        latest.setdefault(r["task_name"], r)
    return {
        "registry": [{"name": n, "desc": v["desc"]} for n, v in TASK_REGISTRY.items()],
        "running": running_tasks(engine),
        "recent_runs": runs,
    }


@app.post("/tasks/{name}/start")
def start(name: str, body: StartBody | None = None):
    if name not in TASK_REGISTRY:
        raise HTTPException(404, f"未知任务: {name}")
    engine = get_engine()
    try:
        return start_task(engine, name, params=(body.params if body else None))
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@app.post("/tasks/{name}/stop")
def stop(name: str):
    if name not in TASK_REGISTRY:
        raise HTTPException(404, f"未知任务: {name}")
    try:
        return stop_task(get_engine(), name=name)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from None


@app.get("/tasks/{name}/logs")
def logs(name: str, tail: int = 100):
    if name not in TASK_REGISTRY:
        raise HTTPException(404, f"未知任务: {name}")
    runs = task_status(get_engine(), name=name)
    if not runs:
        raise HTTPException(404, "该任务尚无运行记录")
    lp = runs[0]["LOG_PATH"]
    return {"run_id": runs[0]["run_id"], "log_path": lp, "tail": tail_log(lp, tail)}


@app.get("/schedules")
def schedules():
    from funddm.scheduler import schedule_snapshot
    return {"schedules": schedule_snapshot()}
