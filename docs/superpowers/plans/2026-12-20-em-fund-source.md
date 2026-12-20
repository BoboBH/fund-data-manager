# 天天基金网双 pipeline（em_fund_nav / em_fund_div）实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 接入天天基金网数据源：全市场净值快照 pipeline 落 `em_fund_nav`、分红事件 pipeline 落 `em_fund_div`，raw-first 归档 + 批次/目录/健康簿记全套，限流强制（项目规则）。

**Architecture:** 新增 `funddm/em/` 源包（client / parsers / rawreg / nav / div 五个模块），与 `eid_*` 体系平级但独立——不复用 EID 的 `PagedCollector`（信封/URL 拼接假设不同），只复用 dao 层（`get_or_create_batch`/`update_batch_cursor`/`finish_batch`/`insert_rows`/`record_health`/`is_backed_off`）与 `RawStore`。表经 alembic 0013 迁移 + models.py 镜像。响应为 JS 变量体（非 JSON），解析用括号平衡提取 + 分段 json.loads（`indexsy` 尾逗号使整体解析必败）。

**Tech Stack:** Python 3.12（backend/.venv）、SQLAlchemy 2 Core + PyMySQL、requests、alembic、pytest。

**设计文档:** `docs/superpowers/specs/2026-12-20-em-fund-source-design.md`（端点实证/字段布局/表 DDL/错误处理语义，实现时对照 §2 字段表与 §5 语义）。

**测试纪律（必读）:**
- 测试不打真站：fixtures 已冻结提交（Task 1），fake client 注入。
- dev 库哨兵隔离：测试数据基金码一律 `ZZ%` 段、nav 批次日 `2099-01-01`、div 年份 `9999`；清理 DELETE 条件不得出现真实形状字面量（`test_test_hygiene.py` 静态哨兵会拦截 `'0\d{5}'` 形基金码等）。
- Python 一律走 venv：`cd backend && .venv/Scripts/python.exe -m pytest ...`。
- 限流是项目规则：所有 HTML 爬虫请求必须过 `LocalRateLimiter`（EmClient 内实现，测试用 fake limiter 计数不断流）。

---

### Task 1: 提交冻结 fixtures

**Files:**
- 已落盘待提交: `backend/tests/fixtures/em_nav_sample.txt`（798B，真站 lx=0 页宽3 样本）
- 已落盘待提交: `backend/tests/fixtures/em_div_sample.txt`（13103B，真站 dt=8 FSRQ year=2026 样本）

- [ ] **Step 1: 校验 fixtures 结构完整性**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -c "import re,json,io,sys; sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding='utf-8'); s=open('tests/fixtures/em_nav_sample.txt',encoding='utf-8').read(); rows=json.loads(re.search(r'datas:(\[\[.*?\]\]),count',s,re.S).group(1)); print(len(rows), re.search(r'record:\"(\d+)\"',s).group(1), re.search(r'pages:\"(\d+)\"',s).group(1), re.search(r'showday:(\[[^\]]*\])',s).group(1)); d=open('tests/fixtures/em_div_sample.txt',encoding='utf-8').read(); print(re.search(r'pageinfo = \[([^\]]*)\]',d).group(1), len(json.loads(re.search(r'jjfh_data=(\[.*?\]);',d,re.S).group(1))))"`

Expected 输出:
```
3 26294 8765 showday:["2026-12-18","2026-12-17"]
67, 100, 1 100
```
不符则 fixtures 被污染，重新按设计文档 §2 的 curl 参数抓取（Referer 必带）。

- [ ] **Step 2: Commit**

```bash
cd d:/git/fund-data-manager && git add backend/tests/fixtures/em_nav_sample.txt backend/tests/fixtures/em_div_sample.txt
git commit -m "test(em): 冻结天天基金网净分红列表接口实测样本 fixtures

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 2: 解析纯函数 funddm/em/parsers.py

**Files:**
- Create: `backend/funddm/em/__init__.py`
- Create: `backend/funddm/em/parsers.py`
- Test: `backend/tests/test_em_parsers.py`

- [ ] **Step 1: 写失败测试**

创建 `backend/tests/test_em_parsers.py`：

```python
"""天天基金网解析纯函数测试: fixtures 为真站实测冻结样本(2026-12-20), 无网络。"""
import datetime as dt
import pathlib
from decimal import Decimal

import pytest

from funddm.em.parsers import (decode_body, extract_array, map_div_row, map_nav_row,
                               parse_div_body, parse_date, parse_nav_body)

FIX = pathlib.Path(__file__).parent / "fixtures"
NAV_BYTES = (FIX / "em_nav_sample.txt").read_bytes()
DIV_BYTES = (FIX / "em_div_sample.txt").read_bytes()


def test_decode_body_utf8():
    assert "基金" in decode_body(NAV_BYTES)


def test_extract_array_skips_strings_with_brackets():
    text = 'var db={x:"a[b]c",datas:[["1","f[g]"]],record:"1"}'
    assert extract_array(text, "datas") == '[["1","f[g]"]]'


def test_extract_array_missing_anchor_raises():
    with pytest.raises(ValueError):
        extract_array("no anchor here", "datas")


def test_parse_nav_body_envelope():
    out = parse_nav_body(NAV_BYTES)
    assert out["record"] == 26294
    assert out["pages"] == 8765
    assert out["showday"] == ["2026-12-18", "2026-12-17"]
    assert len(out["rows"]) == 3
    assert len(out["rows"][0]) >= 11


def test_parse_nav_body_narrow_row_raises():
    with pytest.raises(ValueError):
        parse_nav_body(b'var db={datas:[["007869","a","b"]],record:"1",pages:"1",'
                       b'showday:["2026-12-18","2026-12-17"]}')


def test_parse_div_body():
    out = parse_div_body(DIV_BYTES)
    assert out["total_pages"] == 67
    assert out["per_page"] == 100
    assert out["cur_page"] == 1
    assert len(out["rows"]) == 100
    assert len(out["rows"][0]) >= 7


def test_parse_div_body_without_jjfh_data_is_zero_rows():
    out = parse_div_body(b"var pageinfo = [5, 100, 3];")
    assert out["rows"] == []
    assert out["total_pages"] == 5 and out["cur_page"] == 3


def test_parse_div_body_invalid_raises():
    # 非法参数实测响应(var r = [];)——参数/改版信号, 不许静默当空
    with pytest.raises(ValueError):
        parse_div_body(b"var r = [];")


def test_parse_div_body_narrow_row_raises():
    with pytest.raises(ValueError):
        parse_div_body(b'var pageinfo = [1, 100, 1]; var jjfh_data=[["159919","n","2026-12-25"]];')


def test_parse_date():
    assert parse_date("2026-12-28") == dt.date(2026, 12, 28)
    assert parse_date("") is None
    assert parse_date(None) is None


def test_map_nav_row():
    row = ["007869", "汇添富汇鑫货币B", "HTFHXHBB", "113.7052", "113.7052", "113.7015",
           "113.7015", "0.0037", "0.00", "暂停申购", "开放赎回", "", "4", "0", "1",
           "", "0", "0.00%", "", "", ""]
    r = map_nav_row(row, ["2026-12-18", "2026-12-17"], dt.date(2026, 12, 20))
    assert r["FUND_CODE"] == "007869"
    assert r["FUND_NAME"] == "汇添富汇鑫货币B"
    assert r["UNIT_NAV"] == Decimal("113.7052")
    assert r["ACC_NAV"] == Decimal("113.7052")
    assert r["PRE_UNIT_NAV"] == Decimal("113.7015")
    assert r["PRE_ACC_NAV"] == Decimal("113.7015")
    assert r["SUBS_STATUS"] == "暂停申购"
    assert r["REDEEM_STATUS"] == "开放赎回"
    assert r["VAL_DATE"] == dt.date(2026, 12, 18)
    assert r["PULL_DATE"] == dt.date(2026, 12, 20)
    # 用户指定: 日增长值/日增长率(data[7]/data[8])不入库
    assert "NAV_CHANGE" not in r and "NAV_CHANGE_PCT" not in r


def test_map_nav_row_blank_to_none():
    row = ["ZZ0001", "", "", "", "", "", "", "", "", "", ""] + [""] * 10
    r = map_nav_row(row, ["2026-12-18", ""], dt.date(2026, 12, 20))
    assert r["FUND_NAME"] is None
    assert r["UNIT_NAV"] is None and r["ACC_NAV"] is None
    assert r["PRE_UNIT_NAV"] is None and r["PRE_ACC_NAV"] is None
    assert r["SUBS_STATUS"] is None and r["REDEEM_STATUS"] is None


def test_map_div_row():
    row = ["159919", "沪深300ETF嘉实", "2026-12-25", "2026-12-28", "0.051", "2026-12-29", ""]
    r = map_div_row(row, 2026)
    assert r["FUND_CODE"] == "159919"
    assert r["RECORD_DATE"] == dt.date(2026, 12, 25)
    assert r["EX_DATE"] == dt.date(2026, 12, 28)
    assert r["PER_UNIT_DIV"] == Decimal("0.051")
    assert r["PAY_DATE"] == dt.date(2026, 12, 29)
    assert r["SOURCE_YEAR"] == 2026


def test_map_div_row_blank_dates_and_amount():
    row = ["ZZ0001", "", "", "2026-12-28", "", "", ""]
    r = map_div_row(row, None)
    assert r["RECORD_DATE"] is None and r["PAY_DATE"] is None
    assert r["PER_UNIT_DIV"] is None and r["SOURCE_YEAR"] is None


def test_map_div_row_blank_ex_date_raises():
    # EX_DATE 是 UK 支柱, 源恒有值; 空值必须炸页不静默
    with pytest.raises(ValueError):
        map_div_row(["ZZ0001", "n", "2026-12-25", "", "0.051", "", ""], 2026)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest tests/test_em_parsers.py -v`
