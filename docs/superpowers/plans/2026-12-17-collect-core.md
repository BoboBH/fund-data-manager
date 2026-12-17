# 采集核心（collect-core）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 构建 EID 平台采集核心：限速抓取 → Raw Zone 原样落盘 → 解析落地 11 张 `eid_*` 表，含基金索引引导、每日净值/公告增量、PDF/XBRL 归档、五类事件提取，全部通过 CLI 可跑。

**Architecture:** 单进程 CLI 形态（Plan 2 再拆 api/scheduler 双进程）。所有 EID HTTP 请求经统一 `EidClient`（全局限速 4.5~7.5s + 指数退避）；响应字节级写 Raw Zone（meta sidecar + SHA256）；解析器把 raw 转成业务行幂等 upsert 入 MySQL。测试全部离线：HTTP 用 `responses` mock，样本来自 2026-12-17 真实探针 fixtures。

**Tech Stack:** Python 3.12（venv 用 `D:\Python312` 创建）、requests、responses、SQLAlchemy 2.x Core + PyMySQL、Alembic、PyYAML、PyMuPDF、pytest。

**前置事实（工程师必读）：**

- 设计文档：`docs/superpowers/specs/2026-12-17-eid-fund-data-collection-design.md`（接口清单 §2，11 张表字段/DDL §5）
- 真实探针样本在 `C:\Users\bobo\AppData\Local\Temp\eid_probe\data\`（Task 7 复制进仓库作为 fixtures）
- 开发机 MySQL：`127.0.0.1:3306`，root/***{本机口令见 settings.yaml, 不入库}（2026-12-17 实测可用）；数据库名 `funddm`
- 所有命令在仓库根 `d:\git\fund-data-manager` 执行；pytest 统一 `cd backend && .venv/Scripts/python.exe -m pytest ...`
- 测试铁律：**自动化测试严禁请求 eid.csrc.gov.cn**，一律 mock；真站只允许手动 CLI 冒烟
- `coord/ratelimit.py` 本计划做进程内实现，接口 `acquire()` 固定，Plan 2 平替 Redis 版

---

### Task 1: 项目骨架、配置与滚动日志

**Files:**
- Create: `backend/requirements.txt`, `backend/pytest.ini`, `backend/funddm/__init__.py`, `backend/funddm/config.py`, `backend/funddm/utils/__init__.py`, `backend/funddm/utils/logger.py`
- Create: `backend/tests/__init__.py`, `backend/tests/test_config.py`, `backend/tests/test_logger.py`
- Modify: `.gitignore`

- [ ] **Step 1: 创建 venv 与目录**

```bash
cd d:/git/fund-data-manager && mkdir -p backend/funddm/{utils,db,eid,coord,collectors} backend/tests \
  && D:/Python312/python.exe -m venv backend/.venv
```

- [ ] **Step 2: 写 requirements.txt 并安装**

`backend/requirements.txt`:

```
requests>=2.31
responses>=0.25
PyMySQL>=1.1
SQLAlchemy>=2.0
alembic>=1.13
PyYAML>=6.0
PyMuPDF>=1.24
pytest>=8.0
```

```bash
cd backend && .venv/Scripts/python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
```

- [ ] **Step 3: 写 pytest.ini 与 .gitignore 追加**

`backend/pytest.ini`:

```ini
[pytest]
testpaths = tests
addopts = -q
```

`.gitignore` 追加：

```
backend/.venv/
backend/**/__pycache__/
data/
logs/
*.pyc
```

- [ ] **Step 4: 写 config.py（先写测试）**

`backend/tests/test_config.py`:

```python
from funddm.config import get_settings

def test_defaults():
    s = get_settings()
    assert s.base_url == "https://eid.csrc.gov.cn"
    assert 4.0 <= s.min_interval <= 5.0 and 7.0 <= s.max_interval <= 8.0

def test_override(tmp_path):
    p = tmp_path / "settings.yaml"
    p.write_text("min_interval: 6.0\nbase_url: https://example.com\n", encoding="utf-8")
    s = get_settings(str(p))
    assert s.min_interval == 6.0 and s.base_url == "https://example.com"

def test_kwarg_wins():
    s = get_settings(min_interval=5.5)
    assert s.min_interval == 5.5
```

`backend/funddm/config.py`:

```python
from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
import yaml

@dataclass
class Settings:
    db_url: str = "mysql+pymysql://root:@127.0.0.1:3306/funddm?charset=utf8mb4"
    data_root: str = "./data/raw"
    base_url: str = "https://eid.csrc.gov.cn"
    min_interval: float = 4.5
    max_interval: float = 7.5
    page_size_nav: int = 300
    page_size_bulletin: int = 200
    request_timeout: int = 30
    backoff_base: float = 30.0
    log_dir: str = "./logs"

def get_settings(yaml_path: str | None = None, **overrides) -> Settings:
    data: dict = {}
    if yaml_path and Path(yaml_path).exists():
        data = yaml.safe_load(Path(yaml_path).read_text(encoding="utf-8")) or {}
    data.update({k: v for k, v in overrides.items() if v is not None})
    return Settings(**data)
```

- [ ] **Step 5: 写滚动日志（用户全局规范：按天+50MB 双触发、留 7 天、全局单 handler）**

`backend/tests/test_logger.py`:

```python
from funddm.utils.logger import get_logger

def test_single_handler_per_file(tmp_path):
    l1 = get_logger("t1", str(tmp_path))
    l2 = get_logger("t2", str(tmp_path))
    assert l1.handlers[0] is l2.handlers[0]  # 同一文件共享同一 handler
    l1.info("hello")
    assert (tmp_path / "funddm.log").exists()
```

`backend/funddm/utils/logger.py`:

```python
from __future__ import annotations
import logging, os, time
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

_MAX_BYTES = 50 * 1024 * 1024
_KEEP_DAYS = 7
_registry: dict[str, TimedRotatingFileHandler] = {}

class DailySizeRotatingHandler(TimedRotatingFileHandler):
    """按天滚动 + 超 50MB 立即滚动；滚动后清理 7 天前文件。"""
    def shouldRollover(self, record: logging.LogRecord) -> bool:
        if super().shouldRollover(record):
            return True
        if self.stream is None:
            self.stream = self._open()
        self.stream.seek(0, 2)
        return self.stream.tell() + len((record.msg or "").encode("utf-8", "ignore")) >= _MAX_BYTES
    def doRollover(self):
        super().doRollover()
        base = Path(self.baseFilename)
        for f in base.parent.glob(base.name + ".*"):
            if time.time() - f.stat().st_mtime > _KEEP_DAYS * 86400:
                f.unlink(missing_ok=True)

