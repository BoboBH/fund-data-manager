"""任务启停 API(2026-12-20, 部署 v1)。

GET  /health                    健康检查(含 DB 连通)
GET  /tasks                     注册表 + 最近运行状态
POST /tasks/{name}/start        启动(body 可选参数: start/end/limit/dates)
POST /tasks/{name}/stop         终止(进程树)
GET  /tasks/{name}/logs?tail=N  日志尾部

约束: 全局单飞行(任意任务 running 时 start 一律 409); EID 限流规则由任务
内部限速器保证。启动: uvicorn funddm.api.app:app --host 0.0.0.0 --port 8100
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from funddm.db.engine import get_engine
from funddm.task_runner import (TASK_REGISTRY, running_task, start_task,
                                stop_task, tail_log, task_status)

log = logging.getLogger("funddm.api")

app = FastAPI(title="fund-data-manager 任务控制", version="1.0")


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
        "running": running_task(engine),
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