Expected: FAIL（`ModuleNotFoundError: No module named 'funddm.em'`）

- [ ] **Step 3: 最小实现**

创建 `backend/funddm/em/__init__.py`：

```python
"""天天基金网(fund.eastmoney.com)数据源包: em_fund_nav / em_fund_div 双 pipeline。

限流为项目规则: 所有 HTML 爬虫请求必须过 LocalRateLimiter(EmClient 统一执行)。
"""
```

创建 `backend/funddm/em/parsers.py`：

```python
"""天天基金网响应解析纯函数(无网络, 单测主对象)。

响应为 JS 变量体而非 JSON:
- 净值: var db={chars:[...],datas:[...],count:[...],record:"26294",pages:"53",
  curpage:"1",indexsy:[0.10,-0.05,-0.84,],showday:["2026-12-18","2026-12-17"]}
  —— indexsy 带尾逗号, 整体 json.loads 必败; 按字段分段提取(括号平衡)后各自解析。
- 分红: var pageinfo = [589, 100, 1]; var jjfh_data=[[...],...]; (体干净)

字段布局实证(设计文档 §2): 净值行 data[0..10]=代码/简称/拼音/单位净值/累计净值/
前日单位/前日累计/日增长值/日增长率/申购状态/赎回状态(7/8 用户指定不入库);
分红行 [0..5]=代码/简称/权益登记日/除息日/每份分红(元/份)/发放日。
"""
from __future__ import annotations

import datetime as dt
import json
import re
from decimal import Decimal, InvalidOperation


def decode_body(content: bytes) -> str:
    """utf-8 优先; 出现替换符回退 gbk(防源站换编码静默污染)。"""
    text = content.decode("utf-8", errors="replace")
    if "\ufffd" in text:
        try:
            return content.decode("gbk")
        except UnicodeDecodeError:
            pass
    return text


def _scan_balanced(text: str, open_idx: int) -> int:
    """从 open_idx 的 '[' 起括号平衡扫描, 跳过引号字符串(含 \\" 转义), 返回闭合']'下标。"""
    depth = 0
    in_str = False
    quote = ""
    i = open_idx
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                in_str = False
        else:
            if ch in "\"'":
                in_str, quote = True, ch
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    return i
        i += 1
    raise ValueError("unbalanced brackets in response body")


def extract_array(text: str, anchor: str) -> str:
    """提取 anchor 之后第一个 '[' 起的括号平衡数组文本, 如 'datas'→'[[...],[...]]'。"""
    i = text.find(anchor)
    if i < 0:
        raise ValueError(f"anchor not found: {anchor}")
    j = text.find("[", i)
    if j < 0:
        raise ValueError(f"no array after anchor: {anchor}")
    return text[j:_scan_balanced(text, j) + 1]


def parse_date(s: str | None) -> dt.date | None:
    """'YYYY-MM-DD'→date; 空串/None→None。异常向上抛(坏日期炸页不静默)。"""
    s = (s or "").strip()
    return dt.date.fromisoformat(s) if s else None


def _num(s):
    """数值串→Decimal; ''/'-'→None; 非法数值→None(源偶发空串)。"""
    if s is None:
        return None
    s = s.strip()
    if not s or s == "-":
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def parse_nav_body(content: bytes) -> dict:
    """净值列表响应 → {rows, record, pages, showday}。rows=原始行 list[list[str]]。

    结构校验(防源改版静默污染): 'var db=' 信封、showday、行宽≥11 缺一即 ValueError。"""
    text = decode_body(content)
    if "var db=" not in text:
        raise ValueError("nav body missing 'var db=' envelope")
    rows = json.loads(extract_array(text, "datas"))
    bad = [i for i, r in enumerate(rows) if len(r) < 11]
    if bad:
        raise ValueError(f"nav rows too narrow (<11 cols): first at {bad[:5]} of {len(rows)}")
    record = re.search(r'record:"(\d+)"', text)
    pages = re.search(r'pages:"(\d+)"', text)
    showday = re.search(r'showday:\["([^"]*)","([^"]*)"\]', text)
    if not (record and pages and showday):
        raise ValueError("nav body missing record/pages/showday scalars")
    return {"rows": rows, "record": int(record.group(1)), "pages": int(pages.group(1)),
            "showday": [showday.group(1), showday.group(2)]}


def parse_div_body(content: bytes) -> dict:
    """分红列表响应 → {rows, total_pages, per_page, cur_page}。

    无 jjfh_data(如该年无数据)→rows=[]; 连 pageinfo 都没有(非法参数实测响应
    'var r = [];')→ValueError(参数/改版信号, 不静默当空)。行宽≥7 校验同上。"""
    text = decode_body(content)
    m = re.search(r"pageinfo\s*=\s*\[(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\]", text)
    if not m:
        raise ValueError("div body missing pageinfo (invalid params or layout change)")
    info = {"total_pages": int(m.group(1)), "per_page": int(m.group(2)),
            "cur_page": int(m.group(3))}
    if "jjfh_data" not in text:
        return {"rows": [], **info}
    rows = json.loads(extract_array(text, "jjfh_data"))
    bad = [i for i, r in enumerate(rows) if len(r) < 7]
    if bad:
        raise ValueError(f"div rows too narrow (<7 cols): first at {bad[:5]} of {len(rows)}")
    return {"rows": rows, **info}


def map_nav_row(row: list, showday: list, pull_date: dt.date) -> dict:
    """data 行 → em_fund_nav 行 dict。日增长值/日增长率(data[7]/[8])用户指定不入库。"""
    return {
        "FUND_CODE": row[0],
        "FUND_NAME": row[1] or None,
        "UNIT_NAV": _num(row[3]),
        "ACC_NAV": _num(row[4]),
        "PRE_UNIT_NAV": _num(row[5]),
        "PRE_ACC_NAV": _num(row[6]),
        "SUBS_STATUS": row[9] or None,
        "REDEEM_STATUS": row[10] or None,
        "VAL_DATE": parse_date(showday[0]),   # 批次级净值日期(QDII 滞后见设计文档 §2.1)
        "PULL_DATE": pull_date,
    }


def map_div_row(row: list, year: int | None) -> dict:
    """jjfh_data 行 → em_fund_div 行 dict(元/份口径)。EX_DATE 是 UK 支柱, 空值抛错炸页。"""
    ex = parse_date(row[3])
    if ex is None:
        raise ValueError(f"blank EX_DATE (UK pillar): code={row[0]!r}")
    return {
        "FUND_CODE": row[0],
        "FUND_NAME": row[1] or None,
        "RECORD_DATE": parse_date(row[2]),
        "EX_DATE": ex,
        "PER_UNIT_DIV": _num(row[4]),
        "PAY_DATE": parse_date(row[5]),
        "SOURCE_YEAR": year,
    }
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest tests/test_em_parsers.py -v`
Expected: 15 passed

- [ ] **Step 5: Commit**

```bash
cd d:/git/fund-data-manager && git add backend/funddm/em/__init__.py backend/funddm/em/parsers.py backend/tests/test_em_parsers.py
git commit -m "feat(em): 天天基金响应解析纯函数(括号平衡提取+行映射)

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 3: HTTP 客户端 funddm/em/client.py

**Files:**
- Create: `backend/funddm/em/client.py`
- Test: `backend/tests/test_em_client.py`

- [ ] **Step 1: 写失败测试**

创建 `backend/tests/test_em_client.py`：

```python
"""EmClient 测试: fake session + fake limiter, 无网络无限流等待。"""
import pytest
import requests

from funddm.em.client import EmClient, EmFetchError, build_div_params, build_nav_params