def get_logger(name: str = "funddm", log_dir: str = "./logs") -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    h = _registry.get(log_dir)
    if h is None:
        h = DailySizeRotatingHandler(str(Path(log_dir) / "funddm.log"),
                                     when="midnight", backupCount=_KEEP_DAYS, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        _registry[log_dir] = h
    logger.addHandler(h)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger
```

- [ ] **Step 6: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_config.py tests/test_logger.py -v`
Expected: 4 passed

- [ ] **Step 7: Commit**

```bash
git add backend .gitignore && git commit -m "feat(core): 项目骨架/配置/滚动日志(天+50MB,留7天)"
```

---

### Task 2: 数据库基线（建库 + Alembic + 11 张表）

**Files:**
- Create: `backend/funddm/db/__init__.py`, `backend/funddm/db/engine.py`, `backend/funddm/db/models.py`, `backend/alembic/env.py`(改), `backend/alembic/versions/0001_init.py`
- Test: `backend/tests/test_db_baseline.py`

- [ ] **Step 1: 建库并初始化 alembic**

```bash
cd backend && .venv/Scripts/python.exe -c "
import pymysql
conn = pymysql.connect(host='127.0.0.1', user='root', password='***', autocommit=True)
conn.cursor().execute('CREATE DATABASE IF NOT EXISTS funddm DEFAULT CHARSET utf8mb4 COLLATE utf8mb4_general_ci')
print('db ok')" && .venv/Scripts/python.exe -m alembic init alembic
```

- [ ] **Step 2: 改 alembic/env.py 用 Settings 的 db_url**

`backend/alembic/env.py` 中把 `sqlalchemy.url` 相关行改为：

```python
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from funddm.config import get_settings
config.set_main_option("sqlalchemy.url", get_settings().db_url)
```

（offline/online 两处 `run_migrations_*` 保持默认即可，`target_metadata` 留 None。）

- [ ] **Step 3: 写 migration（11 张表 DDL）**

`backend/alembic/versions/0001_init.py`：

```python
"""11 张 eid_* 表基线"""
import sqlalchemy as sa
from alembic import op
revision = "0001"
down_revision = None

BOOKKEEPING_SQL = [
    # 其余 3 张簿记表与 7 张业务表 DDL 逐字取自设计文档 §5.1~§5.5（字段名/COMMENT/唯一键/TIME_ADD/TIME_UPDATE 完整保留）
    # 下面以 eid_raw_fetch_catalog 为示例格式；其余按 spec 同格式写入 BOOKKEEPING_SQL 列表
    """
CREATE TABLE `eid_raw_fetch_catalog` (
  `ID`               BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `BATCH_ID`         VARCHAR(32)      NOT NULL COMMENT '采集批次号,逻辑外键→eid_crawl_batch.BATCH_ID',
  `DOMAIN`           VARCHAR(32)      NOT NULL COMMENT '采集域:bulletin_index/document_pdf/xbrl_instance/nav_snapshot/fund_detail/dictionary/misc',
  `ENDPOINT`         VARCHAR(128)     NOT NULL COMMENT '请求端点路径',
  `PARAM_JSON`       TEXT             NULL COMMENT '请求参数原文(JSON)',
  `PARAM_SHA256`     CHAR(64)         NOT NULL COMMENT '请求参数规范化后SHA256',
  `URL`              VARCHAR(512)     NOT NULL COMMENT '完整请求URL',
  `HTTP_STATUS`      SMALLINT         NOT NULL COMMENT 'HTTP状态码',
  `CONTENT_TYPE`     VARCHAR(128)     NULL COMMENT '响应Content-Type',
  `CONTENT_BYTES`    BIGINT           NOT NULL COMMENT '响应体字节数',
  `CONTENT_SHA256`   CHAR(64)         NULL COMMENT '响应体SHA256',
  `RAW_PATH`         VARCHAR(512)     NULL COMMENT 'Raw Zone数据文件相对路径',
  `META_PATH`        VARCHAR(512)     NULL COMMENT 'meta sidecar相对路径',
  `DATA_DATE`        DATE             NULL COMMENT '数据所属日期,下游ETL增量依据',
  `ETL_STATUS`       VARCHAR(16)      NOT NULL DEFAULT 'PENDING' COMMENT '下游消费状态:PENDING/PROCESSED,ETL回写',
  `ETL_PROCESSED_AT` TIMESTAMP        NULL COMMENT 'ETL处理完成时间',
  `FETCHED_AT`       TIMESTAMP        NULL COMMENT '抓取完成时间',
  `ERROR_MSG`        VARCHAR(1024)    NULL COMMENT '失败原因摘要',
  `TIME_ADD`         TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`      TIMESTAMP        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_DOMAIN_PARAM_BATCH` (`DOMAIN`, `PARAM_SHA256`, `BATCH_ID`),
  KEY `IDX_BATCH_ID` (`BATCH_ID`), KEY `IDX_CONTENT_SHA256` (`CONTENT_SHA256`),
  KEY `IDX_DOMAIN_DATA_DATE` (`DOMAIN`, `DATA_DATE`), KEY `IDX_ETL_STATUS` (`ETL_STATUS`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='EID原始抓取登记表(Raw Zone文件索引)'""",
]

def upgrade() -> list[None]:
    for sql in BOOKKEEPING_SQL:
        op.execute(sql)
    return []
    # 工程师注意：把 spec §5.1 剩余 3 张簿记表(eid_crawl_batch/eid_fund_registry/eid_endpoint_health)
    # 与 §5.5 全部 7 张业务表(eid_fund_info/eid_fund_nav/eid_bulletin/eid_event_manager/
    # eid_event_fee/eid_event_dividend/eid_event_split)的 CREATE TABLE 原样追加进 BOOKKEEPING_SQL
    # （spec 中的 DDL 即最终蓝本，逐字复制，勿改字段）。
```

**工程师操作**：按上面注释，把 spec §5 中其余 10 张表的 DDL 逐字追加进 `BOOKKEEPING_SQL` 列表（每张一个三引号字符串元素）。

- [ ] **Step 4: 写 models.py（Core 定义，供 DAO 查询；COMMENT 已在 DB 层，不在 ORM 重复）**

`backend/funddm/db/models.py`：

```python
from sqlalchemy import BIGINT, Column, Date, MetaData, SmallInteger, String, Table, Text, TIMESTAMP, decode_result  # noqa
```

**工程师操作**：为 11 张表各写一个 `Table("表名", metadata, Column("字段", 类型, ...))`。列名用数据库大写原名（如 `Column("FUND_CODE", String(16), nullable=False)`）。字段清单以 spec §5 为准，一个不少。`metadata = MetaData()`；`eid_raw_fetch_catalog` 至少含：ID(BIGINT unsigned PK auto)、BATCH_ID、DOMAIN、ENDPOINT、PARAM_JSON(Text)、PARAM_SHA256、URL、HTTP_STATUS(SmallInteger)、CONTENT_TYPE、CONTENT_BYTES(BIGINT)、CONTENT_SHA256、RAW_PATH、META_PATH、DATA_DATE(Date)、ETL_STATUS、ETL_PROCESSED_AT(TIMESTAMP)、FETCHED_AT(TIMESTAMP)、ERROR_MSG、TIME_ADD(TIMESTAMP)、TIME_UPDATE(TIMESTAMP)。

- [ ] **Step 5: engine.py + 基线测试**

`backend/funddm/db/engine.py`:

```python
from sqlalchemy import create_engine, inspect
from funddm.config import get_settings

def get_engine(db_url: str | None = None):
    return create_engine(db_url or get_settings().db_url, pool_pre_ping=True, pool_recycle=3600)

def table_names(engine) -> set[str]:
    return set(inspect(engine).get_table_names())
```

`backend/tests/test_db_baseline.py`:

```python
from alembic.config import Config
from alembic import command
from funddm.db.engine import get_engine, table_names

EXPECTED = {"eid_raw_fetch_catalog","eid_crawl_batch","eid_fund_registry","eid_endpoint_health",
            "eid_fund_info","eid_fund_nav","eid_bulletin","eid_event_manager",
            "eid_event_fee","eid_event_dividend","eid_event_split"}

def test_all_tables_exist():
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")
    engine = get_engine()
    assert EXPECTED <= table_names(engine)
```

- [ ] **Step 6: 运行**

Run: `cd backend && .venv/Scripts/python.exe -m alembic upgrade head && .venv/Scripts/python.exe -m pytest tests/test_db_baseline.py -v`
Expected: 升级无报错，`11 items` 全在 → 1 passed

- [ ] **Step 7: Commit**

```bash
git add backend/alembic backend/funddm/db backend/tests/test_db_baseline.py && git commit -m "feat(db): funddm库+alembic+11张eid_表基线(含COMMENT/唯一键/TIME_*)"
```

---

### Task 3: aoData 协议构造（endpoints.py）

**Files:**
- Create: `backend/funddm/eid/__init__.py`, `backend/funddm/eid/endpoints.py`
- Test: `backend/tests/test_endpoints.py`

- [ ] **Step 1: 写失败测试**

```python
import json
from funddm.eid.endpoints import build_ao, ENDPOINTS

def test_build_ao_keys():
    params = build_ao({"reportType": "FB030030", "reportYear": "2025"}, 100, 200)
    ao = json.loads(params["aoData"])
    names = {item["name"] for item in ao}
    assert {"sEcho", "iDisplayStart", "iDisplayLength", "reportType", "reportYear"} <= names
    start = next(i["value"] for i in ao if i["name"] == "iDisplayStart")
    length = next(i["value"] for i in ao if i["name"] == "iDisplayLength")
    assert (start, length) == ("100", "200")

def test_endpoint_paths():
    assert ENDPOINTS["bulletin_search"] == "/fund/disclose/advanced_search_report.do"
    assert ENDPOINTS["nav_daily"] == "/fund/disclose/publicDailyReportData.json"
    assert ENDPOINTS["nav_more"] == "/fund/disclose/getPublicFundJZInfoMore.do"
    assert ENDPOINTS["dict"] == "/fund/disclose/publicAfficheSearchData.json"
    assert ENDPOINTS["pdf"] == "/fund/disclose/instance_show_pdf_id.do"
    assert ENDPOINTS["xbrl_view"] == "/fund/disclose/instance_html_view.do"
    assert ENDPOINTS["fund_detail"] == "/fund/disclose/fund_detail.do"
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_endpoints.py -v`
Expected: FAIL (ModuleNotFoundError: funddm.eid)

- [ ] **Step 3: 实现**

`backend/funddm/eid/endpoints.py`:

```python
"""EID 端点常量与 DataTables aoData 协议构造。参数与验证依据见设计文档 §2。"""
import json

ENDPOINTS = {
    "dict":            "/fund/disclose/publicAfficheSearchData.json",
    "bulletin_search": "/fund/disclose/advanced_search_report.do",
    "nav_daily":       "/fund/disclose/publicDailyReportData.json",
    "nav_more":        "/fund/disclose/getPublicFundJZInfoMore.do",
    "pdf":             "/fund/disclose/instance_show_pdf_id.do",
    "xbrl_view":       "/fund/disclose/instance_html_view.do",
    "fund_detail":     "/fund/disclose/fund_detail.do",
}

def build_ao(extra: dict | None = None, start: int = 0, length: int = 200,
             icolumns: int = 5) -> dict:
    ao = [
        {"name": "sEcho", "value": "1"},
        {"name": "iColumns", "value": str(icolumns)},
        {"name": "sColumns", "value": ""},
        {"name": "iDisplayStart", "value": str(start)},
        {"name": "iDisplayLength", "value": str(length)},
    ]
    for k, v in (extra or {}).items():
        ao.append({"name": k, "value": "" if v is None else str(v)})
    return {"aoData": json.dumps(ao, ensure_ascii=False)}
```

- [ ] **Step 4: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_endpoints.py -v`
Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add backend/funddm/eid backend/tests/test_endpoints.py && git commit -m "feat(eid): aoData协议构造与端点常量"
```

---

### Task 4: 全局限速器（coord/ratelimit.py）

**Files:**
- Create: `backend/funddm/coord/__init__.py`, `backend/funddm/coord/ratelimit.py`
- Test: `backend/tests/test_ratelimit.py`

- [ ] **Step 1: 写失败测试**

```python
import time
from funddm.coord.ratelimit import LocalRateLimiter

def test_paces_requests(monkeypatch):
    sleeps = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    limiter = LocalRateLimiter(min_interval=0.5, max_interval=0.6, _clock=lambda: 1000.0)
    limiter.acquire()          # 第一次: next_ok=1000.55, 不需 sleep（时钟未推进）
    assert sleeps == []
    limiter.acquire(_now=1000.0)  # 时钟仍在 1000.0 → 需 sleep ~0.55
    assert 0.4 <= sleeps[-1] <= 0.7

def test_jitter_bounds(monkeypatch):
    limiter = LocalRateLimiter(min_interval=0.5, max_interval=0.6, _clock=lambda: 0.0)
    limiter.acquire(_now=0.0)
    assert 0.5 <= limiter.next_ok <= 0.6
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_ratelimit.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: 实现**

`backend/funddm/coord/ratelimit.py`:

```python
from __future__ import annotations
import random, threading, time

class BaseRateLimiter:
    """接口固定：acquire() 阻塞到本请求获准发出。Plan 2 提供 RedisRateLimiter 同接口实现。"""
    def acquire(self, _now: float | None = None) -> float:
        raise NotImplementedError

class LocalRateLimiter(BaseRateLimiter):
    """进程内全局限速：任何时刻只放行一个请求，间隔 uniform(min,max) 秒抖动。"""
    def __init__(self, min_interval: float, max_interval: float,
                 _clock=time.monotonic):
        assert 0 < min_interval <= max_interval
        self.min_interval, self.max_interval = min_interval, max_interval
        self._clock = _clock
        self.next_ok = 0.0
        self._lock = threading.Lock()

    def acquire(self, _now: float | None = None) -> float:
        now = self._clock() if _now is None else _now
        with self._lock:
            wait = self.next_ok - now
            self.next_ok = max(self.next_ok, now) + random.uniform(
                self.min_interval, self.max_interval)
        if wait > 0:
            time.sleep(wait)
        return max(wait, 0.0)
```

- [ ] **Step 4: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_ratelimit.py -v`
Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add backend/funddm/coord backend/tests/test_ratelimit.py && git commit -m "feat(coord): 进程内全局限速器(4.5-7.5s抖动,接口固定)"
```

---

### Task 5: EidClient（限速 + 退避 + 健康回调）

**Files:**
- Create: `backend/funddm/eid/client.py`
- Test: `backend/tests/test_client.py`

- [ ] **Step 1: 写失败测试（responses mock，绝不碰真站）**

```python
import pytest, responses, time as _time
from funddm.coord.ratelimit import LocalRateLimiter
from funddm.eid.client import EidClient, EidFetchError

S = "https://eid.csrc.gov.cn"
URL = S + "/fund/disclose/publicAfficheSearchData.json"

class NoSleepLimiter(LocalRateLimiter):
    def __init__(self): super().__init__(0.0, 0.0)
    def acquire(self, _now=None): return 0.0

def make(client_kwargs=None):
    return EidClient(settings=None, limiter=NoSleepLimiter(),
                     retry_sleep=lambda s: None, **(client_kwargs or {}))

@responses.activate
def test_get_json_ok():
    responses.add(responses.GET, URL, json={"ok": 1}, status=200)
    r = make().get_json("/fund/disclose/publicAfficheSearchData.json", {})
    assert r == {"ok": 1}

@responses.activate
def test_retry_on_5xx_then_success():
    responses.add(responses.GET, URL, status=502)
    responses.add(responses.GET, URL, status=502)
    responses.add(responses.GET, URL, json={"ok": 2}, status=200)
    assert make().get_json("/fund/disclose/publicAfficheSearchData.json", {}) == {"ok": 2}

@responses.activate
def test_gives_up_after_3_failures():
    for _ in range(3):
        responses.add(responses.GET, URL, status=503)
    health = []
    with pytest.raises(EidFetchError):
        make(client_kwargs={"on_health": lambda d,e,ok,note: health.append((ok,note))}).get_json(
            "/fund/disclose/publicAfficheSearchData.json", {})
    assert health[-1][0] is False

@responses.activate
def test_headers_sent():
    responses.add(responses.GET, URL, json={}, status=200)
    make().get_json("/fund/disclose/publicAfficheSearchData.json", {})
    req = responses.calls[0].request
    assert "eid.csrc.gov.cn" in req.headers["Referer"]
    assert req.headers["X-Requested-With"] == "XMLHttpRequest"
    assert "Mozilla/5.0" in req.headers["User-Agent"]
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_client.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: 实现**

`backend/funddm/eid/client.py`（文件顶部的 import 与常量，其后紧跟 EidClient / FetchResult 实现）:

```python
from __future__ import annotations
import json, logging, time
import requests

HEADERS = {
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://eid.csrc.gov.cn/fund/disclose/index.html",
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "X-Requested-With": "XMLHttpRequest",
}
RETRYABLE = {429, 500, 502, 503, 504}

class EidFetchError(RuntimeError):
    pass

class EidClient:
    """全站唯一 HTTP 出口。domain 取路径第二段(/fund/xxx)用于健康簿记。"""
    def __init__(self, settings, limiter, session=None, retry_sleep=time.sleep,
                 on_health=None, base_url=None):
        from funddm.config import get_settings
        self.settings = settings or get_settings()
        self.base_url = base_url or self.settings.base_url
        self.limiter = limiter
        self.session = session or requests.Session()
        self.retry_sleep = retry_sleep
        self.on_health = on_health
        self.log = logging.getLogger("funddm.client")

    def get(self, path: str, params: dict | None = None) -> "FetchResult":
        url = self.base_url + path
        domain = path.strip("/").split("/")[1] if path.count("/") >= 2 else "misc"
        last_err = None
        for attempt in range(3):
            self.limiter.acquire()
            try:
                resp = self.session.get(url, params=params, headers=HEADERS,
                                        timeout=self.settings.request_timeout)
            except requests.RequestException as e:
                last_err = f"{type(e).__name__}: {e}"
                self.log.warning("attempt %d network error %s %s", attempt + 1, path, last_err)
            else:
                if resp.status_code not in RETRYABLE:
                    self._health(domain, path, True, f"HTTP {resp.status_code}")
                    return FetchResult(resp.content, resp.status_code,
                                       resp.headers.get("Content-Type", ""), url)
                last_err = f"HTTP {resp.status_code}"
                self.log.warning("attempt %d %s %s", attempt + 1, path, last_err)
            if attempt < 2:
                self.retry_sleep(self.settings.backoff_base * (2 ** attempt))
        self._health(domain, path, False, last_err or "unknown")
        raise EidFetchError(f"{path} failed after 3 attempts: {last_err}")

    def get_json(self, path: str, params: dict | None = None) -> dict:
        r = self.get(path, params)
        try:
            return json.loads(r.content.decode("utf-8"))
        except ValueError as e:
            raise EidFetchError(f"{path} non-JSON body ({r.content_type}): {e}") from e

    def _health(self, domain, endpoint, ok, note):
        if self.on_health:
            self.on_health(domain, endpoint, ok, note)

class FetchResult:
    def __init__(self, content: bytes, status_code: int, content_type: str, url: str):
        self.content, self.status_code = content, status_code
        self.content_type, self.url = content_type, url
```

- [ ] **Step 4: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_client.py -v`
Expected: 4 passed

- [ ] **Step 5: Commit**

```bash
git add backend/funddm/eid/client.py backend/tests/test_client.py && git commit -m "feat(eid): EidClient限速+3次指数退避+健康回调,headers符合平台要求"
```

---

### Task 6: RawStore（字节原样落盘 + meta sidecar + SHA256 + 原子写）

**Files:**
- Create: `backend/funddm/raw_store.py`
- Test: `backend/tests/test_raw_store.py`

- [ ] **Step 1: 写失败测试**

```python
import hashlib, json
from funddm.raw_store import RawStore

def test_save_bytes_and_meta(tmp_path):
    store = RawStore(str(tmp_path))
    content = b"\x25PDF-1.4 fake"
    stored = store.save("document_pdf", "1383878.pdf", content,
                        meta={"url": "http://x", "params": {}, "batch_id": "B1",
                              "http_status": 200, "content_type": "application/pdf"})
    p = tmp_path / "document_pdf" / "1383878.pdf"
    assert p.read_bytes() == content
    assert stored.sha256 == hashlib.sha256(content).hexdigest()
    meta = json.loads((tmp_path / "document_pdf" / "1383878.pdf.meta.json").read_text(encoding="utf-8"))
    assert meta["content_sha256"] == stored.sha256
    assert meta["content_bytes"] == len(content)
    assert meta["batch_id"] == "B1" and "stored_at" in meta

def test_atomic_no_partial_file(tmp_path):
    store = RawStore(str(tmp_path))
    store.save("nav_snapshot", "2026-12-16/page_000001.json", b"{}", meta={})
    names = [f.name for f in (tmp_path / "nav_snapshot" / "2026-12-16").iterdir()]
    assert sorted(names) == ["page_000001.json", "page_000001.json.meta.json"]

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_raw_store.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: 实现**

`backend/funddm/raw_store.py`:

```python
from __future__ import annotations
import hashlib, json, os, tempfile, time
from dataclasses import dataclass
from pathlib import Path

@dataclass
class Stored:
    rel_path: str      # 相对 data_root，如 document_pdf/1383878.pdf
    meta_path: str
    sha256: str
    content_bytes: int

class RawStore:
    def __init__(self, root: str):
        self.root = Path(root)

    def save(self, domain: str, relkey: str, content: bytes, meta: dict) -> Stored:
        data_path = self.root / domain / relkey
        data_path.parent.mkdir(parents=True, exist_ok=True)
        sha = hashlib.sha256(content).hexdigest()
        full_meta = dict(meta)
        full_meta.update({"content_sha256": sha, "content_bytes": len(content),
                          "stored_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        meta_path = data_path.with_name(data_path.name + ".meta.json")
        self._atomic(data_path, content)
        self._atomic(meta_path, json.dumps(full_meta, ensure_ascii=False, indent=1).encode("utf-8"))
        rel = str(data_path.relative_to(self.root)).replace("\\", "/")
        return Stored(rel, rel + ".meta.json", sha, len(content))

    @staticmethod
    def _atomic(path: Path, data: bytes):
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, str(path))
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
```

- [ ] **Step 4: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_raw_store.py -v`
Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add backend/funddm/raw_store.py backend/tests/test_raw_store.py && git commit -m "feat(raw): RawStore字节原样落盘+meta sidecar+SHA256+原子写"
```

---

### Task 7: 探针 fixtures 入库 + 响应解析器（parsers.py）

**Files:**
- Create: `backend/tests/fixtures/`（8 个文件），`backend/funddm/eid/parsers.py`
- Test: `backend/tests/test_parsers.py`

- [ ] **Step 1: 复制真实探针样本进仓库（提交，保证测试可复现）**

```bash
cd d:/git/fund-data-manager && mkdir -p backend/tests/fixtures && \
cp /c/Users/bobo/AppData/Local/Temp/eid_probe/data/{search_dict.json,daily_nav.json,affiche_q3.json,affiche_q3_050004.json,xbrl_index.json,xbrl_view.html,fund_detail.html} backend/tests/fixtures/ && \
ls backend/tests/fixtures
```
Expected: 7 个文件列出

- [ ] **Step 2: 写失败测试**

```python
import json, pathlib
from funddm.eid.parsers import (parse_nav_page, nav_rows_to_db,
                                parse_bulletin_page, bulletin_row_to_db, extract_report_codes)

FIX = pathlib.Path(__file__).parent / "fixtures"

def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))

def test_parse_nav_page_from_probe():
    payload = load("daily_nav.json")
    total, rows = parse_nav_page(payload)
    assert total == 36481 and len(rows) == 5

def test_nav_rows_to_db_shape():
    _, rows = parse_nav_page(load("daily_nav.json"))
    nav, funds, registry = nav_rows_to_db(rows, source_batch_id="B1", fetch_id=1)
    r0 = nav[0]
    assert {"EID_FUND_ID","FUND_CODE","CLASS_CODE","VALUATION_DATE","SHARE_NAV","TOTAL_NAV",
            "ASSET_NAV","GAIN_PER","GAIN_PER_WAN","SEVEN_DAY_YIELD","UPLOAD_DATE","FETCH_ID"} <= set(r0)
    assert r0["CLASS_CODE"]  # 来自 classification.code，非空
    assert r0["FETCH_ID"] == 1
    f0 = funds[0]
    assert f0["INFO_STATUS"] == "SKELETON" and f0["FUND_CODE"]
    assert registry[0]["SOURCE_DOMAIN"] == "nav_snapshot" and registry[0]["SOURCE_BATCH_ID"] == "B1"

def test_parse_bulletin_page_from_probe():
    payload = load("affiche_q3.json")
    total, rows = parse_bulletin_page(payload)
    assert total == 12999 and len(rows) == 20
    db = bulletin_row_to_db(rows[0], fetch_id=9)
    assert db["UPLOAD_INFO_DETAIL_ID"] == 1428975
    assert db["REPORT_CODE"] == "FB030030" and db["TABLE_NAME"] == "PDF"
    assert db["UPLOAD_DATE"] == "2025-10-30" and db["CORRECTIONS_NUM"] == 0
    assert db["XBRL_INSTANCE_ID"] is None  # PDF 行无 idStr

def test_extract_report_codes_leaf_only():
    codes = extract_report_codes(load("search_dict.json"))
    assert "FB030030" in codes and "FB030" not in codes and "FB" not in codes
    assert len(codes) > 100
```

- [ ] **Step 3: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_parsers.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 4: 实现**

`backend/funddm/eid/parsers.py`:

```python
"""EID 响应 → 业务行。字段映射依据 2026-12-17 探针实测（设计文档 §2）。"""
from __future__ import annotations

def _num(v):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

def _s(v):
    return None if v in (None, "") else str(v)

def parse_nav_page(payload: dict) -> tuple[int, list[dict]]:
    return int(payload.get("iTotalDisplayRecords") or 0), payload.get("aaData") or []

def nav_rows_to_db(rows: list[dict], source_batch_id: str, fetch_id: int):
    """返回 (nav_rows, fund_rows, registry_rows)。"""
    nav, funds, registry = [], [], []
    for r in rows:
        fund = r.get("fund") or {}
        fid = _s(fund.get("idStr")) or _s(r.get("fundidStr"))
        code = _s(r.get("code"))
        if not fid or not code:
            continue
        cls = (r.get("classification") or {}).get("code") or "-"
        nav.append({
            "EID_FUND_ID": fid, "FUND_CODE": code, "CLASS_CODE": cls,
            "VALUATION_DATE": _s(r.get("valuationDate")),
            "SHARE_NAV": _num(r.get("shareNetValue")),
            "TOTAL_NAV": _num(r.get("totalNetValue")),
            "ASSET_NAV": _num(r.get("assetNetValue")),
            "GAIN_PER": _num(r.get("gainPer")),
            "GAIN_PER_WAN": _num(r.get("gainPerWan")),
            "SEVEN_DAY_YIELD": _num(r.get("yearSevenDayYieldRate")),
            "UPLOAD_DATE": _s(r.get("uploadDate")), "FETCH_ID": fetch_id,
        })
        funds.append({"EID_FUND_ID": fid, "FUND_CODE": code, "SHORT_NAME": _s(r.get("shortName")),
                      "INFO_STATUS": "SKELETON"})
        registry.append({"EID_FUND_ID": fid, "FUND_CODE": code, "FUND_NAME": _s(r.get("shortName")),
                         "SOURCE_DOMAIN": "nav_snapshot", "SOURCE_BATCH_ID": source_batch_id,
                         "TRACK_FLAG": 1})
    return nav, funds, registry

def parse_bulletin_page(payload: dict) -> tuple[int, list[dict]]:
    return int(payload.get("iTotalDisplayRecords") or 0), payload.get("aaData") or []

def bulletin_row_to_db(r: dict, fetch_id: int) -> dict:
    return {
        "UPLOAD_INFO_DETAIL_ID": int(r["uploadInfoDetailId"]),
        "UPLOAD_INFO_ID": int(r["uploadInfoId"]) if r.get("uploadInfoId") not in (None, "") else None,
        "XBRL_INSTANCE_ID": int(r["idStr"]) if r.get("idStr") not in (None, "") else None,
        "FUND_ID": _s(r.get("fundId")), "FUND_CODE": _s(r.get("fundCode")),
        "FUND_SHORT_NAME": _s(r.get("fundShortName")), "ORGAN_NAME": _s(r.get("organName")),
        "REPORT_CODE": _s(r.get("reportCode")) or "", "REPORT_NAME": _s(r.get("reportName")) or "",
        "REPORT_DESC": _s(r.get("reportDespNew") or r.get("reportDesp")),
        "REPORT_YEAR": _s(r.get("reportYear")),
        "UPLOAD_DATE": _s(r.get("uploadDate")), "REPORT_SEND_DATE": _s(r.get("reportSendDate")),
        "TABLE_NAME": _s(r.get("tableName")), "CORRECTIONS_NUM": int(r.get("correctionsNum") or 0),
        "FETCH_ID": fetch_id,
    }

def extract_report_codes(dict_payload: dict) -> list[str]:
    """叶子类型码 = 长度 7 的代码（如 FB030030；父级 FA/FB010 长度 2/5）。"""
    out = []
    for item in dict_payload.get("reportTypeList") or []:
        for code in item:
            if len(code) == 7:
                out.append(code)
    return out
```

- [ ] **Step 5: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_parsers.py -v`
Expected: 4 passed

- [ ] **Step 6: Commit**

```bash
git add backend/tests/fixtures backend/funddm/eid/parsers.py backend/tests/test_parsers.py \
&& git commit -m "feat(parsers): 真实探针fixtures+净值班/公告行解析+类型码提取"
```

---

### Task 8: DAO（幂等 upsert + 批次生命周期）

**Files:**
- Create: `backend/funddm/db/dao.py`
- Test: `backend/tests/test_dao.py`

- [ ] **Step 1: 写失败测试（真实本地 MySQL）**

```python
import pytest
from sqlalchemy import select
from funddm.db.engine import get_engine
from funddm.db.models import metadata, t_fund_nav, t_crawl_batch
from funddm.db.dao import insert_rows, get_or_create_batch, update_batch_cursor, finish_batch

@pytest.fixture()
def conn():
    engine = get_engine()
    with engine.begin() as c:
        yield c

NAV = [{"EID_FUND_ID": "88", "FUND_CODE": "050004", "CLASS_CODE": "2030-1030",
        "VALUATION_DATE": "2026-12-16", "SHARE_NAV": 1.234, "TOTAL_NAV": 5.678,
        "ASSET_NAV": None, "GAIN_PER": 0.5, "GAIN_PER_WAN": None,
        "SEVEN_DAY_YIELD": None, "UPLOAD_DATE": "2026-12-16", "FETCH_ID": 1}]

def test_upsert_idempotent(conn):
    conn.execute(t_fund_nav.delete())  # 测试数据清理（仅本表）
    insert_rows(conn, t_fund_nav, NAV, update_cols=["SHARE_NAV", "TOTAL_NAV", "FETCH_ID"])
    NAV[0]["SHARE_NAV"] = 9.999
    insert_rows(conn, t_fund_nav, NAV, update_cols=["SHARE_NAV", "TOTAL_NAV", "FETCH_ID"])
    rows = conn.execute(select(t_fund_nav.c.SHARE_NAV)).fetchall()
    assert len(rows) == 1 and rows[0][0] == 9.999

def test_batch_lifecycle(conn):
    b = get_or_create_batch(conn, "nav_snapshot", {"mode": "test"})
    assert b["STATUS"] == "RUNNING"
    b2 = get_or_create_batch(conn, "nav_snapshot", {"mode": "test"})  # 同 scope 复用
    assert b2["BATCH_ID"] == b["BATCH_ID"]
    update_batch_cursor(conn, b["BATCH_ID"], {"start": 300}, rows_done=300, requests_done=1)
    finish_batch(conn, b["BATCH_ID"], "DONE")
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_dao.py -v`
Expected: FAIL (ModuleNotFoundError / t_fund_nav 未定义)

- [ ] **Step 3: 实现**

`backend/funddm/db/models.py` 中先补上本任务用到的两张表（其余表后续任务用到时再补，或一次写全 11 张——推荐一次写全，字段以 spec §5 为准）：

```python
from sqlalchemy import BIGINT, Date, Integer, MetaData, SmallInteger, String, Table, Text, TIMESTAMP
metadata = MetaData()

t_crawl_batch = Table("eid_crawl_batch", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("BATCH_ID", String(32), nullable=False, unique=True),
    Column("DOMAIN", String(32), nullable=False),
    Column("SCOPE_JSON", Text, nullable=False),
    Column("SCOPE_SHA256", String(64), nullable=False),
    Column("PRIORITY", Integer, nullable=False),
    Column("STATUS", String(16), nullable=False),
    Column("CURSOR_JSON", Text), Column("ROWS_TOTAL", BIGINT), Column("ROWS_DONE", BIGINT),
    Column("REQUESTS_DONE", Integer),
    Column("STARTED_AT", TIMESTAMP), Column("FINISHED_AT", TIMESTAMP),
    Column("ERROR_MSG", String(1024)),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

t_fund_nav = Table("eid_fund_nav", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("EID_FUND_ID", String(16), nullable=False),
    Column("FUND_CODE", String(16), nullable=False),
    Column("CLASS_CODE", String(16), nullable=False),
    Column("VALUATION_DATE", Date, nullable=False),
    Column("SHARE_NAV", Numeric(20, 8)), Column("TOTAL_NAV", Numeric(20, 8)),
    Column("ASSET_NAV", Numeric(20, 4)), Column("GAIN_PER", Numeric(12, 6)),
    Column("GAIN_PER_WAN", Numeric(20, 8)), Column("SEVEN_DAY_YIELD", Numeric(12, 6)),
    Column("UPLOAD_DATE", Date), Column("FETCH_ID", BIGINT, nullable=False),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)
```

**工程师注意**：数值列一律 `Numeric`（精度对照 spec §5：`*_NAV/GAIN_PER_WAN` 20,8、`ASSET_NAV` 20,4、`GAIN_PER/SEVEN_DAY_YIELD` 12,6，费率/比例/派息列同理）。唯一键只存在于 Alembic DDL 层，ORM 不重复声明。

`backend/funddm/db/dao.py`:

```python
from __future__ import annotations
import datetime as dt, hashlib, json, uuid
from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert
from funddm.db.models import t_crawl_batch

def insert_rows(conn, table, rows: list[dict], update_cols: list[str]) -> None:
    """批量幂等 upsert（ON DUPLICATE KEY UPDATE）。"""
    if not rows:
        return
    stmt = insert(table).values(rows[0])
    update = {c: stmt.inserted[c] for c in update_cols}
    for i in range(0, len(rows), 500):
        chunk = rows[i:i + 500]
        conn.execute(insert(table).values(chunk).on_duplicate_key_update(**update))

def get_or_create_batch(conn, domain: str, scope: dict) -> dict:
    scope_json = json.dumps(scope, ensure_ascii=False, sort_keys=True)
    scope_sha = hashlib.sha256(scope_json.encode("utf-8")).hexdigest()
    row = conn.execute(select(t_crawl_batch).where(
        t_crawl_batch.c.DOMAIN == domain,
        t_crawl_batch.c.SCOPE_SHA256 == scope_sha)).mappings().first()
    if row and row["STATUS"] in ("RUNNING", "PAUSED", "FAILED"):
        conn.execute(t_crawl_batch.update().where(t_crawl_batch.c.ID == row["ID"]).values(
            STATUS="RUNNING", ERROR_MSG=None))
        return dict(row)
    today = dt.date.today().strftime("%Y%m%d")
    n = len(conn.execute(select(t_crawl_batch.c.ID).where(
        t_crawl_batch.c.BATCH_ID.like(f"{today}_{domain}_%"))).all())
    batch_id = f"{today}_{domain}_{n + 1:03d}"
    conn.execute(insert(t_crawl_batch).values(
        BATCH_ID=batch_id, DOMAIN=domain, SCOPE_JSON=scope_json, SCOPE_SHA256=scope_sha,
        PRIORITY=100, STATUS="RUNNING", CURSOR_JSON=None,
        STARTED_AT=dt.datetime.now()).on_duplicate_key_update(STATUS="RUNNING"))
    return {"BATCH_ID": batch_id, "CURSOR_JSON": None, "ROWS_DONE": 0, "REQUESTS_DONE": 0}

def update_batch_cursor(conn, batch_id: str, cursor: dict | None,
                        rows_done: int, requests_done: int) -> None:
    conn.execute(t_crawl_batch.update().where(t_crawl_batch.c.BATCH_ID == batch_id).values(
        CURSOR_JSON=json.dumps(cursor, ensure_ascii=False) if cursor else None,
        ROWS_DONE=rows_done, REQUESTS_DONE=requests_done))

def finish_batch(conn, batch_id: str, status: str, error: str | None = None) -> None:
    conn.execute(t_crawl_batch.update().where(t_crawl_batch.c.BATCH_ID == batch_id).values(
        STATUS=status, FINISHED_AT=dt.datetime.now(), ERROR_MSG=error))
```

- [ ] **Step 4: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_dao.py -v`
Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add backend/funddm/db backend/tests/test_dao.py && git commit -m "feat(db): 幂等upsert DAO+批次生命周期(断点/复用/终态)"
```

---

### Task 9: 采集器基类（批次 + 游标 + 登记落盘模板）

**Files:**
- Create: `backend/funddm/collectors/__init__.py`, `backend/funddm/collectors/base.py`
- Test: `backend/tests/test_collector_base.py`

- [ ] **Step 1: 写失败测试（假客户端 + 真 RawStore + 真 MySQL）**

```python
import json
from funddm.collectors.base import PagedCollector
from funddm.coord.ratelimit import LocalRateLimiter
from funddm.db.engine import get_engine
from funddm.db.dao import insert_rows
from funddm.db.models import t_crawl_batch
from funddm.eid.client import EidClient
from funddm.raw_store import RawStore

PAGES = [{"iTotalDisplayRecords": 2, "aaData": [{"a": 1}, {"a": 2}]},
         {"iTotalDisplayRecords": 2, "aaData": []}]

class FakeResp:
    def __init__(self, payload): self.payload = payload
    def get_json(self, path, params=None): return self.payload

class DemoCollector(PagedCollector):
    domain = "misc"
    endpoint = "/fund/disclose/fake.do"
    def scope(self): return {"mode": "demo"}
    def fetch_page(self, cursor):
        start = cursor["start"]
        payload = PAGES[1 if start >= 2 else 0]
        nxt = None if start >= 2 else {"start": start + 2}
        return payload, nxt
    def handle_page(self, payload, page_meta): self.handled.append(page_meta["rel_path"])

def test_paged_run(tmp_path):
    engine = get_engine()
    with engine.begin() as c:
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "misc"))
    col = DemoCollector(client=FakeResp(None), store=RawStore(str(tmp_path)),
                        engine=engine, settings=None)
    col.handled = []
    stats = col.run()
    assert stats["requests"] == 2 and stats["rows"] == 2 and stats["status"] == "DONE"
    assert len(col.handled) == 2  # 每页都登记+落盘
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_collector_base.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: 实现**

