"""任务运行器 + API 测试: 真实子进程(纯 sleep, 无 EID/无业务写入) + TestClient。

隔离纪律: 任务名 ZZTASK 哨兵段, 测试行按 TASK_NAME 条件清理。
"""
import time

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from funddm.db.engine import get_engine
from funddm.db.models import t_process_log
import funddm.task_runner as tr
from funddm.task_runner import (_sync_running, running_task, start_task,
                                stop_task, tail_log)

PYTHON = str(get_engine() and __import__("sys").executable)
SLEEP_TASK = "ZZTASK"


@pytest.fixture()
def registry(monkeypatch):
    monkeypatch.setitem(tr.TASK_REGISTRY, SLEEP_TASK, {
        "argv": [PYTHON, "-c", "import time; time.sleep(60)"],
        "desc": "测试用长眠任务",
    })
    engine = get_engine()
    with engine.begin() as c:  # 条件清理(哨兵任务名)
        c.execute(sa.text("DELETE FROM t_task_run WHERE TASK_NAME=:n"), {"n": SLEEP_TASK})
    yield engine
    with engine.begin() as c:
        c.execute(sa.text("DELETE FROM t_task_run WHERE TASK_NAME=:n"), {"n": SLEEP_TASK})
    for r in tr.task_status(engine, SLEEP_TASK):
        pass  # 状态查询附带的 sync 已把僵尸行翻新, 子进程由 stop 或随 fixture 终止
    try:
        import psutil
        for p in psutil.process_iter(["cmdline"]):
            cl = p.info["cmdline"] or []
            if any("time.sleep(60)" in a for a in cl):
                p.kill()
    except Exception:  # noqa: BLE001
        pass


def test_start_single_flight_stop(registry):
    engine = registry
    r = start_task(engine, SLEEP_TASK)
    assert r["run_id"] and r["pid"] > 0
    # 单飞行: 任意任务运行中 → 再启动拒绝
    with pytest.raises(RuntimeError, match="单飞行"):
        start_task(engine, SLEEP_TASK)
    st = running_task(engine)
    assert st and st["TASK_NAME"] == SLEEP_TASK and st["PID"] == r["pid"]
    # 停止: 进程树终止 + 状态 stopped
    out = stop_task(engine, name=SLEEP_TASK)
    assert out["status"] == "stopped"
    assert running_task(engine) is None
    rows = tr.task_status(engine, SLEEP_TASK)
    assert rows[0]["STATUS"] == "stopped" and rows[0]["FINISHED_AT"] is not None


def test_sync_marks_dead_pid_as_exited(registry):
    engine = registry
    r = start_task(engine, SLEEP_TASK)
    import psutil
    psutil.Process(r["pid"]).kill()  # 模拟外部死亡
    time.sleep(0.5)
    _sync_running(engine)
    assert running_task(engine) is None
    rows = tr.task_status(engine, SLEEP_TASK)
    assert rows[0]["STATUS"] == "exited"


def test_unknown_task_rejected(registry):
    with pytest.raises(KeyError):
        start_task(registry, "ZZNOPE")


def test_api_flow(registry, monkeypatch):
    monkeypatch.setitem(tr.TASK_REGISTRY, SLEEP_TASK, {
        "argv": [PYTHON, "-c", "import time; time.sleep(60)"],
        "desc": "API 测试任务",
    })
    from funddm.api.app import app
    client = TestClient(app)
    assert client.get("/health").json()["status"] == "ok"
    assert any(t["name"] == SLEEP_TASK for t in client.get("/tasks").json()["registry"])
    r = client.post(f"/tasks/{SLEEP_TASK}/start", json={"params": None})
    assert r.status_code == 200 and r.json()["pid"] > 0
    assert client.post(f"/tasks/{SLEEP_TASK}/start").status_code == 409  # 单飞行
    logs = client.get(f"/tasks/{SLEEP_TASK}/logs")
    assert logs.status_code == 200
    s = client.post(f"/tasks/{SLEEP_TASK}/stop")
    assert s.status_code == 200 and s.json()["status"] == "stopped"
    assert client.post("/tasks/ZZNOPE/start").status_code == 404