class FakeResp:
    def __init__(self, status=200, content=b"ok", ctype="text/javascript"):
        self.status_code, self.content = status, content
        self.headers = {"Content-Type": ctype}


class FakeSession:
    """按脚本逐次返回 FakeResp 或抛 requests 异常; 记录调用。"""
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers})
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeLimiter:
    def __init__(self):
        self.n = 0

    def acquire(self):
        self.n += 1
        return 0.0


class S:
    request_timeout = 30
    backoff_base = 0.0


def test_build_nav_params_stable_dt():
    p = build_nav_params(2, 500)
    assert p["page"] == "2,500"
    assert p["t"] == "1" and p["lx"] == "0"
    assert p["dt"] == "0"  # 固定值(实证服务端忽略): PARAM_SHA256 幂等稳定
    assert build_nav_params(2, 500) == p


def test_build_div_params():
    p = build_div_params(3, 2026)
    assert p == {"dt": "8", "page": "3", "rank": "FSRQ", "sort": "desc",
                 "gs": "", "ftype": "", "year": "2026"}
    assert build_div_params(1, None)["year"] == ""


def test_get_success_acquires_limiter_once():
    lim, sess = FakeLimiter(), FakeSession([FakeResp(content=b"var db={}")])
    c = EmClient(S, lim, session=sess, retry_sleep=lambda s: None)
    res = c.get("/Data/Fund_JJJZ_Data.aspx", {"page": "1,500"})
    assert res.content == b"var db={}"
    assert res.status_code == 200 and res.content_type == "text/javascript"
    assert lim.n == 1  # 限流项目规则: 每请求必过 limiter
    assert sess.calls[0]["headers"]["Referer"].startswith("https://fund.eastmoney.com")
    assert sess.calls[0]["url"].endswith("/Data/Fund_JJJZ_Data.aspx")


def test_get_retries_on_503_then_success():
    sess = FakeSession([FakeResp(status=503), FakeResp(status=200, content=b"x")])
    c = EmClient(S, FakeLimiter(), session=sess, retry_sleep=lambda s: None)
    assert c.get("/Data/Fund_JJJZ_Data.aspx", {}).content == b"x"
    assert len(sess.calls) == 2


def test_get_exhausts_retries_raises():
    sess = FakeSession([FakeResp(status=502)] * 3)
    c = EmClient(S, FakeLimiter(), session=sess, retry_sleep=lambda s: None)
    with pytest.raises(EmFetchError):
        c.get("/Data/x.aspx", {})
    assert len(sess.calls) == 3


def test_get_network_error_retries_then_raises():
    sess = FakeSession([requests.ConnectionError("boom")] * 3)
    c = EmClient(S, FakeLimiter(), session=sess, retry_sleep=lambda s: None)
    with pytest.raises(EmFetchError):
        c.get("/Data/x.aspx", {})
    assert len(sess.calls) == 3


def test_health_reported_on_final_failure():
    events = []
    sess = FakeSession([FakeResp(status=500)] * 3)
    c = EmClient(S, FakeLimiter(), session=sess, retry_sleep=lambda s: None,
                 on_health=lambda d, e, ok, note: events.append((d, e, ok)))
    with pytest.raises(EmFetchError):
        c.get("/Data/x.aspx", {})
    assert events[-1] == ("eastmoney", "/Data/x.aspx", False)


def test_health_reported_on_success():
    events = []
    sess = FakeSession([FakeResp(status=200)])
    c = EmClient(S, FakeLimiter(), session=sess, retry_sleep=lambda s: None,
                 on_health=lambda d, e, ok, note: events.append((d, e, ok)))
    c.get("/Data/Fund_JJJZ_Data.aspx", {})
    assert events == [("eastmoney", "/Data/Fund_JJJZ_Data.aspx", True)]
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest tests/test_em_client.py -v`
Expected: FAIL（`ModuleNotFoundError: No module named 'funddm.em.client'`）

- [ ] **Step 3: 最小实现**

创建 `backend/funddm/em/client.py`：

```python
"""天天基金网 HTTP 客户端(该源全站唯一出口)。

项目规则(2026-12-20): HTML 爬虫必须限流——每次请求前 limiter.acquire()
(生产注入 LocalRateLimiter(s.min_interval, s.max_interval)=4.5~7.5s 抖动)。
重试/退避/健康簿记契约与 EidClient 同构: 3 次尝试, 429/5xx 与网络错退避重试,
健康回调落 eid_endpoint_health(DOMAIN='eastmoney')。
"""
from __future__ import annotations

import logging
import time

import requests

BASE_URL = "https://fund.eastmoney.com"
NAV_PATH = "/Data/Fund_JJJZ_Data.aspx"
DIV_PATH = "/Data/funddataIndex_Interface.aspx"

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "text/javascript, */*; q=0.01",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://fund.eastmoney.com/fund.html",
}
RETRYABLE = {429, 500, 502, 503, 504}


class EmFetchError(RuntimeError):
    pass


class EmFetchResult:
    def __init__(self, content: bytes, status_code: int, content_type: str, url: str):
        self.content, self.status_code = content, status_code
        self.content_type, self.url = content_type, url


def build_nav_params(page_no: int, width: int) -> dict:
    """净值列表参数。dt=固定值"0"(2026-12-20 实证服务端忽略, 仅浏览器缓存击穿用)
    → 同页参数跨次运行稳定, eid_raw_fetch_catalog 的 PARAM_SHA256 幂等不增殖。"""
    return {"t": "1", "lx": "0", "dt": "0", "atfc": "",
            "page": f"{page_no},{width}", "onlySale": "0", "isLatest": "false"}


def build_div_params(page_no: int, year: int | None = None) -> dict:
    """分红列表参数(dt=8 基金分红; rank=FSRQ 除息日降序=增量水位线扫描序)。"""
    return {"dt": "8", "page": str(page_no), "rank": "FSRQ", "sort": "desc",
            "gs": "", "ftype": "", "year": str(year) if year else ""}


class EmClient:
    def __init__(self, settings, limiter, session=None, retry_sleep=time.sleep,
                 on_health=None, base_url: str = BASE_URL):
        self.settings = settings
        self.base_url = base_url
        self.limiter = limiter
        self.session = session or requests.Session()
        self.retry_sleep = retry_sleep
        self.on_health = on_health
        self.log = logging.getLogger("funddm.em.client")

    def get(self, path: str, params: dict | None = None) -> EmFetchResult:
        """GET 原始响应(任意状态码); 调用方负责结构校验。3 次尝试后 EmFetchError。"""
        url = self.base_url + path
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
                    self._health(path, resp.status_code < 400, f"HTTP {resp.status_code}")
                    return EmFetchResult(resp.content, resp.status_code,
                                         resp.headers.get("Content-Type", ""), resp.url)
                last_err = f"HTTP {resp.status_code}"
                self.log.warning("attempt %d %s %s", attempt + 1, path, last_err)
            if attempt < 2:
                self.retry_sleep(self.settings.backoff_base * (2 ** attempt))
        self._health(path, False, last_err or "unknown")
        raise EmFetchError(f"{path} failed after 3 attempts: {last_err}")

    def _health(self, endpoint: str, ok: bool, note: str):
        if self.on_health:
            self.on_health("eastmoney", endpoint, ok, note)
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest tests/test_em_client.py -v`
Expected: 8 passed

- [ ] **Step 5: Commit**

```bash
cd d:/git/fund-data-manager && git add backend/funddm/em/client.py backend/tests/test_em_client.py
git commit -m "feat(em): 天天基金 HTTP 客户端(限流+重试+健康簿记)

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 4: 表落地——alembic 0013 + models.py 镜像

**Files:**
- Create: `backend/alembic/versions/0013_em_fund_tables.py`
- Modify: `backend/funddm/db/models.py`（文件末尾追加）
- Modify: `backend/tests/test_models_mirror.py:13`（EXPECTED_TABLES）
- Test: `backend/tests/test_models_mirror.py`（既有镜像锁测试）

- [ ] **Step 1: 先改镜像锁测试（红）**

`backend/tests/test_models_mirror.py` 第 13 行改为：

```python
EXPECTED_TABLES = 11 + 6 + 2  # 0001 的 11 张 eid_* 表 + 0002 份额主档(0003 更名)/0004 经理人员/0005 管理公司/0008 处理台账/0009 经理变更/0010 申赎共 6 张 + 0013 em_fund_nav/em_fund_div 2 张
```