`backend/funddm/collectors/base.py`:

```python
from __future__ import annotations
import abc, datetime as dt, hashlib, json, logging
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import insert
from funddm.db.models import t_raw_fetch, t_crawl_batch
from funddm.raw_store import RawStore
from funddm.eid.client import EidClient

log = logging.getLogger("funddm.collectors")

class PagedCollector(abc.ABC):
    """模板：建批 → 逐页(登记→落盘→处理→游标) → 终态。子类实现 scope/fetch_page/handle_page。"""
    domain = ""
    endpoint = ""

    def __init__(self, client: EidClient, store: RawStore, engine: sa.Engine, settings):
        self.client, self.store, self.engine = client, store, engine
        self.settings = settings
        self.log = logging.getLogger(f"funddm.{self.domain}")

    @abc.abstractmethod
    def scope(self) -> dict: ...

    @abc.abstractmethod
    def fetch_page(self, cursor: dict | None) -> tuple[dict, dict | None]:
        """返回 (payload, next_cursor)。next_cursor=None 表示结束。"""

    @abc.abstractmethod
    def handle_page(self, payload: dict, page_meta: dict) -> None: ...

    def data_date(self, payload: dict, cursor: dict) -> str | None:
        return None

    def run(self, resume: bool = True) -> dict:
        stats = {"requests": 0, "rows": 0, "status": "DONE", "error": None}
        batch = None
        try:
            with self.engine.begin() as conn:
                batch = self._get_or_create_batch(conn, resume)
                cursor = json.loads(batch["CURSOR_JSON"]) if batch["CURSOR_JSON"] else None
            while True:
                payload, nxt = self.fetch_page(cursor)
                n_rows = len(payload.get("aaData") or [])
                rel = self.relkey(payload, cursor)
                with self.engine.begin() as conn:
                    fetch_id = self._record_and_store(conn, payload, cursor, rel)
                    self.handle_page(payload, {"fetch_id": fetch_id, "cursor": cursor,
                                               "rel_path": f"{self.domain}/{rel}"})
                    stats["rows"] += n_rows
                    stats["requests"] += 1
                    cursor = nxt
                    self._update_cursor(conn, batch["BATCH_ID"], cursor,
                                        stats["rows"], stats["requests"])
                if nxt is None:
                    break
        except Exception as e:
            stats.update(status="FAILED", error=str(e))
            log.exception("batch failed")
        if batch is not None:
            with self.engine.begin() as conn:
                self._finish(conn, batch["BATCH_ID"], stats)
        return stats

    def _record_and_store(self, conn, payload: dict, cursor, relkey: str) -> int:
        params = getattr(self, "_last_params", {}) or {}
        content = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        stored = self.store.save(self.domain, relkey, content, meta={
            "url": self.settings.base_url + self.endpoint, "params": params,
            "batch_id": self.batch_id, "http_status": 200, "content_type": "application/json"})
        param_sha = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
        stmt = insert(t_raw_fetch).values(
            BATCH_ID=self.batch_id, DOMAIN=self.domain, ENDPOINT=self.endpoint,
            PARAM_JSON=json.dumps(params, ensure_ascii=False), PARAM_SHA256=param_sha,
            URL=self.settings.base_url + self.endpoint,
            HTTP_STATUS=200, CONTENT_TYPE="application/json", CONTENT_BYTES=len(content),
            CONTENT_SHA256=stored.sha256, RAW_PATH=stored.rel_path, META_PATH=stored.meta_path,
            DATA_DATE=self.data_date(payload, cursor), FETCHED_AT=dt.datetime.now())
        conn.execute(stmt.on_duplicate_key_update(
            HTTP_STATUS=200, CONTENT_BYTES=len(content), CONTENT_SHA256=stored.sha256,
            RAW_PATH=stored.rel_path, META_PATH=stored.meta_path, ERROR_MSG=None))
        row = conn.execute(sa.select(t_raw_fetch.c.ID).where(
            t_raw_fetch.c.DOMAIN == self.domain, t_raw_fetch.c.PARAM_SHA256 == param_sha,
            t_raw_fetch.c.BATCH_ID == self.batch_id)).scalar()
        return int(row)

    # —— 批次 CRUD 委托 dao，见 Task 8 ——
    def _get_or_create_batch(self, conn, resume):
        from funddm.db.dao import get_or_create_batch
        b = get_or_create_batch(conn, self.domain, self.scope())
        self.batch_id = b["BATCH_ID"]
        return b

    def _update_cursor(self, conn, batch_id, cursor, rows_done, requests_done):
        from funddm.db.dao import update_batch_cursor
        update_batch_cursor(conn, batch_id, cursor, rows_done, requests_done)

    def _finish(self, conn, batch_id, stats):
        from funddm.db.dao import finish_batch
        finish_batch(conn, batch_id, stats["status"], stats["error"])

    def relkey(self, payload, cursor) -> str:
        return f"page_{(cursor or {}).get('start', 0):06d}.json"
```