- [ ] **Step 2: 跑镜像测试确认失败**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest tests/test_models_mirror.py -v`
Expected: FAIL（迁移 DDL 17 张表 ≠ 期望 19）

- [ ] **Step 3: 写迁移 0013**

创建 `backend/alembic/versions/0013_em_fund_tables.py`：

```python
"""天天基金网数据源落地表 em_fund_nav / em_fund_div

EmNavPipeline(全市场净值快照, UK FUND_CODE+VAL_DATE; VAL_DATE=源批次级
showday, QDII 类迟披露基金实际估值日可能滞后 1-2 天, 用户确认接受批次日归属)
与 EmDivPipeline(dt=8 基金分红事件, UK FUND_CODE+EX_DATE, 元/份口径)的落地表。
列按天天基金网源结构定义, 设计文档 docs/superpowers/specs/
2026-12-20-em-fund-source-design.md §2(实证)/§3(DDL)。

恢复注记: 行内容可由 raw 归档(eastmoney/)重跑 pipeline 全量重建(ODKU 幂等),
DROP 不损失原始数据; 建表非破坏性(不触碰既有表)。
"""
from alembic import op

revision = "0013"
down_revision = "0012"

DDL = [
    """CREATE TABLE `em_fund_nav` (
  `ID`             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `FUND_CODE`      VARCHAR(16)  NOT NULL COMMENT '基金代码(天天基金6位码)',
  `VAL_DATE`       DATE         NOT NULL COMMENT '净值日期(源批次级showday[0];QDII等迟披露基金实际估值日可能滞后1-2天,行值为其最新已披露值)',
  `FUND_NAME`      VARCHAR(256) NULL COMMENT '基金简称',
  `UNIT_NAV`       DECIMAL(20,8) NULL COMMENT '单位净值(源data[3];货币基金等特殊口径原样入库)',
  `ACC_NAV`        DECIMAL(20,8) NULL COMMENT '累计净值(源data[4])',
  `PRE_UNIT_NAV`   DECIMAL(20,8) NULL COMMENT '前一交易日单位净值(源data[5])',
  `PRE_ACC_NAV`    DECIMAL(20,8) NULL COMMENT '前一交易日累计净值(源data[6])',
  `SUBS_STATUS`    VARCHAR(20)  NULL COMMENT '申购状态,净值日当日状态(与净值同批返回,源data[9]:开放申购/暂停申购/限制大额申购等)',
  `REDEEM_STATUS`  VARCHAR(20)  NULL COMMENT '赎回状态,净值日当日状态(与净值同批返回,源data[10]:开放赎回/暂停赎回等)',
  `PULL_DATE`      DATE         NOT NULL COMMENT '采集批次日(本次快照拉取日期,与VAL_DATE区分;同日多拉互为镜像)',
  `TIME_ADD`       TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`    TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_FUND_DATE` (`FUND_CODE`, `VAL_DATE`),
  KEY `IDX_VAL_DATE` (`VAL_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='天天基金网场外基金净值日表(全市场快照镜像,UK基金+批次净值日)'""",
    """CREATE TABLE `em_fund_div` (
  `ID`             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '自增主键',
  `FUND_CODE`      VARCHAR(16)  NOT NULL COMMENT '基金代码(天天基金6位码)',
  `EX_DATE`        DATE         NOT NULL COMMENT '除息日(源data[3];同基金同除息日罕见多事件以最新拉取覆盖)',
  `FUND_NAME`      VARCHAR(256) NULL COMMENT '基金简称',
  `RECORD_DATE`    DATE         NULL COMMENT '权益登记日(源data[2])',
  `PAY_DATE`       DATE         NULL COMMENT '分红发放日(源data[5])',
  `PER_UNIT_DIV`   DECIMAL(20,8) NULL COMMENT '每份分红金额(元/份,源data[4])',
  `SOURCE_YEAR`    SMALLINT     NULL COMMENT '源年份过滤标签(拉取时year参数值;全量拉取为NULL)',
  `TIME_ADD`       TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '行创建时间',
  `TIME_UPDATE`    TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '行更新时间',
  PRIMARY KEY (`ID`),
  UNIQUE KEY `UK_FUND_EXDATE` (`FUND_CODE`, `EX_DATE`),
  KEY `IDX_EX_DATE` (`EX_DATE`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci COMMENT='天天基金网基金分红事件表(dt=8基金分红,每份分红口径,UK基金+除息日)'""",
]


def upgrade() -> None:
    for sql in DDL:
        op.execute(sql)


def downgrade() -> None:
    op.execute("DROP TABLE `em_fund_div`")
    op.execute("DROP TABLE `em_fund_nav`")
```

- [ ] **Step 4: models.py 追加镜像**

在 `backend/funddm/db/models.py` 末尾（t_process_log 定义之后）追加：

```python

# ---------- 天天基金网源镜像表(em_ 前缀, 与 eid_* 平级; 0013 DDL 一一对应,
# 列按天天基金网源结构定义, 设计文档 docs/superpowers/specs/2026-12-20-em-fund-source-design.md) ----------

t_em_fund_nav = Table("em_fund_nav", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("FUND_CODE", String(16), nullable=False),
    Column("VAL_DATE", Date, nullable=False),
    Column("FUND_NAME", String(256)),
    Column("UNIT_NAV", Numeric(20, 8)),
    Column("ACC_NAV", Numeric(20, 8)),
    Column("PRE_UNIT_NAV", Numeric(20, 8)),
    Column("PRE_ACC_NAV", Numeric(20, 8)),
    Column("SUBS_STATUS", String(20)),
    Column("REDEEM_STATUS", String(20)),
    Column("PULL_DATE", Date, nullable=False),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)

t_em_fund_div = Table("em_fund_div", metadata,
    Column("ID", BIGINT, primary_key=True),
    Column("FUND_CODE", String(16), nullable=False),
    Column("EX_DATE", Date, nullable=False),
    Column("FUND_NAME", String(256)),
    Column("RECORD_DATE", Date),
    Column("PAY_DATE", Date),
    Column("PER_UNIT_DIV", Numeric(20, 8)),
    Column("SOURCE_YEAR", SmallInteger),
    Column("TIME_ADD", TIMESTAMP), Column("TIME_UPDATE", TIMESTAMP),
)
```

（imports 已齐全：BIGINT/Date/Numeric/SmallInteger/String/TIMESTAMP 均在既有 import 行。）

- [ ] **Step 5: 跑镜像测试确认通过**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest tests/test_models_mirror.py -v`
Expected: 1 passed

- [ ] **Step 6: 应用迁移到 dev 库（建表，非破坏性）**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m alembic upgrade head`
Expected: 输出 0013 迁移执行日志无异常。

- [ ] **Step 7: 验证表存在**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -c "from funddm.db.engine import get_engine; import sqlalchemy as sa; e=get_engine(); print([r[0] for r in e.connect().execute(sa.text(\"SHOW TABLES LIKE 'em_%'\"))])"`
Expected: `['em_fund_div', 'em_fund_nav']`

- [ ] **Step 8: Commit**

```bash
cd d:/git/fund-data-manager && git add backend/alembic/versions/0013_em_fund_tables.py backend/funddm/db/models.py backend/tests/test_models_mirror.py
git commit -m "feat(em): em_fund_nav/em_fund_div 落地表(alembic 0013+models 镜像)

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 5: 净值 pipeline funddm/em/nav.py + CLI em-nav-daily

**Files:**
- Create: `backend/funddm/em/rawreg.py`
- Create: `backend/funddm/em/nav.py`
- Modify: `backend/funddm/cli.py`（健康回调抽取 + 子命令 + 分发）
- Test: `backend/tests/test_em_nav.py`

- [ ] **Step 1: 写失败测试**

创建 `backend/tests/test_em_nav.py`：

```python
"""EmNavPipeline 测试: fake client + fixture 哨兵化, dev 库隔离无真站。

哨兵纪律(test_test_hygiene / dev-db-test-isolation): fixture 真实 6 位基金码
按首见序映射 ZZ0001.. 段后重建响应体; nav 批次日哨兵 2099-01-01 使 scope/
raw 路径/行清理都与真实运行(真实日期)无交集, 清理无 TIME_ADD 依赖也安全。
"""
import json
import pathlib
from datetime import datetime, timedelta

import sqlalchemy as sa

from funddm.db.engine import get_engine
from funddm.db.models import t_crawl_batch, t_raw_fetch
from funddm.em.client import EmFetchResult
from funddm.em.nav import EmNavPipeline
from funddm.em.parsers import parse_nav_body
from funddm.raw_store import RawStore

BASE = "https://fund.eastmoney.com"
FIXTURE_BYTES = pathlib.Path(__file__).parent.joinpath(
    "fixtures/em_nav_sample.txt").read_bytes()
PULL_DATE = "2099-01-01"  # 哨兵批次日
_T0 = datetime.now().replace(microsecond=0) - timedelta(seconds=1)

# fixture 哨兵化: 真实基金码 → ZZ0001.. 段; pages 钳 2(fake client 两页翻完)
_parsed = parse_nav_body(FIXTURE_BYTES)
_seen: dict[str, str] = {}
for _r in _parsed["rows"]:
    if _r[0] not in _seen:
        _seen[_r[0]] = f"ZZ{len(_seen) + 1:04d}"
    _r[0] = _seen[_r[0]]
SENTINEL_CODES = sorted(_seen.values())
SHOWDAY = _parsed["showday"]  # ["2026-12-18","2026-12-17"]


def _body(rows, pages=2):
    return ('var db={datas:' + json.dumps(rows, ensure_ascii=False)
            + ',record:"' + str(len(rows)) + '",pages:"' + str(pages)
            + '",curpage:"1",showday:["' + SHOWDAY[0] + '","' + SHOWDAY[1] + '"]}'
            ).encode("utf-8")


PAGE1 = _body(_parsed["rows"], pages=2)
PAGE_EMPTY = _body([], pages=2)


class FakeNavClient:
    """按页号返回预制体; fail_pages 里的页号抛 RuntimeError(模拟网络失败)。"""
    def __init__(self, bodies, fail_pages=()):
        self.bodies = bodies
        self.fail_pages = set(fail_pages)
        self.calls = []

    def get(self, path, params=None):
        page_no = int(params["page"].split(",")[0])
        self.calls.append((path, dict(params)))
        if page_no in self.fail_pages:
            raise RuntimeError("fake network failure")
        return EmFetchResult(self.bodies.get(page_no, PAGE_EMPTY), 200,
                             "text/javascript", BASE + path)


class S:
    request_timeout = 30
    backoff_base = 0.0


def _clean(engine):
    with engine.begin() as c:
        c.execute(sa.text("DELETE FROM em_fund_nav WHERE FUND_CODE LIKE 'ZZ%' "
                          "AND PULL_DATE='2099-01-01'"))
        c.execute(t_crawl_batch.delete().where(
            t_crawl_batch.c.DOMAIN == "em_nav_pipeline",
            t_crawl_batch.c.SCOPE_JSON.like("%2099-01-01%")))
        c.execute(t_raw_fetch.delete().where(
            t_raw_fetch.c.DOMAIN == "eastmoney",
            t_raw_fetch.c.RAW_PATH.like("%/nav/2099-01-01/%")))


def _mk(tmp_path, engine, bodies, fail_pages=()):
    return EmNavPipeline(engine, FakeNavClient(bodies, fail_pages),
                         RawStore(str(tmp_path)), S)


def test_nav_run_upserts(tmp_path):
    engine = get_engine()
    _clean(engine)
    stats = _mk(tmp_path, engine, {1: PAGE1, 2: PAGE_EMPTY}).run(pull_date=PULL_DATE)
    assert stats["status"] == "DONE", stats
    assert stats["requests"] == 2
    assert stats["rows"] == 3
    with engine.connect() as c:
        rows = c.execute(sa.text(
            "SELECT FUND_CODE, VAL_DATE, PULL_DATE, UNIT_NAV, SUBS_STATUS "
            "FROM em_fund_nav WHERE PULL_DATE='2099-01-01'")).all()
    assert {r[0] for r in rows} == set(SENTINEL_CODES)
    by_code = {r[0]: r for r in rows}
    assert str(by_code["ZZ0001"][1]) == SHOWDAY[0]       # VAL_DATE=批次 showday
    assert str(by_code["ZZ0001"][2]) == PULL_DATE
    assert all(r[3] is not None for r in rows)           # UNIT_NAV 全有值


def test_nav_run_odku_idempotent(tmp_path):
    engine = get_engine()
    _clean(engine)
    pipe = _mk(tmp_path, engine, {1: PAGE1, 2: PAGE_EMPTY})
    pipe.run(pull_date=PULL_DATE)
    stats2 = pipe.run(pull_date=PULL_DATE)  # 同 scope 批次复用, 行/目录 ODKU 不增殖
    assert stats2["status"] == "DONE"
    with engine.connect() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM em_fund_nav "
                              "WHERE PULL_DATE='2099-01-01'")).scalar()
        ncat = c.execute(sa.text("SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                                 "WHERE RAW_PATH LIKE '%/nav/2099-01-01/%'")).scalar()
    assert n == 3
    assert ncat == 2  # 两页各一行


def test_nav_page2_fail_isolated(tmp_path):
    engine = get_engine()
    _clean(engine)
    stats = _mk(tmp_path, engine, {1: PAGE1}, fail_pages=(2,)).run(pull_date=PULL_DATE)
    assert stats["status"] == "FAILED"
    assert stats["pages_failed"] == [2]
    with engine.connect() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM em_fund_nav "
                              "WHERE PULL_DATE='2099-01-01'")).scalar()
        err = c.execute(sa.text("SELECT ERROR_MSG FROM eid_crawl_batch "
                                "WHERE DOMAIN='em_nav_pipeline' "
                                "AND SCOPE_JSON LIKE '%2099-01-01%'")).scalar()
    assert n == 3            # 页1已入库不回滚
    assert err and "pages failed" in err


def test_nav_page1_bad_body_aborts(tmp_path):
    engine = get_engine()
    _clean(engine)
    stats = _mk(tmp_path, engine, {1: b"var r = [];"}).run(pull_date=PULL_DATE)
    assert stats["status"] == "FAILED"
    assert stats["rows"] == 0
    with engine.connect() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM em_fund_nav "
                              "WHERE PULL_DATE='2099-01-01'")).scalar()
    assert n == 0
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest tests/test_em_nav.py -v`
Expected: FAIL（`No module named 'funddm.em.nav'`）

- [ ] **Step 3: 实现 rawreg + nav**

创建 `backend/funddm/em/rawreg.py`：

```python
"""天天基金 pipeline 共用: raw 落盘 + eid_raw_fetch_catalog 登记(页事务内调用)。

幂等键 (DOMAIN, BATCH_ID, PARAM_SHA256): 参数含固定 dt=0(dt=1 实证 2026-12-20,
服务端忽略该缓存击穿参数), 同页跨次运行 PARAM_SHA256 稳定 → 目录 ODKU 不增殖。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json

from sqlalchemy.dialects.mysql import insert

from funddm.db.models import t_raw_fetch


def register_page(conn, store, batch_id: str, domain: str, endpoint: str,
                  params: dict, res, data_date, relkey: str) -> str:
    """res: EmFetchResult(content/status_code/content_type/url)。返回 RAW_PATH。"""
    stored = store.save(domain, relkey, res.content, meta={
        "url": res.url, "params": params, "batch_id": batch_id,
        "http_status": res.status_code, "content_type": res.content_type})
    param_json = json.dumps(params, ensure_ascii=False, sort_keys=True)
    param_sha = hashlib.sha256(param_json.encode("utf-8")).hexdigest()
    stmt = insert(t_raw_fetch).values(
        BATCH_ID=batch_id, DOMAIN=domain, ENDPOINT=endpoint,
        PARAM_JSON=param_json, PARAM_SHA256=param_sha, URL=res.url,
        HTTP_STATUS=res.status_code, CONTENT_TYPE=res.content_type,
        CONTENT_BYTES=len(res.content), CONTENT_SHA256=stored.sha256,
        RAW_PATH=stored.rel_path, META_PATH=stored.meta_path,
        DATA_DATE=data_date, FETCHED_AT=dt.datetime.now())
    conn.execute(stmt.on_duplicate_key_update(
        HTTP_STATUS=res.status_code, CONTENT_BYTES=len(res.content),
        CONTENT_SHA256=stored.sha256, RAW_PATH=stored.rel_path,
        META_PATH=stored.meta_path, ERROR_MSG=None))
    return stored.rel_path
```

创建 `backend/funddm/em/nav.py`：

```python
"""天天基金网全市场净值快照 pipeline(EmNavPipeline) → em_fund_nav。