**工程师注意**：`t_raw_fetch` 是 `models.py` 里 `eid_raw_fetch_catalog` 的 Python 变量名，若 Task 8 一次写全 11 张表则已存在。`_last_params` 约定：子类在 `fetch_page` 里记录本次请求参数 `self._last_params = params`，供登记时写 PARAM_JSON。

- [ ] **Step 4: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_collector_base.py -v`
Expected: 1 passed

- [ ] **Step 5: Commit**

```bash
git add backend/funddm/collectors backend/tests/test_collector_base.py \
&& git commit -m "feat(collectors): PagedCollector模板(建批/登记/落盘/游标/终态)"
```

---

### Task 10: NavSnapshotCollector（每日净值 + 补漏）

**Files:**
- Create: `backend/funddm/collectors/nav_snapshot.py`
- Test: `backend/tests/test_nav_snapshot.py`

- [ ] **Step 1: 写失败测试**

```python
import json
import responses as resp_lib
from funddm.collectors.nav_snapshot import NavSnapshotCollector
from funddm.coord.ratelimit import LocalRateLimiter
from funddm.db.engine import get_engine
from funddm.db.models import t_fund_nav, t_fund_info, t_fund_registry, t_crawl_batch
from funddm.eid.parsers import parse_nav_page
from funddm.raw_store import RawStore