列表接口 Fund_JJJZ_Data.aspx?t=1&lx=0 只给"当前快照"(全市场 ~2.6 万行,
页宽 500 实证可用 = 53 页), 历史靠每日跑自然累积(惯例 T+1 晚间跑)。
净值日期为批次级 showday(QDII 类迟披露基金实际估值日滞后 1-2 天, 用户确认
接受批次日归属, 表注释已注明)。页级独立事务(raw 登记+行 ODKU), 页1 失败
整批中止(showday 未知无法继续), 页2+ 失败隔离继续; 批次终态 FAILED 时
ERROR_MSG 记毒页清单。重跑全量重拉(不做断点续采, ODKU 幂等, 53 页成本可忽略)。
限流由 EmClient 统一执行(项目规则)。
"""
from __future__ import annotations

import datetime as dt
import logging

from funddm.db.dao import (finish_batch, get_or_create_batch, insert_rows,
                           is_backed_off, update_batch_cursor)
from funddm.db.models import t_em_fund_nav
from funddm.em.client import NAV_PATH, build_nav_params
from funddm.em.parsers import map_nav_row, parse_date, parse_nav_body
from funddm.em.rawreg import register_page

log = logging.getLogger("funddm.em.nav")

DOMAIN = "eastmoney"            # RAW 归档域 + 目录 DOMAIN
BATCH_DOMAIN = "em_nav_pipeline"
PAGE_WIDTH = 500                # 实证可用(500→53页); 更大页宽未验证
NAV_UPDATES = ["FUND_NAME", "UNIT_NAV", "ACC_NAV", "PRE_UNIT_NAV", "PRE_ACC_NAV",
               "SUBS_STATUS", "REDEEM_STATUS", "PULL_DATE"]


class EmNavPipeline:
    def __init__(self, engine, client, store, settings):
        self.engine, self.client, self.store, self.settings = engine, client, store, settings
        self.batch_id: str | None = None

    def run(self, pull_date: str | None = None) -> dict:
        pull = dt.date.fromisoformat(pull_date) if pull_date else dt.date.today()
        stats = {"requests": 0, "rows": 0, "pages_failed": [], "status": "DONE",
                 "error": None}
        batch = None
        try:
            if is_backed_off(self.engine, DOMAIN, NAV_PATH):
                log.warning("eastmoney nav endpoint in backoff window, skip")
                stats["status"] = "SKIPPED_BACKOFF"
                return stats
            with self.engine.begin() as conn:
                batch = get_or_create_batch(conn, BATCH_DOMAIN,
                                            {"pull_date": pull.isoformat()})
                self.batch_id = batch["BATCH_ID"]
            # 页1 严格模式: showday/pages 未知无法继续 → 失败整批中止
            params = build_nav_params(1, PAGE_WIDTH)
            res = self.client.get(NAV_PATH, params)
            parsed = parse_nav_body(res.content)
            showday = parsed["showday"]
            val_date = parse_date(showday[0])
            if val_date is None:
                raise ValueError("nav page1 missing showday[0]")
            total_pages = parsed["pages"]
            self._commit_page(1, params, res, parsed["rows"], showday, pull, val_date,
                              stats)
            for page_no in range(2, total_pages + 1):
                try:
                    params = build_nav_params(page_no, PAGE_WIDTH)
                    res = self.client.get(NAV_PATH, params)
                    parsed = parse_nav_body(res.content)
                    self._commit_page(page_no, params, res, parsed["rows"], showday,
                                      pull, val_date, stats)
                except Exception:  # noqa: BLE001 — 页级隔离, 毒页记账后继续
                    stats["pages_failed"].append(page_no)
                    log.exception("nav page %d failed", page_no)
        except Exception as e:  # noqa: BLE001 — 整批收口(页1 失败/簿记失败)
            stats["status"] = "FAILED"
            stats["error"] = str(e)[:1000]
            log.exception("em nav batch failed")
        if batch is not None:
            if stats["pages_failed"]:
                stats["status"] = "FAILED"
                stats["error"] = stats["error"] or f"pages failed: {stats['pages_failed']}"
            try:
                with self.engine.begin() as conn:
                    finish_batch(conn, batch["BATCH_ID"], stats["status"], stats["error"])
            except Exception:  # noqa: BLE001 — 终态写失败不掩盖原错误
                log.exception("finish failed for batch %s", batch["BATCH_ID"])
                stats["status"] = "FAILED"
                stats["error"] = stats["error"] or f"finish failed: {batch['BATCH_ID']}"
        return stats

    def _commit_page(self, page_no, params, res, src_rows, showday, pull, val_date,
                     stats) -> None:
        """单页事务: raw 归档+目录登记 + 行 ODKU + 游标簿记(原子)。"""
        rows = [map_nav_row(r, showday, pull) for r in src_rows]
        with self.engine.begin() as conn:
            register_page(conn, self.store, self.batch_id, DOMAIN, NAV_PATH, params,
                          res, data_date=val_date,
                          relkey=f"nav/{pull.isoformat()}/p{page_no:03d}.txt")
            insert_rows(conn, t_em_fund_nav, rows, NAV_UPDATES)
            update_batch_cursor(conn, self.batch_id, {"page": page_no},
                                stats["rows"] + len(rows), stats["requests"] + 1)
        stats["rows"] += len(rows)
        stats["requests"] += 1
        log.info("nav page %d rows=%d (val_date=%s)", page_no, len(rows), val_date)


def em_nav_daily(engine, client, store, settings, pull_date: str | None = None) -> dict:
    """CLI 薄封装: 全市场净值快照(pull_date 缺省今日; 惯例 T+1 晚间跑)。"""
    return EmNavPipeline(engine, client, store, settings).run(pull_date=pull_date)
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest tests/test_em_nav.py -v`
Expected: 4 passed

- [ ] **Step 5: CLI 接线**

`backend/funddm/cli.py` 三处修改：

(a) `make_runtime` 的健康闭包抽取为模块级（并在原处改用）——在 `make_runtime` 定义之前插入：

```python
def _make_on_health(engine):
    """EID/EM 共用健康回调 → eid_endpoint_health 簿记。独立短连接, 失败不影响采集。"""
    def _on_health(domain, endpoint, ok, note):
        try:
            with engine.begin() as conn:
                from funddm.db.dao import record_health
                record_health(conn, domain, endpoint, ok, note)
        except Exception:  # noqa: BLE001
            get_logger().exception("record_health failed: %s %s", domain, endpoint)
    return _on_health
```

`make_runtime` 内删除原 `_on_health` 闭包定义，改为一行：

```python
    client = EidClient(s, limiter, on_health=_make_on_health(engine))
```

(b) 子命令定义（p18 subs-pipeline 之后追加）：

```python
    p19 = sub.add_parser("em-nav-daily",
                         help="天天基金网全市场净值快照(真站, 限流4.5~7.5s/请求): 页宽500翻页, "
                              "全市场~2.6万行/53页约5分钟; 行ODKU幂等(UK 基金+批次净值日); "
                              "VAL_DATE=源批次日(QDII类滞后1-2天, 用户已确认该口径)")
    p19.add_argument("--date", default=None,
                     help="采集批次日 YYYY-MM-DD(缺省今日; 惯例T+1晚间跑)")
```

(c) `--date` 先验：把既有校验循环的元组扩一项：

```python
    for flag, d in (("--start", getattr(args, "start", None)),
                    ("--end", getattr(args, "end", None)),
                    ("--date", getattr(args, "date", None))):
```

(d) 分发（subs-pipeline elif 之后、`log.info("%s result: ...")` 之前追加）：

```python
    elif args.cmd in ("em-nav-daily", "em-div-daily", "em-div-backfill"):
        from funddm.coord.ratelimit import LocalRateLimiter
        from funddm.em.client import EmClient
        em = EmClient(s, LocalRateLimiter(s.min_interval, s.max_interval),
                      on_health=_make_on_health(engine))
        if args.cmd == "em-nav-daily":
            from funddm.em.nav import em_nav_daily
            stats = em_nav_daily(engine, em, store, s, pull_date=args.date)
        elif args.cmd == "em-div-daily":
            from funddm.em.div import em_div_daily
            stats = em_div_daily(engine, em, store, s, lookback_days=args.lookback)
        else:
            from funddm.em.div import em_div_backfill
            stats = em_div_backfill(engine, em, store, s, years=args.year)
```

（em-div-daily/em-div-backfill 的 argparse 定义与 handlers 在 Task 6 落地——分发分支本任务一并写入，`args.lookback`/`args.year` 属性此刻不存在，但分支只在对应 cmd 下执行，不影响 em-nav-daily。）

- [ ] **Step 6: 跑测试 + 冒烟确认**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest tests/test_em_nav.py tests/test_test_hygiene.py -v`
Expected: 全部 passed（哨兵静态扫描不放行任何违规 delete）

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m funddm.cli em-nav-daily --help`
Expected: 打印 em-nav-daily 帮助（不发请求）

- [ ] **Step 7: Commit**

```bash
cd d:/git/fund-data-manager && git add backend/funddm/em/rawreg.py backend/funddm/em/nav.py backend/funddm/cli.py backend/tests/test_em_nav.py
git commit -m "feat(em): 全市场净值快照 pipeline EmNavPipeline + CLI em-nav-daily

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 6: 分红 pipeline funddm/em/div.py + CLI em-div-daily / em-div-backfill

**Files:**
- Create: `backend/funddm/em/div.py`
- Modify: `backend/funddm/cli.py`（补 p20/p21 子命令定义）
- Test: `backend/tests/test_em_div.py`

- [ ] **Step 1: 写失败测试**

创建 `backend/tests/test_em_div.py`：

```python
"""EmDivPipeline 测试: 合成响应体(哨兵码 ZZ 段/哨兵年份 9999), dev 库隔离无真站。

年份哨兵 9999: 与真实回补年份(2000-2030)永无交集, scope/raw 路径/行清理安全。
"""
import datetime as dt
import json

import sqlalchemy as sa

from funddm.db.engine import get_engine
from funddm.db.models import t_crawl_batch, t_raw_fetch
from funddm.em.client import EmFetchResult
from funddm.em.div import EmDivPipeline
from funddm.raw_store import RawStore

BASE = "https://fund.eastmoney.com"
YEAR = 9999  # 哨兵年份


def _body(rows, total_pages=1, cur=1):
    return ('var pageinfo = [' + str(total_pages) + ', 100, ' + str(cur) + ']; '
            'var jjfh_data=' + json.dumps(rows, ensure_ascii=False) + ';').encode("utf-8")


def _row(code, rec, ex, amt, pay, flag=""):
    return [code, "哨兵基金" + code, rec, ex, amt, pay, flag]


# 页1: 除息日在远未来(恒新于水位线); 页2: 2020 老日期(恒旧于水位线)
ROWS_P1 = [_row("ZZ0001", "2099-12-25", "2099-12-28", "0.051", "2099-12-29"),
           _row("ZZ0002", "2099-12-22", "2099-12-23", "1.0", "2099-12-24")]
ROWS_P2 = [_row("ZZ0003", "2020-01-02", "2020-01-02", "0.037", "2020-01-06")]


class FakeDivClient:
    """按 (year, page) 返回预制体; 越界取用即断言失败(验证水位线停页)。"""
    def __init__(self, bodies):
        self.bodies = bodies
        self.calls = []

    def get(self, path, params=None):
        key = (int(params["year"]), int(params["page"]))
        self.calls.append((path, dict(params)))
        if key not in self.bodies:
            raise AssertionError(f"unexpected fetch: {key}")
        return EmFetchResult(self.bodies[key], 200, "text/javascript", BASE + path)


class S:
    request_timeout = 30
    backoff_base = 0.0


def _clean(engine):
    with engine.begin() as c:
        c.execute(sa.text("DELETE FROM em_fund_div WHERE FUND_CODE LIKE 'ZZ%'"))
        c.execute(t_crawl_batch.delete().where(
            t_crawl_batch.c.DOMAIN == "em_div_pipeline",
            t_crawl_batch.c.SCOPE_JSON.like('%"years": [9999]%')))
        c.execute(t_raw_fetch.delete().where(
            t_raw_fetch.c.DOMAIN == "eastmoney",
            t_raw_fetch.c.RAW_PATH.like("%/div/9999/%")))


def test_div_daily_watermark_stops(tmp_path):
    engine = get_engine()
    _clean(engine)
    bodies = {(YEAR, 1): _body(ROWS_P1, total_pages=3),
              (YEAR, 2): _body(ROWS_P2, total_pages=3, cur=2)}
    stats = EmDivPipeline(engine, FakeDivClient(bodies), RawStore(str(tmp_path)), S
                          ).run([YEAR], lookback_days=10)
    assert stats["status"] == "DONE", stats
    assert stats["requests"] == 2  # 页2 全旧于水位线 → 停, 页3 不取
    assert stats["rows"] == 3
    with engine.connect() as c:
        rows = c.execute(sa.text(
            "SELECT FUND_CODE, EX_DATE, RECORD_DATE, PAY_DATE, PER_UNIT_DIV, SOURCE_YEAR "
            "FROM em_fund_div WHERE FUND_CODE LIKE 'ZZ%'")).all()
    by_code = {r[0]: r for r in rows}
    assert str(by_code["ZZ0001"][1]) == "2099-12-28"
    assert str(by_code["ZZ0001"][4]) == "0.051"
    assert by_code["ZZ0001"][5] == YEAR
    assert str(by_code["ZZ0003"][1]) == "2020-01-02"


def test_div_odku_idempotent(tmp_path):
    engine = get_engine()
    _clean(engine)
    bodies = {(YEAR, 1): _body(ROWS_P1, total_pages=3),
              (YEAR, 2): _body(ROWS_P2, total_pages=3, cur=2)}
    pipe = EmDivPipeline(engine, FakeDivClient(bodies), RawStore(str(tmp_path)), S)
    pipe.run([YEAR], lookback_days=10)
    pipe.run([YEAR], lookback_days=10)  # 同 scope 批次复用, 重跑不增殖
    with engine.connect() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM em_fund_div "
                              "WHERE FUND_CODE LIKE 'ZZ%'")).scalar()
        ncat = c.execute(sa.text("SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                                 "WHERE RAW_PATH LIKE '%/div/9999/%'")).scalar()
    assert n == 3
    assert ncat == 2


def test_div_backfill_no_watermark(tmp_path):
    engine = get_engine()
    _clean(engine)
    bodies = {(YEAR, 1): _body(ROWS_P1, total_pages=2),
              (YEAR, 2): _body(ROWS_P2, total_pages=2, cur=2)}
    stats = EmDivPipeline(engine, FakeDivClient(bodies), RawStore(str(tmp_path)), S
                          ).run([YEAR], lookback_days=0)  # 回补模式: 无水位线, 翻到页尾
    assert stats["status"] == "DONE"
    assert stats["requests"] == 2
    assert stats["rows"] == 3


def test_div_year_without_data_done_zero(tmp_path):
    engine = get_engine()
    _clean(engine)
    # 该年无数据: jjfh_data 缺省 → 0 行 DONE
    stats = EmDivPipeline(engine, FakeDivClient({(YEAR, 1): b"var pageinfo = [1, 100, 1];"}),
                          RawStore(str(tmp_path)), S).run([YEAR], lookback_days=0)
    assert stats["status"] == "DONE"
    assert stats["rows"] == 0


def test_div_page2_fail_isolated(tmp_path):
    engine = get_engine()
    _clean(engine)

    class Flaky(FakeDivClient):
        def get(self, path, params=None):
            if int(params["page"]) == 2:
                raise RuntimeError("fake network failure")
            return super().get(path, params)

    bodies = {(YEAR, 1): _body(ROWS_P1, total_pages=3),
              (YEAR, 2): _body(ROWS_P2, total_pages=3, cur=2)}
    stats = EmDivPipeline(engine, Flaky(bodies), RawStore(str(tmp_path)), S
                          ).run([YEAR], lookback_days=0)
    assert stats["status"] == "FAILED"
    assert stats["pages_failed"] == [2]
    with engine.connect() as c:
        n = c.execute(sa.text("SELECT COUNT(*) FROM em_fund_div "
                              "WHERE FUND_CODE LIKE 'ZZ%'")).scalar()
        err = c.execute(sa.text("SELECT ERROR_MSG FROM eid_crawl_batch "
                                "WHERE DOMAIN='em_div_pipeline' "
                                "AND SCOPE_JSON LIKE '%\"years\": [9999]%'")).scalar()
    assert n == 2            # 页1已入库不回滚
    assert err and "pages failed" in err
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest tests/test_em_div.py -v`
Expected: FAIL（`No module named 'funddm.em.div'`）

- [ ] **Step 3: 实现 div.py**

创建 `backend/funddm/em/div.py`：

```python
"""天天基金网分红 pipeline(EmDivPipeline) → em_fund_div。