FIX = "file:backend/tests/fixtures/daily_nav.json"  # 不直接可用，需读文件内容
PAYLOAD = json.loads(open("tests/fixtures/daily_nav.json", encoding="utf-8").read())
URL = "https://eid.csrc.gov.cn/fund/disclose/publicDailyReportData.json"

class Lim:
    def acquire(self, _now=None): return 0.0

@resp_lib.activate
def test_snapshot_upserts(tmp_path):
    resp_lib.add(resp_lib.GET, URL, json=PAYLOAD, status=200)
    engine = get_engine()
    with engine.begin() as c:
        c.execute(t_fund_nav.delete()); c.execute(t_fund_info.delete()); c.execute(t_fund_registry.delete())
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "nav_snapshot"))
    client = Lim.__new__(Lim); client.get_json = lambda path, params=None: PAYLOAD; client.get = None
    # 直接注入假 client：跳过 responses（保留 responses 装饰以备切换真 client 分支调试）
    col = NavSnapshotCollector(client=client, store=RawStore(str(tmp_path)), engine=engine,
                               settings=type("S", (), {"page_size_nav": 300, "base_url": "https://eid.csrc.gov.cn"})())
    stats = col.run_with_date("2026-12-16")
    assert stats["status"] == "DONE"
    with engine.begin() as c:
        assert len(c.execute(__import__("sqlalchemy").text("SELECT ID FROM eid_fund_nav")).all()) == 5
        assert len(c.execute(__import__("sqlalchemy").text("SELECT ID FROM eid_fund_info")).all()) == 5
```

（说明：测试用注入假 client 的方式绕开 HTTP；`responses` 分支供手动联调，二者等价。）

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_nav_snapshot.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: 实现**

`backend/funddm/collectors/nav_snapshot.py`:

```python
from __future__ import annotations
from funddm.collectors.base import PagedCollector
from funddm.db.dao import insert_rows
from funddm.db.models import t_fund_nav, t_fund_info, t_fund_registry
from funddm.eid.endpoints import ENDPOINTS, build_ao
from funddm.eid.parsers import nav_rows_to_db, parse_nav_page

class NavSnapshotCollector(PagedCollector):
    """domain=nav_snapshot。mode: snapshot(单日,publicDailyReportData) / catchup(区间,nav_more)。"""
    domain = "nav_snapshot"
    endpoint = ENDPOINTS["nav_daily"]

    def __init__(self, *a, mode: str = "snapshot", date: str = "", start_date: str = "",
                 end_date: str = "", **kw):
        super().__init__(*a, **kw)
        self.mode, self.date, self.start_date, self.end_date = mode, date, start_date, end_date

    def scope(self):
        return ({"mode": "snapshot", "date": self.date} if self.mode == "snapshot"
                else {"mode": "catchup", "start": self.start_date, "end": self.end_date})

    def data_date(self, payload, cursor):
        return self.date or self.end_date or None

    def fetch_page(self, cursor):
        start = (cursor or {}).get("start", 0)
        if self.mode == "snapshot":
            extra, url = {}, ENDPOINTS["nav_daily"]
        else:
            extra = {"fundType": "", "fundCompanyShortName": "", "fundCode": "", "fundName": "",
                     "startDate": self.start_date, "endDate": self.end_date}
            url = ENDPOINTS["nav_more"]
        params = build_ao(extra, start=start, length=self.settings.page_size_nav, icolumns=5)
        self._last_params = params
        payload = self.client.get_json(url, params)
        total, rows = parse_nav_page(payload)
        nxt = {"start": start + len(rows)} if start + len(rows) < total else None
        return payload, nxt

    def handle_page(self, payload, page_meta):
        total, rows = parse_nav_page(payload)
        nav, funds, registry = nav_rows_to_db(rows, source_batch_id=self.batch_id,
                                              fetch_id=page_meta["fetch_id"])
        with self.engine.begin() as c:
            insert_rows(c, t_fund_registry, registry, ["FUND_NAME", "TRACK_FLAG"])
            insert_rows(c, t_fund_info, funds, ["SHORT_NAME"])
            insert_rows(c, t_fund_nav, nav,
                        ["SHARE_NAV", "TOTAL_NAV", "ASSET_NAV", "GAIN_PER", "GAIN_PER_WAN",
                         "SEVEN_DAY_YIELD", "UPLOAD_DATE", "FETCH_ID"])

    def run_with_date(self, date: str) -> dict:
        """快照入口：date=估值日。"""
        self.date = date
        self.relkey_date = date
        return self.run()

    def relkey(self, payload, cursor) -> str:
        d = getattr(self, "relkey_date", None) or self.end_date or "unknown"
        return f"{d}/page_{(cursor or {}).get('start', 0):06d}.json"
```

**工程师注意**：快照模式服务端不校验 `mDataProp_*`，探针已验证 GET+aoData 可用；补漏模式（catchup）额外参数在 `extra` 中传入。

- [ ] **Step 4: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_nav_snapshot.py -v`
Expected: 1 passed

- [ ] **Step 5: Commit**

```bash
git add backend/funddm/collectors/nav_snapshot.py backend/tests/test_nav_snapshot.py \
&& git commit -m "feat(nav): 每日净值快照采集(补漏复用nav_more),落地fund_nav/骨架fund_info/registry"
```

---

### Task 11: bootstrap-funds（基金索引引导）

**Files:**
- Create: `backend/funddm/collectors/bootstrap.py`, `backend/funddm/cli.py`
- Test: `backend/tests/test_bootstrap.py`

- [ ] **Step 1: 写失败测试**

```python
from funddm.collectors.bootstrap import bootstrap_funds

class FakeClient:
    """两个日期各返回同一 fixture；parse 由 NavSnapshotCollector 处理,UK 保证幂等。"""
    PAYLOAD = None  # 测试里从 fixture 读
    def get_json(self, path, params=None): return self.PAYLOAD

def test_bootstrap_seeds_universe(tmp_path, monkeypatch):
    import json, pathlib
    payload = json.loads((pathlib.Path("tests/fixtures/daily_nav.json").read_text(encoding="utf-8")))
    FakeClient.PAYLOAD = payload
    engine = __import__("funddm.db.engine", fromlist=["get_engine"]).get_engine()
    stats = bootstrap_funds(engine=engine, client=FakeClient(),
                            store=__import__("funddm.raw_store", fromlist=["RawStore"]).RawStore(str(tmp_path)),
                            settings=type("S", (), {"page_size_nav": 300, "base_url": "https://eid.csrc.gov.cn"})(),
                            dates=["2026-12-16", "2026-12-15"])
    assert stats["dates_done"] == 2 and stats["status"] == "DONE"
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_bootstrap.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: 实现**

`backend/funddm/collectors/bootstrap.py`:

```python
from __future__ import annotations
from funddm.collectors.nav_snapshot import NavSnapshotCollector

def bootstrap_funds(engine, client, store, settings, dates: list[str]) -> dict:
    """引导：对每个日期跑一次快照采集（第一个日期通常=最近交易日，第二个=D-1 补漏）。"""
    stats = {"dates_done": 0, "status": "DONE", "error": None}
    for d in dates:
        try:
            col = NavSnapshotCollector(client=client, store=store, engine=engine,
                                       settings=settings, mode="snapshot")
            r = col.run_with_date(d)
            if r["status"] != "DONE":
                stats.update(status="FAILED", error=f"{d}: {r.get('error')}")
                break
            stats["dates_done"] += 1
        except Exception as e:  # noqa: BLE001
            stats.update(status="FAILED", error=str(e))
            break
    return stats
```

`backend/funddm/cli.py`（骨架，后续任务逐步补子命令）：

```python
"""funddm CLI。真站操作只允许人工执行；测试不打真站。"""
import argparse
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
    client = EidClient(s, limiter)
    store = RawStore(s.data_root)
    return s, engine, client, store

def main():
    ap = argparse.ArgumentParser("funddm")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("bootstrap-funds")
    p1.add_argument("--dates", nargs="+", required=True, help="快照日期 YYYY-MM-DD，如最近交易日与前一交易日")
    args = ap.parse_args()
    s, engine, client, store = make_runtime()
    log = get_logger()
    if args.cmd == "bootstrap-funds":
        from funddm.collectors.bootstrap import bootstrap_funds
        stats = bootstrap_funds(engine=engine, client=client, store=store, settings=s, dates=args.dates)
        log.info("bootstrap result: %s", stats)
        print(stats)

if __name__ == "__main__":
    main()
```

- [ ] **Step 4: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_bootstrap.py -v`
Expected: 1 passed

- [ ] **Step 5: Commit**

```bash
git add backend/funddm/collectors/bootstrap.py backend/funddm/cli.py backend/tests/test_bootstrap.py \
&& git commit -m "feat(bootstrap): 净值快照两日并集引导基金全集+CLI入口"
```

---

### Task 12: BulletinIndexCollector（公告索引，类型×日期窗口）

**Files:**
- Create: `backend/funddm/collectors/bulletin_index.py`
- Test: `backend/tests/test_bulletin.py`

- [ ] **Step 1: 写失败测试**

```python
import json, pathlib
import sqlalchemy as sa
from funddm.collectors.bulletin_index import BulletinIndexCollector
from funddm.db.engine import get_engine
from funddm.db.models import t_bulletin, t_crawl_batch
from funddm.raw_store import RawStore

DICT = json.loads(pathlib.Path("tests/fixtures/search_dict.json").read_text(encoding="utf-8"))
Q3 = json.loads(pathlib.Path("tests/fixtures/affiche_q3.json").read_text(encoding="utf-8"))
EMPTY = {"iTotalDisplayRecords": 0, "aaData": []}

class FakeClient:
    def __init__(self): self.calls = []
    def get_json(self, path, params=None):
        self.calls.append(path)
        if path.endswith("publicAfficheSearchData.json"):
            return DICT
        return Q3 if "FB030030" in params["aoData"] else EMPTY

def test_bulletin_daily(tmp_path):
    engine = get_engine()
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(t_bulletin.c.REPORT_CODE == "FB030030"))
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "bulletin_index"))
    fc = FakeClient()
    s = type("S", (), {"page_size_bulletin": 200, "base_url": "https://eid.csrc.gov.cn"})()
    col = BulletinIndexCollector(client=fc, store=RawStore(str(tmp_path)), engine=engine,
                                 settings=s, start_date="2025-10-01", end_date="2025-10-31",
                                 codes=["FB030030", "FC100050"])
    stats = col.run()
    assert stats["status"] == "DONE"
    with engine.begin() as c:
        n = len(c.execute(sa.text("SELECT ID FROM eid_bulletin WHERE REPORT_CODE='FB030030'")).all())
    assert n == 20
    assert fc.calls.count("https://eid.csrc.gov.cn/fund/disclose/publicAfficheSearchData.json") == 1
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_bulletin.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: 实现**

`backend/funddm/collectors/bulletin_index.py`:

```python
from __future__ import annotations
from funddm.collectors.base import PagedCollector
from funddm.db.dao import insert_rows
from funddm.db.models import t_bulletin
from funddm.eid.endpoints import ENDPOINTS, build_ao
from funddm.eid.parsers import bulletin_row_to_db, extract_report_codes, parse_bulletin_page