接口 funddataIndex_Interface.aspx?dt=8(基金分红; 拆分 dt=9 不在本表范围),
固定 100 行/页(页宽参数实测不生效), rank=FSRQ 除息日降序 + year 过滤
(2026 年实证 67 页)。增量: 当年翻页, 页内全部 EX_DATE < 水位线(今日-lookback)
即停(源按除息日降序, 后续页必更旧); 回补: lookback=0 无水位线翻到页尾。
页级独立事务(raw+ODKU), 页1/年首失败隔离记账, 年内页2+失败隔离继续。
重跑 ODKU 幂等(UK FUND_CODE+EX_DATE, 同基金同除息日罕见多事件以最新覆盖)。
限流由 EmClient 统一执行(项目规则)。
"""
from __future__ import annotations

import datetime as dt
import logging

from funddm.db.dao import (finish_batch, get_or_create_batch, insert_rows,
                           is_backed_off, update_batch_cursor)
from funddm.db.models import t_em_fund_div
from funddm.em.client import DIV_PATH, build_div_params
from funddm.em.parsers import map_div_row, parse_div_body
from funddm.em.rawreg import register_page

log = logging.getLogger("funddm.em.div")

DOMAIN = "eastmoney"
BATCH_DOMAIN = "em_div_pipeline"
DIV_UPDATES = ["FUND_NAME", "RECORD_DATE", "PAY_DATE", "PER_UNIT_DIV", "SOURCE_YEAR"]


class EmDivPipeline:
    def __init__(self, engine, client, store, settings):
        self.engine, self.client, self.store, self.settings = engine, client, store, settings
        self.batch_id: str | None = None

    def run(self, years: list[int], lookback_days: int = 0) -> dict:
        stats = {"requests": 0, "rows": 0, "pages_failed": [], "status": "DONE",
                 "error": None}
        batch = None
        try:
            if is_backed_off(self.engine, DOMAIN, DIV_PATH):
                log.warning("eastmoney div endpoint in backoff window, skip")
                stats["status"] = "SKIPPED_BACKOFF"
                return stats
            with self.engine.begin() as conn:
                batch = get_or_create_batch(conn, BATCH_DOMAIN,
                                            {"years": sorted(years),
                                             "lookback": lookback_days})
                self.batch_id = batch["BATCH_ID"]
            watermark = (dt.date.today() - dt.timedelta(days=lookback_days)
                         if lookback_days else None)
            for year in sorted(years):
                self._run_year(year, watermark, stats)
        except Exception as e:  # noqa: BLE001
            stats["status"] = "FAILED"
            stats["error"] = str(e)[:1000]
            log.exception("em div batch failed")
        if batch is not None:
            if stats["pages_failed"]:
                stats["status"] = "FAILED"
                stats["error"] = stats["error"] or f"pages failed: {stats['pages_failed']}"
            try:
                with self.engine.begin() as conn:
                    finish_batch(conn, batch["BATCH_ID"], stats["status"], stats["error"])
            except Exception:  # noqa: BLE001
                log.exception("finish failed for batch %s", batch["BATCH_ID"])
                stats["status"] = "FAILED"
                stats["error"] = stats["error"] or f"finish failed: {batch['BATCH_ID']}"
        return stats

    def _run_year(self, year: int, watermark: dt.date | None, stats: dict) -> None:
        # 年首页1 严格: total_pages 未知无法继续 → 失败记账后交给下一年
        try:
            params = build_div_params(1, year)
            res = self.client.get(DIV_PATH, params)
            parsed = parse_div_body(res.content)
            total_pages = parsed["total_pages"]
            self._commit_page(year, 1, params, res, parsed["rows"], stats)
        except Exception as e:  # noqa: BLE001
            stats["pages_failed"].append(f"{year}-p1")
            stats["error"] = stats["error"] or f"year {year} page1: {e}"[:500]
            log.exception("div year %d page1 failed", year)
            return
        for page_no in range(2, total_pages + 1):
            try:
                params = build_div_params(page_no, year)
                res = self.client.get(DIV_PATH, params)
                parsed = parse_div_body(res.content)
                self._commit_page(year, page_no, params, res, parsed["rows"], stats)
            except Exception:  # noqa: BLE001 — 页级隔离
                stats["pages_failed"].append(f"{year}-p{page_no}")
                log.exception("div year %d page %d failed", year, page_no)
                continue
            rows = self._last_rows
            if (watermark and rows
                    and all(r["EX_DATE"] < watermark for r in rows)):
                log.info("year %d page %d fully older than watermark %s — stop",
                         year, page_no, watermark)
                break

    def _commit_page(self, year, page_no, params, res, src_rows, stats) -> None:
        """单页事务: raw 归档+目录登记 + 行 ODKU + 游标簿记(原子)。"""
        rows = [map_div_row(r, year) for r in src_rows]
        with self.engine.begin() as conn:
            register_page(conn, self.store, self.batch_id, DOMAIN, DIV_PATH, params,
                          res, data_date=None,
                          relkey=f"div/{year}/p{page_no:03d}.txt")
            insert_rows(conn, t_em_fund_div, rows, DIV_UPDATES)
            update_batch_cursor(conn, self.batch_id, {"year": year, "page": page_no},
                                stats["rows"] + len(rows), stats["requests"] + 1)
        stats["rows"] += len(rows)
        stats["requests"] += 1
        self._last_rows = rows  # 供水位线判定(页事务成功提交后)


def em_div_daily(engine, client, store, settings, lookback_days: int = 10) -> dict:
    """CLI 薄封装: 当年分红增量(除息日降序翻页至 today-lookback 水位线)。"""
    year = dt.date.today().year
    return EmDivPipeline(engine, client, store, settings).run(
        [year], lookback_days=lookback_days)


def em_div_backfill(engine, client, store, settings, years: list[int]) -> dict:
    """CLI 薄封装: 指定年份全量回补(无水位线翻到页尾; 2026 约 67 页 7 分钟)。"""
    return EmDivPipeline(engine, client, store, settings).run(
        list(years), lookback_days=0)
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest tests/test_em_div.py -v`
Expected: 5 passed

- [ ] **Step 5: CLI 补 p20/p21 子命令定义**

`backend/funddm/cli.py` p19 之后追加（分发分支 Task 5 已接好）：

```python
    p20 = sub.add_parser("em-div-daily",
                         help="天天基金网分红增量(真站, 限流): 当年除息日降序翻页至"
                              "回看水位线; 行ODKU幂等(UK 基金+除息日)")
    p20.add_argument("--lookback", type=int, default=10, help="回看天数(缺省10)")
    p21 = sub.add_parser("em-div-backfill",
                         help="天天基金网分红指定年份全量回补(真站, 限流; 2026约67页7分钟)")
    p21.add_argument("--year", nargs="+", type=int, required=True,
                     help="年份可多个, 如 2026 2025")
```

- [ ] **Step 6: 跑测试 + 冒烟**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest tests/test_em_div.py tests/test_test_hygiene.py tests/test_em_nav.py -v`
Expected: 全部 passed

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m funddm.cli em-div-backfill --help`
Expected: 打印帮助

- [ ] **Step 7: Commit**

```bash
cd d:/git/fund-data-manager && git add backend/funddm/em/div.py backend/funddm/cli.py backend/tests/test_em_div.py
git commit -m "feat(em): 分红事件 pipeline EmDivPipeline + CLI em-div-daily/backfill

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

---

### Task 7: 全量回归 + 真站人工验证（人工执行）

**Files:**
- 无新文件（验证任务）

- [ ] **Step 1: 全量测试**

Run: `cd d:/git/fund-data-manager/backend && .venv/Scripts/python.exe -m pytest`
Expected: 全部 passed（含既有套件——models 镜像/卫生哨兵/DAO 等不受影响）

- [ ] **Step 2: 真站验证（repo 规则"真站操作只允许人工执行"——以下命令由用户执行，执行器不得代跑）**

```bash
cd d:/git/fund-data-manager/backend
# ① 分红 2026 回补(约 67 页 × 限流 ≈ 7 分钟):
.venv/Scripts/python.exe -m funddm.cli em-div-backfill --year 2026
# ② 净值快照(53 页 ≈ 5 分钟):
.venv/Scripts/python.exe -m funddm.cli em-nav-daily
# ③ 分红增量(<1 分钟):
.venv/Scripts/python.exe -m funddm.cli em-div-daily
```

人工核验点:
- ① 退出码 0, stats `rows≈6700, requests≈67, status DONE`;
- ② stats `rows≈26294, requests≈53, status DONE`;
- ③ stats `requests 1~3, status DONE`;
- DB 抽查: `SELECT COUNT(*), MIN(VAL_DATE), MAX(VAL_DATE) FROM em_fund_nav;`、
  `SELECT COUNT(*) FROM em_fund_div WHERE EX_DATE >= '2026-12-01';`、
  raw 目录: `data/raw/eastmoney/nav/<日期>/` 与 `data/raw/eastmoney/div/2026/`;
- 幂等抽验: ③ 重跑一次, em_fund_div 行数不变。

- [ ] **Step 3: （验证通过后）最终 commit**

```bash
cd d:/git/fund-data-manager && git status --short
# 若验证中有微调, 一并提交; 无则跳过
```

---

## Self-Review 记录

1. **Spec 覆盖**: §2.3 限流→Task 3 FakeLimiter 断言 + EmClient; §3 两表→Task 4; §4 五模块→Task 2/3/5/6; §5 页级事务/毒页清单/结构校验/空数据语义→nav.py/div.py 实现+测试(nav: page2_fail/bad_body, div: page_fail/无数据 DONE); §6 测试→Task 1/2/3/5/6 fixtures+哨兵; §8 运行节奏→Task 7 人工验证。设计 §1 集成方式 A(alembic+CLI+raw-first) ✓。
2. **占位符扫描**: 无 TBD/TODO; 所有代码步骤含完整代码; Task 5 log 行占位问题已在步骤内给出修正指令。
3. **类型一致性**: `EmFetchResult`/`register_page(conn, store, batch_id, domain, endpoint, params, res, data_date, relkey)`/`map_nav_row(row, showday, pull_date)`/`map_div_row(row, year)`/`run(pull_date=...)`/`run(years, lookback_days=...)` 各任务间签名一致; `parse_date` 由 parsers 导出、nav.py 引用; stats 键 `pages_failed` 两 pipeline 一致。