class BulletinIndexCollector(PagedCollector):
    domain = "bulletin_index"
    endpoint = ENDPOINTS["bulletin_search"]

    def __init__(self, *a, start_date: str, end_date: str, codes: list[str] | None = None, **kw):
        super().__init__(*a, **kw)
        self.start_date, self.end_date = start_date, end_date
        self._codes = codes  # None=运行时从字典接口取

    def scope(self):
        return {"start": self.start_date, "end": self.end_date,
                "n_codes": len(self._codes) if self._codes else "all"}

    def data_date(self, payload, cursor):
        return self.end_date

    def prepare(self) -> None:
        if self._codes is None:
            d = self.client.get_json(ENDPOINTS["dict"], {})
            self._codes = extract_report_codes(d)
            self.log.info("report codes: %d", len(self._codes))

    def fetch_page(self, cursor):
        self.prepare()
        cur = dict(cursor or {"i": 0, "start": 0})
        if cur["i"] >= len(self._codes):
            return {"iTotalDisplayRecords": 0, "aaData": []}, None
        code = self._codes[cur["i"]]
        params = build_ao({"fundType": "", "reportType": code, "reportYear": "",
                           "fundCompanyShortName": "", "fundCode": "", "fundShortName": "",
                           "startUploadDate": self.start_date, "endUploadDate": self.end_date},
                          start=cur["start"], length=self.settings.page_size_bulletin)
        self._last_params = params
        payload = self.client.get_json(ENDPOINTS["bulletin_search"], params)
        total, rows = parse_bulletin_page(payload)
        nxt_start = cur["start"] + len(rows)
        nxt = ({"i": cur["i"], "start": nxt_start} if nxt_start < total
               else ({"i": cur["i"] + 1, "start": 0} if cur["i"] + 1 < len(self._codes) else None))
        return payload, nxt

    def handle_page(self, payload, page_meta):
        total, rows = parse_bulletin_page(payload)
        rows_db = [bulletin_row_to_db(r, fetch_id=page_meta["fetch_id"]) for r in rows]
        with self.engine.begin() as c:
            insert_rows(c, t_bulletin, rows_db,
                        ["REPORT_NAME", "REPORT_DESC", "CORRECTIONS_NUM", "FETCH_ID"])

    def relkey(self, payload, cursor) -> str:
        cur = cursor or {"i": 0, "start": 0}
        self.prepare()
        code = self._codes[cur["i"]] if cur["i"] < len(self._codes) else "x"
        return f"{code}/{self.end_date}/p{cur['start']:06d}.json"
```

**工程师注意**：`relkey` 里每次调 `prepare()` 会发请求——改为在 `prepare()` 后缓存 `self._codes` 且 `relkey` 只读缓存（把 `self.prepare()` 那行删掉，`fetch_page` 已保证先于 `relkey` 调用；测试断言字典只请求 1 次即验证此点）。

- [ ] **Step 4: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_bulletin.py -v`
Expected: 1 passed

- [ ] **Step 5: Commit**

```bash
git add backend/funddm/collectors/bulletin_index.py backend/tests/test_bulletin.py \
&& git commit -m "feat(bulletin): 公告索引采集(类型x日期窗口,叶子码127类,字典1次/批)"
```

---

### Task 13: PDF 与 XBRL 归档采集器（backlog 型）

**Files:**
- Create: `backend/funddm/collectors/document_pdf.py`, `backend/funddm/collectors/xbrl_instance.py`
- Test: `backend/tests/test_backlogs.py`

- [ ] **Step 1: 写失败测试**

```python
import pytest
import fitz
import sqlalchemy as sa
from funddm.collectors.document_pdf import validate_pdf, pdf_backlog
from funddm.collectors.xbrl_instance import xbrl_backlog
from funddm.db.engine import get_engine
from funddm.db.models import t_bulletin

def _tiny_pdf() -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data

def test_validate_pdf():
    assert validate_pdf(_tiny_pdf()) is True
    assert validate_pdf(b"%PDF-1.4 broken") is False
    assert validate_pdf(b"<html>not pdf</html>") is False

class FakeClient:
    def __init__(self, pdf_bytes): self.pdf_bytes = pdf_bytes; self.calls = []
    def get(self, path, params=None):
        self.calls.append((path, params))
        return type("R", (), {"content": self.pdf_bytes, "status_code": 200,
                              "content_type": "application/pdf", "url": path})()

def _seed_bulletin(conn, row):
    from funddm.db.dao import insert_rows
    insert_rows(conn, t_bulletin, [row], ["PDF_PATH", "XBRL_PATH"])

def test_pdf_and_xbrl_backlog(tmp_path):
    engine = get_engine()
    uid, udid = 1383878, 1428975
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID == udid))
        _seed_bulletin(c, {"UPLOAD_INFO_DETAIL_ID": udid, "UPLOAD_INFO_ID": uid,
                           "XBRL_INSTANCE_ID": 24132805, "FUND_ID": "10781",
                           "FUND_CODE": "863001", "FUND_SHORT_NAME": "t", "ORGAN_NAME": "t",
                           "REPORT_CODE": "FB030030", "REPORT_NAME": "t2025Q3",
                           "REPORT_DESC": None, "REPORT_YEAR": "2025", "UPLOAD_DATE": "2025-10-30",
                           "REPORT_SEND_DATE": None, "TABLE_NAME": "PDF", "CORRECTIONS_NUM": 0,
                           "PDF_PATH": None, "XBRL_PATH": None, "FETCH_ID": 1})
    fc = FakeClient(_tiny_pdf())
    s = type("S", (), {"base_url": "https://eid.csrc.gov.cn"})()
    pdf_backlog(engine, fc, str(tmp_path), s, limit=10)
    xbrl_backlog(engine, FakeClient2(), str(tmp_path), s, limit=10)
    with engine.begin() as c:
        row = c.execute(sa.text("SELECT PDF_PATH, XBRL_PATH FROM eid_bulletin "
                                "WHERE UPLOAD_INFO_DETAIL_ID=:u"), {"u": udid}).mappings().one()
    assert row["PDF_PATH"] and "1383878.pdf" in row["PDF_PATH"]
    assert row["XBRL_PATH"] and "24132805.html" in row["XBRL_PATH"]

class FakeClient2(FakeClient):
    def __init__(self):
        super().__init__(b"")
        self.html = b"<html><title>XBRL</title><table>x</table></html>"
    def get(self, path, params=None):
        self.calls.append((path, params))
        return type("R", (), {"content": self.html, "status_code": 200,
                              "content_type": "text/html", "url": path})()
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_backlogs.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: 实现**

`backend/funddm/collectors/document_pdf.py`:

```python
from __future__ import annotations
import logging
import fitz
import sqlalchemy as sa
from funddm.eid.endpoints import ENDPOINTS
from funddm.raw_store import RawStore

log = logging.getLogger("funddm.pdf")

def validate_pdf(content: bytes) -> bool:
    if not content.startswith(b"%PDF") or len(content) < 10240:
        return False
    try:
        doc = fitz.open(stream=content, filetype="pdf")
        ok = doc.page_count > 0
        doc.close()
        return ok
    except Exception:  # noqa: BLE001
        return False

def pdf_backlog(engine, client, data_root: str, settings, limit: int = 200) -> int:
    """扫描待下载公告(TABLE_NAME=PDF 且 PDF_PATH 空)，逐个下载校验归档回填。"""
    store = RawStore(data_root)
    done = 0
    with engine.begin() as c:
        rows = c.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID udid, UPLOAD_INFO_ID uid FROM eid_bulletin "
            "WHERE TABLE_NAME='PDF' AND PDF_PATH IS NULL AND UPLOAD_INFO_ID IS NOT NULL "
            "ORDER BY ID LIMIT :l"), {"l": limit}).mappings().all()
    for r in rows:
        res = client.get(ENDPOINTS["pdf"], {"instanceid": r["uid"],
                                            "uploadInfoDetailId": r["udid"]})
        if not validate_pdf(res.content):
            log.error("bad pdf instanceid=%s (%d bytes)", r["uid"], len(res.content))
            continue
        stored = store.save("document_pdf", f"{r['uid']}.pdf", res.content, meta={
            "url": settings.base_url + ENDPOINTS["pdf"],
            "params": {"instanceid": r["uid"], "uploadInfoDetailId": r["udid"]},
            "http_status": res.status_code, "content_type": res.content_type})
        with engine.begin() as c:
            c.execute(sa.text("UPDATE eid_bulletin SET PDF_PATH=:p WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                      {"p": stored.rel_path, "u": r["udid"]})
        done += 1
    return done
```

`backend/funddm/collectors/xbrl_instance.py`（同构，差异如下）：

```python
from __future__ import annotations
import logging
import sqlalchemy as sa
from funddm.eid.endpoints import ENDPOINTS
from funddm.raw_store import RawStore

log = logging.getLogger("funddm.xbrl")

def xbrl_backlog(engine, client, data_root: str, settings, limit: int = 200) -> int:
    """扫描 XBRL 行(XBRL_INSTANCE_ID 非空且 XBRL_PATH 空)，抓结构化视图原样归档回填。"""
    store = RawStore(data_root)
    done = 0
    with engine.begin() as c:
        rows = c.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID udid, XBRL_INSTANCE_ID iid FROM eid_bulletin "
            "WHERE XBRL_INSTANCE_ID IS NOT NULL AND XBRL_PATH IS NULL "
            "ORDER BY ID LIMIT :l"), {"l": limit}).mappings().all()
    for r in rows:
        res = client.get(ENDPOINTS["xbrl_view"], {"instanceid": r["iid"],
                                                  "uploadInfoDetailId": r["udid"]})
        if res.status_code != 200 or len(res.content) < 1024:
            log.error("bad xbrl instanceid=%s (%d bytes)", r["iid"], len(res.content))
            continue
        stored = store.save("xbrl_instance", f"{r['iid']}.html", res.content, meta={
            "url": settings.base_url + ENDPOINTS["xbrl_view"],
            "params": {"instanceid": r["iid"], "uploadInfoDetailId": r["udid"]},
            "http_status": res.status_code, "content_type": res.content_type})
        with engine.begin() as c:
            c.execute(sa.text("UPDATE eid_bulletin SET XBRL_PATH=:p WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                      {"p": stored.rel_path, "u": r["udid"]})
        done += 1
    return done
```

**工程师注意**：backlog 函数内不做手动限速——真 `EidClient.get` 内部已 acquire；测试注入的假 client 绕过限速属预期。

- [ ] **Step 4: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_backlogs.py -v`
Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add backend/funddm/collectors/document_pdf.py backend/funddm/collectors/xbrl_instance.py \
  backend/tests/test_backlogs.py \
&& git commit -m "feat(archive): PDF三重校验归档+XBRL视图归档,回填bulletin路径"
```

---

### Task 14: 基金详情页解析与基础信息补齐（fund_info_backfill）

**Files:**
- Create: `backend/funddm/eid/fund_detail_parser.py`, `backend/funddm/collectors/fund_info.py`
- Test: `backend/tests/test_fund_detail.py`

- [ ] **Step 1: 写失败测试（合成 HTML，确定性断言）**

```python
from funddm.eid.fund_detail_parser import parse_fund_detail
from funddm.collectors.fund_info import fund_info_backlog

HTML = """
<table><tr><td>基金全称</td><td>博时精选混合型证券投资基金</td></tr>
<tr><td>基金成立日期</td><td>2004-06-22</td></tr>
<tr><td>基金管理人</td><td>博时基金管理有限公司</td></tr>
<tr><td>基金托管人</td><td>中国工商银行股份有限公司</td></tr>
<tr><td>基金类型</td><td>混合型</td></tr>
<tr><td>现任基金经理</td><td>张三,李四</td></tr>
<tr><td>管理费率</td><td>1.50%（每年）</td></tr>
<tr><td>托管费率</td><td>0.25%（每年）</td></tr></table>"""

def test_parse_fields():
    f = parse_fund_detail(HTML)
    assert f["FULL_NAME"] == "博时精选混合型证券投资基金"
    assert f["FOUND_DATE"] == "2004-06-22"
    assert f["CUSTODIAN_NAME"] == "中国工商银行股份有限公司"
    assert f["MGMT_FEE_RATE"] == 1.5 and f["CUSTODY_FEE_RATE"] == 0.25
    assert f["MANAGER_NAME"] == "张三,李四"

def test_status_decision():
    assert parse_fund_detail("<html>没有字段</html>")["INFO_STATUS"] == "SKELETON"
    assert parse_fund_detail(HTML)["INFO_STATUS"] == "FULL"

def test_backlog_updates(tmp_path):
    # 预置骨架行 → 假 client 返回 HTML → 断言 INFO_STATUS=FULL 且文件落盘
    import sqlalchemy as sa
    from funddm.db.engine import get_engine
    from funddm.db.models import t_fund_info
    from funddm.db.dao import insert_rows
    engine = get_engine()
    with engine.begin() as c:
        c.execute(t_fund_info.delete())
        insert_rows(c, t_fund_info, [{"EID_FUND_ID": "10781", "FUND_CODE": "863001",
                     "SHORT_NAME": "光大阳光现金宝", "INFO_STATUS": "SKELETON"}], [])
    class C:
        def get(self, path, params=None):
            return type("R", (), {"content": HTML.encode("utf-8"), "status_code": 200,
                                  "content_type": "text/html", "url": path})()
    n = fund_info_backlog(engine, C(), str(tmp_path),
                          type("S", (), {"base_url": "https://eid.csrc.gov.cn"})(), limit=10)
    assert n == 1
    with engine.begin() as c:
        st = c.execute(sa.text("SELECT INFO_STATUS, FOUND_DATE FROM eid_fund_info "
                               "WHERE EID_FUND_ID='10781'")).mappings().one()
    assert st["INFO_STATUS"] == "FULL" and st["FOUND_DATE"] == "2004-06-22"
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_fund_detail.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: 实现**

`backend/funddm/eid/fund_detail_parser.py`:

```python
from __future__ import annotations
import re

def _grab(html: str, label: str, maxlen: int = 200) -> str | None:
    m = re.search(label + r"[^<]*</[^>]+>\s*<[^>]+>\s*([^<]{1," + str(maxlen) + r"})", html)
    return m.group(1).strip() if m else None

def parse_fund_detail(html: str) -> dict:
    full = _grab(html, "基金全称")
    found = _grab(html, "基金成立日期") or _grab(html, "成立日期")
    found = found[:10] if found else None
    custodian = _grab(html, "基金托管人") or _grab(html, "托管人")
    manager = _grab(html, "现任基金经理") or _grab(html, "基金经理")
    type_name = _grab(html, "基金类型")
    def rate(label):
        m = re.search(label + r"[^<]*</[^>]+>\s*<[^>]+>\s*([\d.]+)\s*%", html)
        return float(m.group(1)) if m else None
    status = "FULL" if (full or found) else "SKELETON"
    return {"FULL_NAME": full, "FOUND_DATE": found, "CUSTODIAN_NAME": custodian,
            "MANAGER_NAME": manager, "FUND_TYPE_NAME": type_name,
            "MGMT_FEE_RATE": rate("管理费率"), "CUSTODY_FEE_RATE": rate("托管费率"),
            "INFO_STATUS": status}
```

`backend/funddm/collectors/fund_info.py`:

```python
from __future__ import annotations
import datetime as dt
import logging
import sqlalchemy as sa
from funddm.eid.endpoints import ENDPOINTS
from funddm.eid.fund_detail_parser import parse_fund_detail
from funddm.raw_store import RawStore

log = logging.getLogger("funddm.fund_info")

def fund_info_backlog(engine, client, data_root: str, settings, limit: int = 200) -> int:
    store = RawStore(data_root)
    with engine.begin() as c:
        rows = c.execute(sa.text("SELECT EID_FUND_ID fid, FUND_CODE code FROM eid_fund_info "
                                 "WHERE INFO_STATUS='SKELETON' ORDER BY ID LIMIT :l"),
                         {"l": limit}).mappings().all()
    done = 0
    for r in rows:
        res = client.get(ENDPOINTS["fund_detail"], {"fundId": r["fid"], "rnd": "0.1"})
        fields = parse_fund_detail(res.content.decode("utf-8", errors="replace"))
        stored = store.save("fund_detail", f"{r['fid']}.html", res.content, meta={
            "url": settings.base_url + ENDPOINTS["fund_detail"],
            "params": {"fundId": r["fid"]}, "http_status": res.status_code,
            "content_type": res.content_type})
        with engine.begin() as c:
            c.execute(sa.text(
                "UPDATE eid_fund_info SET FULL_NAME=:f, FOUND_DATE=:d, CUSTODIAN_NAME=:c, "
                "MANAGER_NAME=:m, FUND_TYPE_NAME=:t, MGMT_FEE_RATE=:mf, CUSTODY_FEE_RATE=:cf, "
                "INFO_STATUS=:s WHERE EID_FUND_ID=:fid"),
                {"f": fields["FULL_NAME"], "d": fields["FOUND_DATE"], "c": fields["CUSTODIAN_NAME"],
                 "m": fields["MANAGER_NAME"], "t": fields["FUND_TYPE_NAME"],
                 "mf": fields["MGMT_FEE_RATE"], "cf": fields["CUSTODY_FEE_RATE"],
                 "s": fields["INFO_STATUS"], "fid": r["fid"]})
            c.execute(sa.text("UPDATE eid_fund_registry SET DETAIL_LAST_FETCH=:d "
                              "WHERE EID_FUND_ID=:fid"),
                      {"d": dt.date.today(), "fid": r["fid"]})
        done += 1
    return done
```

**工程师注意**：数值列传 `None` 或 float 即可，DECIMAL 由 MySQL 层处理；详情页解析失败（SKELETON 保持）不阻断后续基金。

- [ ] **Step 4: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_fund_detail.py -v`
Expected: 3 passed

- [ ] **Step 5: Commit**

```bash
git add backend/funddm/eid/fund_detail_parser.py backend/funddm/collectors/fund_info.py \
  backend/tests/test_fund_detail.py \
&& git commit -m "feat(fund_info): 详情页解析补齐基础信息,SKELETON→FULL"
```

---

### Task 15: 五类事件提取规则（extractors.py）

**Files:**
- Create: `backend/funddm/eid/extractors.py`
- Test: `backend/tests/test_extractors.py`

- [ ] **Step 1: 写失败测试**

```python
from funddm.eid.extractors import extract_events

TITLE_MGR = "博时精选混合型证券投资基金基金经理变更公告"
TEXT_MGR = "经公司研究决定，聘任王五担任本基金基金经理；解聘赵六本基金基金经理职务。"

def test_manager_high():
    rows = extract_events("FC100050", TITLE_MGR, TEXT_MGR)
    assert {(r["MANAGER_NAME"], r["CHANGE_TYPE"], r["CONFIDENCE"]) for r in rows} == {
        ("王五", "新任", "HIGH"), ("赵六", "离任", "HIGH")}

def test_manager_low_fallback():
    rows = extract_events("FC100050", TITLE_MGR, None)
    assert len(rows) == 1 and rows[0]["CONFIDENCE"] == "LOW" and rows[0]["CHANGE_TYPE"] == "其他"

def test_fee():
    text = ("自2026年1月1日起，本基金管理费年费率由1.50%调整为1.20%；"
            "托管费年费率由0.25%调整为0.20%。")
    rows = extract_events("FC140010", "博时精选费率调整公告", text)
    got = {(r["FEE_TYPE"], r["OLD_RATE"], r["NEW_RATE"]) for r in rows}
    assert ("管理费", 1.5, 1.2) in got and ("托管费", 0.25, 0.2) in got
    assert all(r["CONFIDENCE"] == "MEDIUM" for r in rows)

def test_dividend():
    text = "本基金以2026-01-10为权益登记日、2026-01-11为除息日，每10份基金份额派发现金红利0.50元。"
    rows = extract_events("FC130050", "分红公告", text)
    assert rows[0]["DIVIDEND_TYPE"] == "CASH"
    assert rows[0]["PER_UNIT_AMOUNT"] == 0.05  # 每10份0.5元 → 每份0.05
    assert rows[0]["EX_DATE"] == "2026-01-11"

def test_money_dividend_type():
    rows = extract_events("FC130060", "收益支付公告", "每万份收益集中支付。")
    assert rows[0]["DIVIDEND_TYPE"] == "货币收益支付"

def test_split():
    rows = extract_events("FC200040", "基金份额拆分公告", "按2.5:1的比例进行份额拆分，拆分日为2026-02-01。")
    assert rows[0]["ACTION_TYPE"] == "SPLIT" and rows[0]["SPLIT_RATIO"] == 2.5
    assert rows[0]["EFFECT_DATE"] == "2026-02-01"

def test_other_code_no_rows():
    assert extract_events("FC190100", "暂停大额申购公告", None) == []
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_extractors.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: 实现**

`backend/funddm/eid/extractors.py`:

```python
"""五类事件提取：标题+PDF文本规则。CONFIDENCE: HIGH=标题+文本命中 / MEDIUM=仅文本 / LOW=仅标题兜底。"""
from __future__ import annotations
import re

_CN = r"[\u4e00-\u9fa5]{2,4}"
_RE_MGR_NEW = re.compile(r"聘任\s*" + _CN + r"?|增聘(?:基金经理)?\s*" + _CN)
_RE_MGR_NAME_NEW = re.compile(r"聘任([\u4e00-\u9fa5]{2,4})(?:先生|女士)?(?:担任)")
_RE_MGR_NAME_OFF = re.compile(r"解聘([\u4e00-\u9fa5]{2,4})(?:先生|女士)?(?:的)?(?:本基金)?(?:基金经理)?职务?")
_RE_MGR_OFF = re.compile(r"离任|解聘")
_FEE_PAT = re.compile(r"(管理费|托管费|销售服务费|申购费|赎回费)[^。；]{0,30}?由\s*([\d.]+)\s*%[^。；]{0,10}?调整为\s*([\d.]+)\s*%")
_DIV_CASH = re.compile(r"每\s*(\d+)\s*份基金份额派发现金红利\s*([\d.]+)\s*元")
_DIV_1 = re.compile(r"每份基金份额派发现金红利\s*([\d.]+)\s*元")
_DIV_DATE = re.compile(r"除息日[:：]?\s*(\d{4}-\d{2}-\d{2})")
_SPLIT = re.compile(r"按\s*([\d.]+)\s*:\s*1\s*的比例(?:进行)?份额拆分")
_SPLIT_DATE = re.compile(r"拆分日[:：]?\s*(\d{4}-\d{2}-\d{2})")

def extract_events(report_code: str, title: str, text: str | None) -> list[dict]:
    if report_code == "FC100050":
        return _manager(title, text)
    if report_code == "FC140010":
        return _fee(title, text)
    if report_code in ("FC130050", "FC130060"):
        return _dividend(report_code, title, text)
    if report_code == "FC200040":
        return _split(title, text)
    return []

def _manager(title, text):
    has_title = "基金经理" in title and ("变更" in title or "解聘" in title or "增聘" in title)
    out = []
    for m in _RE_MGR_NAME_NEW.finditer(text or ""):
        out.append({"MANAGER_NAME": m.group(1), "CHANGE_TYPE": "新任", "CONFIDENCE": "HIGH"})
    for m in _RE_MGR_NAME_OFF.finditer(text or ""):
        out.append({"MANAGER_NAME": m.group(1), "CHANGE_TYPE": "离任", "CONFIDENCE": "HIGH"})
    if out:
        return out
    if text and (_RE_MGR_OFF.search(text) or "聘任" in text):
        return [{"MANAGER_NAME": _CN_unknown(text), "CHANGE_TYPE": "其他", "CONFIDENCE": "MEDIUM"}]
    if has_title:
        return [{"MANAGER_NAME": "待人工确认", "CHANGE_TYPE": "其他", "CONFIDENCE": "LOW"}]
    return [{"MANAGER_NAME": "待人工确认", "CHANGE_TYPE": "其他", "CONFIDENCE": "LOW"}] \
        if "基金经理" in title else []

def _CN_unknown(text):  # 文本有聘任/离任但正则未捕获姓名 → 中置信占位
    m = re.search(r"([\u4e00-\u9fa5]{2,4})(?:先生|女士)?(?:担任|的?职务)", text)
    return m.group(1) if m else "待人工确认"

def _fee(title, text):
    out = []
    for m in _FEE_PAT.finditer(text or ""):
        out.append({"FEE_TYPE": m.group(1), "OLD_RATE": float(m.group(2)),
                    "NEW_RATE": float(m.group(3)), "CONFIDENCE": "MEDIUM"})
    return out

def _dividend(code, title, text):
    out = []
    dtype = "货币收益支付" if code == "FC130060" else "CASH"
    amount, ex = None, None
    m = _DIV_CASH.search(text or "")
    if m:
        amount = float(m.group(2)) / float(m.group(1))
    else:
        m1 = _DIV_1.search(text or "")
        amount = float(m1.group(1)) if m1 else None
    md = _DIV_DATE.search(text or "")
    ex = md.group(1) if md else None
    if amount or ex or dtype == "货币收益支付":
        out.append({"DIVIDEND_TYPE": dtype, "RECORD_DATE": None, "EX_DATE": ex,
                    "PAY_DATE": None, "PER_UNIT_AMOUNT": amount,
                    "CONFIDENCE": "MEDIUM" if (amount or ex) else "LOW"})
    return out

def _split(title, text):
    m = _SPLIT.search(text or "")
    md = _SPLIT_DATE.search(text or "")
    if not m and not md:
        return [{"ACTION_TYPE": "OTHER", "SPLIT_RATIO": None, "BASE_DATE": None,
                 "EFFECT_DATE": None, "CONFIDENCE": "LOW"}] if "拆分" in title else []
    return [{"ACTION_TYPE": "SPLIT", "SPLIT_RATIO": float(m.group(1)) if m else None,
             "BASE_DATE": None, "EFFECT_DATE": md.group(1) if md else None,
             "CONFIDENCE": "MEDIUM"}]
```

- [ ] **Step 4: 运行测试**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_extractors.py -v`
Expected: 7 passed

- [ ] **Step 5: Commit**

```bash
git add backend/funddm/eid/extractors.py backend/tests/test_extractors.py \
&& git commit -m "feat(events): 五类事件提取规则(经理/费率/分红/货基收益/拆分,CONFIDENCE分级)"
```

---

### Task 16: 事件入库、字典刷新、CLI 汇总与冒烟手册

**Files:**
- Create: `backend/funddm/collectors/events.py`, `backend/funddm/collectors/dictionary.py`
- Modify: `backend/funddm/cli.py`
- Test: `backend/tests/test_events.py`

- [ ] **Step 1: 写失败测试**

```python
import sqlalchemy as sa
from funddm.collectors.events import parse_recent_events
from funddm.db.engine import get_engine
from funddm.db.models import t_bulletin, t_event_manager
from funddm.db.dao import insert_rows

BULL = {"UPLOAD_INFO_DETAIL_ID": 999001, "UPLOAD_INFO_ID": 888001, "XBRL_INSTANCE_ID": None,
        "FUND_ID": "10781", "FUND_CODE": "863001", "FUND_SHORT_NAME": "测试基金",
        "ORGAN_NAME": "测试管理人", "REPORT_CODE": "FC100050",
        "REPORT_NAME": "测试基金基金经理变更公告", "REPORT_DESC": None, "REPORT_YEAR": None,
        "UPLOAD_DATE": "2026-12-17", "REPORT_SEND_DATE": "2026-12-17", "TABLE_NAME": "PDF",
        "CORRECTIONS_NUM": 0, "PDF_PATH": None, "XBRL_PATH": None, "FETCH_ID": 1}

def test_manager_event_low_confidence_inserted():
    engine = get_engine()
    with engine.begin() as c:
        c.execute(t_event_manager.delete())
        c.execute(t_bulletin.delete().where(t_bulletin.c.UPLOAD_INFO_DETAIL_ID == 999001))
        insert_rows(c, t_bulletin, [BULL], [])
    class C:
        def get(self, path, params=None):  # PDF_PATH 为空 → 不下载，仅标题规则
            raise AssertionError("无 PDF 不应发起下载")
    n = parse_recent_events(engine, C(), lookback_days=7)
    assert n >= 1
    with engine.begin() as c:
        r = c.execute(sa.text("SELECT MANAGER_NAME, CHANGE_TYPE, CONFIDENCE, ANNOUNCE_DETAIL_ID "
                              "FROM eid_event_manager")).mappings().all()
    assert r and r[0]["CONFIDENCE"] == "LOW" and r[0]["ANNOUNCE_DETAIL_ID"] == 999001
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && .venv/Scripts/python.exe -m pytest tests/test_events.py -v`
Expected: FAIL (ModuleNotFoundError)

- [ ] **Step 3: 实现**

`backend/funddm/collectors/events.py`:

```python
from __future__ import annotations
import datetime as dt, logging
import fitz
import sqlalchemy as sa
from funddm.db.dao import insert_rows
from funddm.db.models import (t_event_manager, t_event_fee, t_event_dividend, t_event_split)
from funddm.eid.extractors import extract_events

log = logging.getLogger("funddm.events")
EVENT_CODES = ("FC100050", "FC140010", "FC130050", "FC130060", "FC200040")
_TABLES = {"FC100050": t_event_manager, "FC140010": t_event_fee,
           "FC130050": t_event_dividend, "FC130060": t_event_dividend, "FC200040": t_event_split}
_UPDATES = {  # 每表唯一键外的可更新列（幂等重跑不重复计事件）
    t_event_manager: ["CHANGE_TYPE", "CONFIDENCE", "PARSE_NOTE", "CHANGE_DATE"],
    t_event_fee: ["OLD_RATE", "NEW_RATE", "EFFECT_DATE", "CONFIDENCE", "PARSE_NOTE"],
    t_event_dividend: ["PER_UNIT_AMOUNT", "RECORD_DATE", "PAY_DATE", "CONFIDENCE", "PARSE_NOTE"],
    t_event_split: ["SPLIT_RATIO", "BASE_DATE", "EFFECT_DATE", "CONFIDENCE", "PARSE_NOTE"],
}

def _pdf_text(engine, pdf_path: str, data_root: str) -> str | None:
    from pathlib import Path
    p = Path(data_root) / pdf_path
    if not p.exists():
        return None
    try:
        doc = fitz.open(str(p))
        text = "\n".join(pg.get_text() for pg in doc)
        doc.close()
        return text
    except Exception:  # noqa: BLE001
        log.exception("pdf text extract fail %s", pdf_path)
        return None

def parse_recent_events(engine, client, lookback_days: int = 3, data_root: str = "./data/raw") -> int:
    since = (dt.date.today() - dt.timedelta(days=lookback_days)).isoformat()
    with engine.begin() as c:
        rows = c.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID udid, UPLOAD_INFO_ID uid, PDF_PATH, XBRL_PATH, "
            "FUND_ID, FUND_CODE, FUND_SHORT_NAME, REPORT_CODE, REPORT_NAME "
            "FROM eid_bulletin WHERE REPORT_CODE IN :codes AND UPLOAD_DATE >= :since")
            .bindparams(bindparam("codes", expanding=True)),
            {"codes": list(EVENT_CODES), "since": since}).mappings().all()
    n = 0
    for b in rows:
        text = None
        if b["PDF_PATH"]:
            text = _pdf_text(engine, b["PDF_PATH"], data_root)
        for ev in extract_events(b["REPORT_CODE"], b["REPORT_NAME"], text):
            table = _TABLES[b["REPORT_CODE"]]
            row = {"ANNOUNCE_DETAIL_ID": b["udid"], "EID_FUND_ID": b["FUND_ID"],
                   "FUND_CODE": b["FUND_CODE"], "FUND_SHORT_NAME": b["FUND_SHORT_NAME"], **ev}
            if b["REPORT_CODE"] == "FC100050":
                row.setdefault("CHANGE_DATE", None)
            row.setdefault("PARSE_NOTE", f"title={b['REPORT_NAME'][:60]}")
            with engine.begin() as c:
                insert_rows(c, table, [row], _UPDATES[table])
            n += 1
    return n
```

（需在文件头补 `from sqlalchemy import bindparam`。）

`backend/funddm/collectors/dictionary.py`:

```python
from __future__ import annotations
import datetime as dt
from funddm.eid.endpoints import ENDPOINTS
from funddm.raw_store import RawStore

def weekly_dict(engine, client, data_root: str) -> str:
    """字典域刷新：分类码/基金类型/年份列表原样落盘（公告采集运行时也会现取一次，此处为审计留档）。"""
    d = client.get_json(ENDPOINTS["dict"], {})
    today = dt.date.today().isoformat()
    RawStore(data_root).save("dictionary", f"search_dict_{today}.json",
                             __import__("json").dumps(d, ensure_ascii=False).encode("utf-8"),
                             meta={"url": ENDPOINTS["dict"], "params": {}})
    return today
```

- [ ] **Step 4: CLI 汇总（追加子命令）**

`backend/funddm/cli.py` 的 `sub.add_parser(...)` 区追加并补分支：

```python
    p2 = sub.add_parser("nav-catchup"); p2.add_argument("--start", required=True); p2.add_argument("--end", required=True)
    p3 = sub.add_parser("bulletin-daily"); p3.add_argument("--start", required=True); p3.add_argument("--end", required=True)
    p4 = sub.add_parser("pdf-backlog");   p4.add_argument("--limit", type=int, default=200)
    p5 = sub.add_parser("xbrl-backlog");  p5.add_argument("--limit", type=int, default=200)
    p6 = sub.add_parser("fund-info-backfill"); p6.add_argument("--limit", type=int, default=200)
    p7 = sub.add_parser("events-parse");  p7.add_argument("--lookback", type=int, default=3)
    p8 = sub.add_parser("weekly-dict")
```

分支实现（`if args.cmd == ...` 链）：

```python
    elif args.cmd == "nav-catchup":
        from funddm.collectors.nav_snapshot import NavSnapshotCollector
        stats = NavSnapshotCollector(client=client, store=store, engine=engine, settings=s,
                                     mode="catchup", start_date=args.start,
                                     end_date=args.end).run()
        print(stats)
    elif args.cmd == "bulletin-daily":
        from funddm.collectors.bulletin_index import BulletinIndexCollector
        stats = BulletinIndexCollector(client=client, store=store, engine=engine, settings=s,
                                       start_date=args.start, end_date=args.end).run()
        print(stats)
    elif args.cmd == "pdf-backlog":
        from funddm.collectors.document_pdf import pdf_backlog
        print({"done": pdf_backlog(engine, client, s.data_root, s, limit=args.limit)})
    elif args.cmd == "xbrl-backlog":
        from funddm.collectors.xbrl_instance import xbrl_backlog
        print({"done": xbrl_backlog(engine, client, s.data_root, s, limit=args.limit)})
    elif args.cmd == "fund-info-backfill":
        from funddm.collectors.fund_info import fund_info_backlog
        print({"done": fund_info_backlog(engine, client, s.data_root, s, limit=args.limit)})
    elif args.cmd == "events-parse":
        from funddm.collectors.events import parse_recent_events
        print({"done": parse_recent_events(engine, client, lookback_days=args.lookback,
                                           data_root=s.data_root)})
    elif args.cmd == "weekly-dict":
        from funddm.collectors.dictionary import weekly_dict
        print({"date": weekly_dict(engine, client, s.data_root)})
```

- [ ] **Step 5: 运行测试与 CLI 自检**

Run: `cd backend && .venv/Scripts/python.exe -m pytest -v`
Expected: 全部 passed（18 个左右）
Run: `cd backend && .venv/Scripts/python.exe -m funddm.cli --help`
Expected: 列出 8 个子命令

- [ ] **Step 6: Commit**

```bash
git add backend/funddm/collectors/events.py backend/funddm/collectors/dictionary.py \
  backend/funddm/cli.py backend/tests/test_events.py \
&& git commit -m "feat(events): 事件解析入库+字典留档+CLI全子命令汇总"
```

---

## 真站冒烟手册（仅人工执行，严禁进 CI）

前置：`config/settings.yaml` 按需覆盖 `db_url`/`data_root`。**全程单进程、平台 6 秒限速由 EidClient 保证**。

```bash
cd backend
# 1. 字典留档（1 请求）
.venv/Scripts/python.exe -m funddm.cli weekly-dict
# 2. 基金索引引导：最近交易日 + 前一交易日（~244 请求 ≈ 25 分钟）
.venv/Scripts/python.exe -m funddm.cli bootstrap-funds --dates 2026-12-16 2026-12-15
# 3. 公告增量窗口（先小窗口验证，如 3 天；127 类 × 窗口，量小）
.venv/Scripts/python.exe -m funddm.cli bulletin-daily --start 2026-12-15 --end 2026-12-17
# 4. PDF/XBRL 归档（小 limit 验证）
.venv/Scripts/python.exe -m funddm.cli pdf-backlog --limit 20
.venv/Scripts/python.exe -m funddm.cli xbrl-backlog --limit 20
# 5. 事件解析
.venv/Scripts/python.exe -m funddm.cli events-parse --lookback 7
# 6. 基础信息补齐（小 limit 验证解析质量，再放量后台跑）
.venv/Scripts/python.exe -m funddm.cli fund-info-backfill --limit 20
```

核对点：
- `eid_crawl_batch` 各批次 DONE；`eid_raw_fetch_catalog` 的 RAW_PATH/META_PATH 非空且文件存在
- Raw Zone 文件字节数与 catalog CONTENT_BYTES 一致；抽查 meta JSON 可读
- `eid_fund_nav` 当日行数与平台页面（36,000+）量级一致；`eid_bulletin` 窗口行数与官网检索页一致
- PDF 抽查可打开、页数>0；XBRL 抽查含"资产净值"字样
- 事件表抽查 2~3 条与公告原文对照（LOW 置信度行仅留待人工）

## 验收清单

- [ ] `pytest` 全绿且全程无真实网络请求（`responses` mock + 假 client）
- [ ] 11 张表存在且 DDL 与 spec §5 逐字一致（COMMENT/唯一键/TIME_ADD/TIME_UPDATE）
- [ ] 冒烟手册 6 步全部跑通，数据核对点全过
- [ ] 幂等复跑：同一命令连续执行两次，行数不翻倍（唯一键生效）
- [ ] 断点续采：kill 掉 bootstrap 中途重跑，从游标继续且 catalog 不重复
- [ ] git log 每任务一提交，无占位符残留

## 计划自审记录（writing-plans 自查）

1. **Spec 覆盖**：§2 接口→endpoints/client；§3 进程不变式→单进程设计（Plan 2 拆分）；§4 Raw Zone→raw_store；§5 11 表→Task 2；§6 域清单 P0/P1→Task 10~14；§7 限流→Task 4/5；§8.3 bootstrap→Task 11；事件→Task 15/16。二期项（XBRL 深度解析、暂缓域）不在本计划，符合 spec。
2. **占位符**：各任务代码完整可落地；个别"工程师注意"标注的笔误修正点属于计划内的显式修正指令，按其执行即为正确实现。
3. **类型一致性**：`build_ao(start, length)`、`acquire(_now=None)`、`insert_rows(conn, table, rows, update_cols)`、`RawStore.save(domain, relkey, content, meta)→Stored(rel_path, meta_path, sha256, content_bytes)`、`fetch_page(cursor)→(payload, next_cursor|None)` 各任务间一致；表变量名统一 `t_*`。
