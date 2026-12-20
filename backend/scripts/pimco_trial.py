"""PIMCO 数据源多市场全量拉取: fundDetails → pimco_* 表(自动校验, 无需人工分析)。

数据源: fundexp-ui.pimco.com/fund-explorer-api(PIMCO Product Finder 底层 API,
浏览器画像请求头 + CountryCode/LangCode/UserRole 自定义头, 每市场单请求全量)。

MARKETS 逐市场拉取(HK/US, 扩市场在 MARKETS 里加), 行打 SOURCE_MARKET 标签:
Name 分组聚合 fund 层(备用规则: Name 缺失每 share 单独建 fund), 份额类全量落库。
--only "名1,名2" 按 FULLNAME 过滤(复现试验)。映射规则全部内置(纯函数), 数据校验
两级(入库前 check_landed 违规即中止; 入库后 db_checks 逐项对源比对), 重跑幂等
(ODKU: fund 键 (SOURCE_MARKET, FULLNAME), shareclass 键 (SOURCE_MARKET, CUSIP)),
可直接定时执行。每市场至多 2 次外网请求(失败重试 1 次)。

市场数据形态差异(2026-12-19 实证):
- HK: ISIN/CUSIP/SEDOL/Ticker/Manager/Share Type/NAV Currency 全有值;
- US: 仅 CUSIP/Ticker/Name/设立日有值 —— ISIN/SEDOL/经理/Share Type/NAV 币种无源,
  映射置 NULL/默认(BASE_CURRENCY 固定 USD, DIST_POLICY 默认 '1')。

SEC_ID 试发号段 90000001 起按 (SOURCE_MARKET, FULLNAME, ISIN/CUSIP) 排序顺序分配
——市场范围变化会整体重排编号, 身份以 (SOURCE_MARKET, CUSIP) 为准(编号仅试验用)。

设计文档: docs/superpowers/specs/2026-12-19-pimco-trial-design.md
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sys
import time
import warnings
from collections import Counter
from pathlib import Path

import requests
import sqlalchemy as sa

ROOT = Path(__file__).resolve().parents[1]  # backend/
sys.path.insert(0, str(ROOT))

from funddm.config import get_settings  # noqa: E402
from funddm.raw_store import RawStore  # noqa: E402

DOMAIN, BATCH_ID = "pimco", "pimco_trial"
ENDPOINT = "/fund-explorer-api/api/dashboard/fundDetails"
API_URL = "https://fundexp-ui.pimco.com" + ENDPOINT
API_BASE = "https://fundexp-ui.pimco.com/fund-explorer-api"  # documents 等子端点的前缀
MARKETS = ("HK", "US")  # 扩市场在此追加(CountryCode)
SEC_ID_BASE = 90000001
MGMT_CO_NAME = "Pacific Investment Management Company LLC"
MGMT_CO_SHORT = "PIMCO"
SQL_FILES = (ROOT / "sql" / "pimco_fund_info.sql", ROOT / "sql" / "pimco_shareclass_info.sql")

# 浏览器画像请求头(2026-12-19 实证: 缺 sec-ch-ua/Sec-Fetch-* 被 Akamai 403,
# 缺 CountryCode/UserRole 被 API 400 "must provide user role"; 匿名回退角色 FI)。
# CountryCode/Referer 按市场在 fetch_fund_details 里覆写。
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
    "sec-ch-ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "cross-site",
    "Origin": "https://www.pimco.com",
    "UserRole": "FI",
    "LangCode": "en",
}

# Vehicle → (DOMICILE, REGION, OPERATION_MODE, LEGAL_STRUCTURE)
# OPERATION_MODE/LEGAL_STRUCTURE 用英文枚举(用户指定 2026-12-19):
# OEF=Open End Fund, CEF=Closed End Fund, INTERVAL=Interval Fund;
# UCITS=爱尔兰 UCITS plc(GIS), CORP=美国 1940 法案注册公司
VEHICLE_MAP = {
    "GIS": ("IRL", "EU", "OEF", "UCITS"),
    "MF": ("USA", "US", "OEF", "CORP"),
    "ETF": ("USA", "US", "OEF", "CORP"),
    "CEF": ("USA", "US", "CEF", "CORP"),
    "INT": ("USA", "US", "INTERVAL", "CORP"),
}


# ---------- 纯函数: 解析/分组/映射(单测覆盖) ----------

def parse_date(s: str | None) -> dt.date | None:
    if not s:
        return None
    return dt.date.fromisoformat(s)


def asset_class(row: dict) -> str:
    for c in row.get("Categories") or []:
        if c.get("name") == "Asset Class":
            vals = c.get("values") or []
            return vals[0].get("name", "") if vals else ""
    return ""


def fund_asset_class(class_rows: list[dict]) -> str:
    """fund 级 FUND_TYPE: 组内 Asset Class 众数, 并列按字母序(确定性)。
    US 16 只多资产策略单行带 2~5 个标签(实证), 首行首值规则顺序相关, 故取众数。"""
    counts: Counter = Counter()
    for r in class_rows:
        for c in r.get("Categories") or []:
            if c.get("name") == "Asset Class":
                for v in c.get("values") or []:
                    if v.get("name"):
                        counts[v["name"]] += 1
    if not counts:
        return ""
    top = max(counts.values())
    return sorted(a for a, n in counts.items() if n == top)[0]


def group_funds(rows: list[dict]) -> dict[tuple[str, str], list[dict]]:
    """按 (SOURCE_MARKET, Name) 分组; Name 缺失 → '__single__:<ISIN>' 独立组
    (备用规则 1 share=1 fund)。行须已打 SOURCE_MARKET 标签(fetch 后)。"""
    out: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        key = (r.get("SOURCE_MARKET") or "",
               r.get("Name") or f"__single__:{r.get('ISIN') or r.get('Cusip')}")
        out.setdefault(key, []).append(r)
    return out


def fund_fullname(name: str, class_rows: list[dict]) -> str:
    """fund 层名称: Name 原文; 缺失时回退 Share Class(备用规则)。"""
    if name:
        return name
    for r in class_rows:
        if r.get("Share Class"):
            return r["Share Class"]
    return next((r.get("ISIN") or r.get("Cusip") or "") for r in class_rows)


def base_currency(rows: list[dict]) -> str:
    """NAV Currency 众数; USD 存在即优先(GIS 记账本币恒 USD, 对冲份额 NAV 币种
    是份额属性不是基金属性 —— 众数规则会被对冲份额带偏, E2E 实证);
    无 USD 用众数再字母序; 全空返回 ''(上层按市场回退)。"""
    counts = Counter(r.get("NAV Currency") or "" for r in rows)
    if counts.get("USD"):
        return "USD"
    top = max(counts.values()) if counts else 0
    cands = sorted((c for c, n in counts.items() if n == top and c),
                   key=lambda c: (c != "USD", c))
    return cands[0] if cands else ""


def portfolio_managers(rows: list[dict]) -> str:
    """Manager 并集, 首次出现顺序, 顿号分隔(生产表注释约定); US 端无源 → ''。"""
    seen: list[str] = []
    for r in rows:
        for m in (r.get("Manager") or "").split(","):
            m = m.strip()
            if m and m not in seen:
                seen.append(m)
    return "、".join(seen)


def dist_policy(share_type: str) -> str:
    """HK 端按 Share Type(Accumulation→2/Income*→1); 空串(US 无源)默认 '1'。"""
    return "2" if (share_type or "").startswith("Accumulation") else "1"


def build_fund_row(market: str, name: str, class_rows: list[dict],
                   fund_code: str) -> dict:
    vehicle = (class_rows[0].get("Vehicle") or "") if class_rows else ""
    dom, region, mode, legal = VEHICLE_MAP.get(vehicle, ("USA", "US", "OEF", "CORP"))
    return {
        "FUND_CODE": fund_code,
        "FULLNAME": fund_fullname(name, class_rows),
        "SHORTNAME": fund_fullname(name, class_rows),
        "SOURCE_MARKET": market,
        "FUND_TYPE": fund_asset_class(class_rows),
        "LEGAL_STRUCTURE": legal,
        "OPERATION_MODE": mode,
        "FUND_STATUS": "A",
        "DOMICILE": dom,
        "REGION": region,
        "BASE_CURRENCY": base_currency(class_rows) or ("USD" if market == "US" else ""),
        "INCEPT_DATE": min((parse_date(r.get("Share Class Inception Date"))
                            for r in class_rows), default=None),
        "MGMT_CO_CODE": "",
        "MGMT_CO_NAME": MGMT_CO_NAME,
        "MGMT_CO_SHORT": MGMT_CO_SHORT,
        "CUSTODIAN_CODE": "",
        "CUSTODIAN_NAME": "",
        "PORTFOLIO_MANAGER": portfolio_managers(class_rows) or None,
        "IS_VALID": 1,
    }


def make_fund_codes(keys: list[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """(market, 组键) → PI001..PI0NN(按 (market, 键) 排序全局发号, 确定性)。"""
    return {key: f"PI{i:03d}" for i, key in enumerate(sorted(keys), 1)}


def assign_sec_ids(pairs: list[tuple[str, str, str]]) -> dict[tuple[str, str], int]:
    """(market, fund_fullname, isin|cusip) → {(market, alt): SEC_ID};
    按 (market, fullname, alt) 排序后顺序分配(确定性); alt 重复即拒发。"""
    alts = [(m, a) for _, _, a, m in [(p[0], p[1], p[2], p[0]) for p in pairs]]
    alts = [(p[0], p[2]) for p in pairs]
    if len(alts) != len(set(alts)):
        raise ValueError("duplicate (market, ISIN/CUSIP) — refuse to issue SEC_ID")
    ordered = sorted(pairs)
    return {(p[0], p[2]): SEC_ID_BASE + i for i, p in enumerate(ordered)}


def map_shareclass_row(row: dict, fund_id: int, sec_id: int, market: str) -> dict:
    st = row.get("Share Type") or ""
    return {
        "SEC_ID": sec_id,
        "FUND_ID": fund_id,
        "SOURCE_MARKET": market,
        "CLASS_NAME": row.get("Share Class") or "",
        "CLASS_TYPE": st or None,
        "SYMBOL": row.get("Ticker") or "",
        "SYMBOL_TYPE": "Ticker",
        "ISIN": row.get("ISIN") or None,
        "CUSIP": row.get("Cusip") or None,
        "SEDOL": row.get("Sedol") or None,
        "ISSUE_DATE": parse_date(row.get("Share Class Inception Date")),
        "PURCHASE_STATUS": 1,
        "REDEEM_STATUS": 1,
        "DIST_POLICY": dist_policy(st),
        "IS_VALID": 1,
    }


def _rkey(r: dict) -> tuple[str, str]:
    """源行/映射行的共同身份: (ISIN, CUSIP) —— 两市场并集下唯一(HK ISIN 全有,
    US CUSIP 全有, 实证唯一)。兼容源行(Cusip)与映射行(CUSIP)的键大小写。"""
    return (r.get("ISIN") or "", r.get("Cusip") or r.get("CUSIP") or "")


def check_landed(fund_rows: list[dict], class_rows: list[dict],
                 src_rows: list[dict]) -> list[str]:
    """入库前数据校验(纯函数)。返回违规清单, 空 = 通过。"""
    v: list[str] = []
    src = {_rkey(r): r for r in src_rows}
    # 1. 标识完整性: 源有值则映射必须带上; CUSIP 是幂等键恒必填
    ident_cols = (("ISIN", "ISIN"), ("CUSIP", "Cusip"), ("SEDOL", "Sedol"),
                  ("SYMBOL", "Ticker"))
    for c in class_rows:
        if not c.get("CUSIP"):
            v.append(f"幂等键缺失: {c.get('ISIN') or c.get('SYMBOL')} CUSIP 为空")
        s = src.get(_rkey(c), {})
        for col, skey in ident_cols:
            if s.get(skey) and not c.get(col):
                v.append(f"标识缺失: {_rkey(c)} {col} 为空(源有值)")
    # 2. DIST_POLICY 与 Share Type 映射一致(空 Share Type → 默认 '1')
    for c in class_rows:
        want = dist_policy(src.get(_rkey(c), {}).get("Share Type") or "")
        if c.get("DIST_POLICY") != want:
            v.append(f"DIST_POLICY 错: {_rkey(c)} 落 {c.get('DIST_POLICY')}, 应 {want}")
    # 3. 唯一性: SEC_ID 全局; CUSIP 全局; ISIN 非空集内
    if len({c["SEC_ID"] for c in class_rows}) != len(class_rows):
        v.append("SEC_ID 重复")
    cusips = [c["CUSIP"] for c in class_rows if c.get("CUSIP")]
    if len(cusips) != len(set(cusips)):
        v.append("CUSIP 重复")
    isins = [c["ISIN"] for c in class_rows if c.get("ISIN")]
    if len(isins) != len(set(isins)):
        v.append("ISIN 重复(非空集)")
    # 4. fund 引用完整(fund 身份 (SOURCE_MARKET, FULLNAME); class 侧 _FUND_KEY
    #    为元组或 _FUND_FULLNAME/FUND_ID, 入库前入库后两态兼容)
    def _fid(f: dict):
        return (f.get("SOURCE_MARKET") or "",
                f.get("_FUND_FULLNAME") or f.get("FUND_ID"))

    def _cid(c: dict):
        if c.get("_FUND_KEY"):
            return c["_FUND_KEY"]
        return (c.get("SOURCE_MARKET") or "",
                c.get("_FUND_FULLNAME") or c.get("FUND_ID"))

    fids = {_fid(f) for f in fund_rows}
    for c in class_rows:
        if _cid(c) not in fids:
            v.append(f"孤儿份额: {_rkey(c)} 无对应 fund 行")
    # 5. fund 层聚合自洽: BASE_CURRENCY ∈ 组内币种(源有币种才查; US 无源跳过);
    #    INCEPT_DATE = min(ISSUE_DATE)
    for f in fund_rows:
        grp = [c for c in class_rows if _cid(c) == _fid(f)]
        if not grp:
            v.append(f"空 fund: {f['SOURCE_MARKET']}/{f['FULLNAME']} 无份额行")
            continue
        cur = {x for x in (src.get(_rkey(c), {}).get("NAV Currency") for c in grp) if x}
        if cur and f["BASE_CURRENCY"] not in cur:
            v.append(f"BASE_CURRENCY 越界: {f['SOURCE_MARKET']}/{f['FULLNAME']}"
                     f"={f['BASE_CURRENCY']}")
        dates = [c["ISSUE_DATE"] for c in grp if c["ISSUE_DATE"]]
        if dates and f["INCEPT_DATE"] != min(dates):
            v.append(f"INCEPT_DATE 自洽破坏: {f['SOURCE_MARKET']}/{f['FULLNAME']}"
                     f"={f['INCEPT_DATE']}, min(ISSUE_DATE)={min(dates)}")
    return v


# ---------- benchmark 富化(纯函数) ----------

BENCH_STOP = re.compile(
    r"\b(represents?|tracks?|measures?|consists|comprised|comprises|seeks?|reflects?"
    r"|includes?|is|are)\b",
    re.I)


def parse_benchmark(text: str) -> str | None:
    """从 fact sheet 文本提取 benchmark 名称("About the Benchmark" 段首句主语)。
    真实样本: 'About the Benchmark\\nBloomberg U.S. Aggregate Index represents
    securities that are SEC-registered, ...' → 'Bloomberg U.S. Aggregate Index'。"""
    m = re.search(r"About the Benchmark\s*\n", text)
    if not m:
        return None
    para = text[m.end():m.end() + 800].replace("\n", " ")
    m2 = BENCH_STOP.search(para)
    name = para[:m2.start()] if m2 else re.split(r"(?<=[.!?])\s", para, maxsplit=1)[0]
    name = re.sub(r"\s+", " ", (name or "")).strip()
    return name[:500] or None


def pick_base_class(grp: list[dict]) -> dict:
    """基准类: USD 非对冲优先(基金记账本币口径的 fact sheet), 次选非对冲, 再首个。"""
    return sorted(grp, key=lambda r: (
        (r.get("NAV Currency") or "") != "USD",
        (r.get("Hedging Style") or "NA") == "Hedged"))[0]


# ---------- IO / DB ----------

def fetch_fund_details(session: requests.Session, market: str) -> tuple[bytes, dict]:
    """GET fundDetails(按市场), 失败重试 1 次(间隔 10s)。返回 (原始字节, 解析 dict)。"""
    headers = dict(BROWSER_HEADERS)
    headers["CountryCode"] = market
    headers["Referer"] = f"https://www.pimco.com/{market.lower()}/en/product-finder"
    last_err: Exception | None = None
    for attempt in (1, 2):
        try:
            r = session.get(API_URL, params={"selectedViewNav": "NAV"},
                            headers=headers, timeout=30)
            r.raise_for_status()
            payload = r.json()
            if not isinstance(payload.get("data"), list) or "asOfDate" not in payload:
                raise ValueError(f"响应信封异常: keys={list(payload)[:8]}")
            return r.content, payload
        except (requests.RequestException, ValueError) as e:
            last_err = e
            if attempt == 1:
                time.sleep(10)
    raise RuntimeError(f"fundDetails[{market}] 拉取失败(2 次): {last_err}")


def exec_ddl(engine: sa.Engine) -> None:
    stmts: list[str] = []
    for f in SQL_FILES:
        # 先剥离整行注释(防注释内嵌分号破坏切分), 再按分号切语句
        body = "\n".join(ln for ln in f.read_text(encoding="utf-8").splitlines()
                         if not ln.strip().startswith("--"))
        for s in body.split(";"):
            if s.strip():
                stmts.append(s)
    with engine.begin() as conn:
        for s in stmts:
            conn.execute(sa.text(s))


def register_raw(store: RawStore, engine: sa.Engine, content: bytes,
                 payload: dict, market: str) -> str:
    """RawStore 落盘 + eid_raw_fetch_catalog 登记(DOMAIN='pimco', 逐市场一行)。"""
    latest_day = payload["asOfDate"]["latestDay"]
    stored = store.save(DOMAIN, f"fundDetails_{market}_{latest_day}.json", content, meta={
        "url": API_URL, "params": {"selectedViewNav": "NAV", "market": market},
        "batch_id": BATCH_ID, "http_status": 200, "content_type": "application/json"})
    param_json = json.dumps({"selectedViewNav": "NAV", "market": market})
    param_sha = hashlib.sha256(param_json.encode()).hexdigest()
    data_date = dt.date.fromisoformat(latest_day)
    with engine.begin() as conn:
        row = conn.execute(sa.text(
            "SELECT ID FROM eid_raw_fetch_catalog "
            "WHERE DOMAIN=:d AND BATCH_ID=:b AND PARAM_SHA256=:p"),
            {"d": DOMAIN, "b": BATCH_ID, "p": param_sha}).scalar()
        if row is None:
            conn.execute(sa.text(
                "INSERT INTO eid_raw_fetch_catalog (BATCH_ID, DOMAIN, ENDPOINT, PARAM_JSON,"
                " PARAM_SHA256, URL, HTTP_STATUS, CONTENT_TYPE, CONTENT_BYTES,"
                " CONTENT_SHA256, RAW_PATH, META_PATH, DATA_DATE, ETL_STATUS, FETCHED_AT)"
                " VALUES (:b, :d, :e, :pj, :ps, :u, 200, 'application/json', :cb, :cs,"
                " :rp, :mp, :dd, 'DONE', NOW())"),
                {"b": BATCH_ID, "d": DOMAIN, "e": ENDPOINT, "pj": param_json,
                 "ps": param_sha, "u": API_URL, "cb": len(content),
                 "cs": stored.sha256, "rp": stored.rel_path, "mp": stored.meta_path,
                 "dd": data_date})
        else:
            conn.execute(sa.text(
                "UPDATE eid_raw_fetch_catalog SET CONTENT_BYTES=:cb, CONTENT_SHA256=:cs,"
                " RAW_PATH=:rp, META_PATH=:mp, DATA_DATE=:dd, FETCHED_AT=NOW() WHERE ID=:id"),
                {"cb": len(content), "cs": stored.sha256, "rp": stored.rel_path,
                 "mp": stored.meta_path, "dd": data_date, "id": row})
    return stored.rel_path


def load(engine: sa.Engine, fund_rows: list[dict], class_rows: list[dict]) -> None:
    """ODKU 入库(fund 键 (SOURCE_MARKET, FULLNAME), shareclass 键 (SOURCE_MARKET, CUSIP))。"""
    fund_sql = sa.text(
        "INSERT INTO pimco_fund_info (FUND_CODE, FULLNAME, SHORTNAME, SOURCE_MARKET,"
        " FUND_TYPE, LEGAL_STRUCTURE, OPERATION_MODE, FUND_STATUS, DOMICILE, REGION,"
        " BASE_CURRENCY, INCEPT_DATE, MGMT_CO_CODE, MGMT_CO_NAME, MGMT_CO_SHORT,"
        " CUSTODIAN_CODE, CUSTODIAN_NAME, PORTFOLIO_MANAGER, IS_VALID)"
        " VALUES (:FUND_CODE, :FULLNAME, :SHORTNAME, :SOURCE_MARKET, :FUND_TYPE,"
        " :LEGAL_STRUCTURE, :OPERATION_MODE, :FUND_STATUS, :DOMICILE, :REGION,"
        " :BASE_CURRENCY, :INCEPT_DATE, :MGMT_CO_CODE, :MGMT_CO_NAME, :MGMT_CO_SHORT,"
        " :CUSTODIAN_CODE, :CUSTODIAN_NAME, :PORTFOLIO_MANAGER, :IS_VALID)"
        " ON DUPLICATE KEY UPDATE FUND_CODE=VALUES(FUND_CODE), SHORTNAME=VALUES(SHORTNAME),"
        " FUND_TYPE=VALUES(FUND_TYPE), LEGAL_STRUCTURE=VALUES(LEGAL_STRUCTURE),"
        " OPERATION_MODE=VALUES(OPERATION_MODE), FUND_STATUS=VALUES(FUND_STATUS),"
        " DOMICILE=VALUES(DOMICILE), REGION=VALUES(REGION), BASE_CURRENCY=VALUES(BASE_CURRENCY),"
        " INCEPT_DATE=VALUES(INCEPT_DATE), MGMT_CO_NAME=VALUES(MGMT_CO_NAME),"
        " MGMT_CO_SHORT=VALUES(MGMT_CO_SHORT), PORTFOLIO_MANAGER=VALUES(PORTFOLIO_MANAGER),"
        " IS_VALID=VALUES(IS_VALID)")
    class_sql = sa.text(
        "INSERT INTO pimco_shareclass_info (SEC_ID, FUND_ID, SOURCE_MARKET, CLASS_NAME,"
        " CLASS_TYPE, SYMBOL, SYMBOL_TYPE, ISIN, CUSIP, SEDOL, ISSUE_DATE,"
        " PURCHASE_STATUS, REDEEM_STATUS, DIST_POLICY, IS_VALID)"
        " VALUES (:SEC_ID, :FUND_ID, :SOURCE_MARKET, :CLASS_NAME, :CLASS_TYPE, :SYMBOL,"
        " :SYMBOL_TYPE, :ISIN, :CUSIP, :SEDOL, :ISSUE_DATE, :PURCHASE_STATUS,"
        " :REDEEM_STATUS, :DIST_POLICY, :IS_VALID)"
        " ON DUPLICATE KEY UPDATE SEC_ID=VALUES(SEC_ID), FUND_ID=VALUES(FUND_ID),"
        " CLASS_NAME=VALUES(CLASS_NAME), CLASS_TYPE=VALUES(CLASS_TYPE), SYMBOL=VALUES(SYMBOL),"
        " SYMBOL_TYPE=VALUES(SYMBOL_TYPE), ISIN=VALUES(ISIN), SEDOL=VALUES(SEDOL),"
        " ISSUE_DATE=VALUES(ISSUE_DATE), DIST_POLICY=VALUES(DIST_POLICY),"
        " IS_VALID=VALUES(IS_VALID)")
    with engine.begin() as conn:
        conn.execute(fund_sql, [{k: v for k, v in f.items() if k != "_FUND_FULLNAME"}
                                for f in fund_rows])
        id_rows = conn.execute(sa.text(
            "SELECT FUND_ID, SOURCE_MARKET, FULLNAME FROM pimco_fund_info")).all()
        name2id = {(m, n): fid for fid, m, n in id_rows}
        for c in class_rows:
            c["FUND_ID"] = name2id[c["_FUND_KEY"]]
        conn.execute(class_sql, [{k: v for k, v in c.items() if k != "_FUND_KEY"}
                                 for c in class_rows])


def register_fetch(store: RawStore, engine: sa.Engine, param_dict: dict, url: str,
                   content: bytes, http_status: int, content_type: str,
                   data_date: dt.date | None, relkey: str, endpoint: str) -> str:
    """通用 raw 落盘 + eid_raw_fetch_catalog 登记(幂等键 PARAM_SHA256)。返回 RAW_PATH。"""
    stored = store.save(DOMAIN, relkey, content, meta={
        "url": url, "params": param_dict, "batch_id": BATCH_ID,
        "http_status": http_status, "content_type": content_type})
    param_json = json.dumps(param_dict, sort_keys=True, ensure_ascii=False)
    param_sha = hashlib.sha256(param_json.encode()).hexdigest()
    with engine.begin() as conn:
        row = conn.execute(sa.text(
            "SELECT ID FROM eid_raw_fetch_catalog "
            "WHERE DOMAIN=:d AND BATCH_ID=:b AND PARAM_SHA256=:p"),
            {"d": DOMAIN, "b": BATCH_ID, "p": param_sha}).scalar()
        if row is None:
            conn.execute(sa.text(
                "INSERT INTO eid_raw_fetch_catalog (BATCH_ID, DOMAIN, ENDPOINT, PARAM_JSON,"
                " PARAM_SHA256, URL, HTTP_STATUS, CONTENT_TYPE, CONTENT_BYTES,"
                " CONTENT_SHA256, RAW_PATH, META_PATH, DATA_DATE, ETL_STATUS, FETCHED_AT)"
                " VALUES (:b, :d, :e, :pj, :ps, :u, :hs, :ct, :cb, :cs, :rp, :mp, :dd,"
                " 'DONE', NOW())"),
                {"b": BATCH_ID, "d": DOMAIN, "e": endpoint, "pj": param_json,
                 "ps": param_sha, "u": url, "hs": http_status, "ct": content_type,
                 "cb": len(content), "cs": stored.sha256, "rp": stored.rel_path,
                 "mp": stored.meta_path, "dd": data_date})
        else:
            conn.execute(sa.text(
                "UPDATE eid_raw_fetch_catalog SET CONTENT_BYTES=:cb, CONTENT_SHA256=:cs,"
                " RAW_PATH=:rp, META_PATH=:mp, DATA_DATE=:dd, FETCHED_AT=NOW() WHERE ID=:id"),
                {"cb": len(content), "cs": stored.sha256, "rp": stored.rel_path,
                 "mp": stored.meta_path, "dd": data_date, "id": row})
    return stored.rel_path


def enrich_benchmarks(engine: sa.Engine, session: requests.Session, store: RawStore,
                      fund_rows: list[dict], cls_by_fund: dict) -> dict:
    """逐基金: documents 接口(CUSIP 索引) → Fact Sheet PDF → fitz 解析 benchmark
    → ODKU 回写 pimco_fund_info.BENCHMARK。PDF 原样落盘+登记(raw-first)。
    非致命: 单基金失败计数并继续(基金主数据已落库)。"""
    stats = {"ok": 0, "no_doc": 0, "no_parse": 0, "dl_fail": 0}
    headers = dict(BROWSER_HEADERS)
    total = len(fund_rows)
    for i, f in enumerate(fund_rows, 1):
        m = f["SOURCE_MARKET"]
        h = dict(headers)
        h["CountryCode"] = m
        h["Referer"] = f"https://www.pimco.com/{m.lower()}/en/product-finder"
        base = pick_base_class(cls_by_fund[(m, f["_FUND_FULLNAME"])])
        cusip = base.get("Cusip")
        if not cusip:
            stats["no_doc"] += 1
            continue
        try:
            r = session.get(f"{API_BASE}/api/dashboard/{cusip}/documents",
                            params={"isPvit": "false"}, headers=h, timeout=30)
            r.raise_for_status()
            fs = [d for d in (r.json().get("literatureDocuments") or [])
                  if d.get("name") == "Fact Sheets" and d.get("fileType") == "pdf"]
            if not fs:
                stats["no_doc"] += 1
                continue
            fs.sort(key=lambda d: d.get("date") or "")
            fs = fs[-1]
            pr = session.get(fs["url"], headers=h, timeout=60)
            content = pr.content
            if not content.startswith(b"%PDF") or len(content) < 10240:
                raise ValueError(f"invalid pdf ({len(content)}B)")
        except Exception as e:
            stats["dl_fail"] += 1
            print(f"   [{m}/{f['_FUND_FULLNAME']}] 拉取失败: {e}")
            time.sleep(2.0)
            continue
        date = fs.get("date") or ""
        register_fetch(store, engine,
                       {"cusip": cusip, "documentId": fs.get("documentId", "")[:64],
                        "title": fs.get("title", "")[:200]},
                       fs["url"], content, pr.status_code,
                       pr.headers.get("Content-Type", "application/pdf"),
                       dt.date.fromisoformat(date) if date else None,
                       f"factsheet/{cusip}_{date}.pdf",
                       f"/fund-explorer-api/api/dashboard/{cusip}/documents")
        import fitz
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            doc = fitz.open(stream=content, filetype="pdf")
            text = "\n".join(p.get_text() for p in doc)
            doc.close()
        name = parse_benchmark(text)
        if not name:
            stats["no_parse"] += 1
        else:
            with engine.begin() as conn:
                conn.execute(sa.text(
                    "UPDATE pimco_fund_info SET BENCHMARK=:b "
                    "WHERE SOURCE_MARKET=:mk AND FULLNAME=:n"),
                    {"b": name, "mk": m, "n": f["_FUND_FULLNAME"]})
            stats["ok"] += 1
        if i % 20 == 0 or i == total:
            print(f"   进度 {i}/{total} (命中 {stats['ok']})")
        time.sleep(2.0)
    return stats


def db_checks(engine: sa.Engine, expected_funds: list[dict],
              expected_classes: int, src_rows: list[dict]) -> list[str]:
    """入库后 DB 级数据校验(表专用, 全表守恒)。返回违规清单, 空 = 通过。"""
    v: list[str] = []
    src = {_rkey(r): r for r in src_rows}
    with engine.connect() as conn:
        n_fund = conn.execute(sa.text(
            "SELECT COUNT(*) FROM pimco_fund_info")).scalar()
        n_class = conn.execute(sa.text(
            "SELECT COUNT(*) FROM pimco_shareclass_info")).scalar()
        if n_fund != len(expected_funds):
            v.append(f"fund 行数不守恒: DB={n_fund}, 期望={len(expected_funds)}")
        if n_class != expected_classes:
            v.append(f"shareclass 行数不守恒: DB={n_class}, 期望={expected_classes}")
        orphans = conn.execute(sa.text(
            "SELECT COUNT(*) FROM pimco_shareclass_info s LEFT JOIN pimco_fund_info f"
            " ON s.FUND_ID=f.FUND_ID WHERE f.FUND_ID IS NULL")).scalar()
        if orphans:
            v.append(f"孤儿份额 FUND_ID: {orphans} 行")
        # 标识列守恒: DB 空值数 == 源无值数(逐列, 市场无源即应空)
        ident_cols = (("ISIN", "ISIN"), ("CUSIP", "Cusip"), ("SEDOL", "Sedol"),
                      ("SYMBOL", "Ticker"))
        for col, skey in ident_cols:
            expected_null = sum(1 for r in src_rows if not r.get(skey))
            db_null = conn.execute(sa.text(
                f"SELECT COUNT(*) FROM pimco_shareclass_info "
                f"WHERE {col} IS NULL OR {col}=''")).scalar()
            if db_null != expected_null:
                v.append(f"标识列 {col} 空值不守恒: DB={db_null}, 源无值={expected_null}")
        for cols, cond in (("SEC_ID", ""), ("SOURCE_MARKET, CUSIP", ""),
                           ("ISIN", "ISIN IS NOT NULL")):
            dup = conn.execute(sa.text(
                f"SELECT COUNT(*) FROM (SELECT {cols} FROM pimco_shareclass_info"
                f" {('WHERE ' + cond) if cond else ''} GROUP BY {cols} HAVING COUNT(*)>1) t"
            )).scalar()
            if dup:
                v.append(f"{cols} 重复: {dup} 组")
        # 每基金抽 1 个份额类(CUSIP 序首行), DB 与源逐字段比对(市场无源列比对默认值)
        for ef in expected_funds:
            row = conn.execute(sa.text(
                "SELECT s.* FROM pimco_shareclass_info s JOIN pimco_fund_info f"
                " ON s.FUND_ID=f.FUND_ID WHERE f.SOURCE_MARKET=:m AND f.FULLNAME=:n"
                " ORDER BY s.CUSIP LIMIT 1"),
                {"m": ef["SOURCE_MARKET"], "n": ef["FULLNAME"]}).mappings().first()
            if row is None:
                continue
            r = src.get((row["ISIN"] or "", row["CUSIP"]))
            if not r:
                v.append(f"{ef['SOURCE_MARKET']}/{ef['FULLNAME']}: 抽样行 "
                         f"{row['CUSIP']} 不在源数据")
                continue
            for dbcol, skey in (("CUSIP", "Cusip"), ("SYMBOL", "Ticker"),
                                ("CLASS_NAME", "Share Class")):
                if (row[dbcol] or None) != (r.get(skey) or None):
                    v.append(f"{ef['FULLNAME']}/{row['CUSIP']} {dbcol} 不一致: "
                             f"DB={row[dbcol]!r}, SRC={r.get(skey)!r}")
            for dbcol, skey in (("ISIN", "ISIN"), ("SEDOL", "Sedol"),
                                ("CLASS_TYPE", "Share Type")):
                if (row[dbcol] or None) != (r.get(skey) or None):
                    v.append(f"{ef['FULLNAME']}/{row['CUSIP']} {dbcol} 不一致: "
                             f"DB={row[dbcol]!r}, SRC={r.get(skey) or None!r}")
            if str(row["ISSUE_DATE"]) != (r.get("Share Class Inception Date") or ""):
                v.append(f"{ef['FULLNAME']}/{row['CUSIP']} ISSUE_DATE 不一致: "
                         f"DB={row['ISSUE_DATE']}, SRC={r.get('Share Class Inception Date')}")
            if row["DIST_POLICY"] != dist_policy(r.get("Share Type") or ""):
                v.append(f"{ef['FULLNAME']}/{row['CUSIP']} DIST_POLICY 不一致")
    return v


# ---------- 主流程 ----------

def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    import argparse
    ap = argparse.ArgumentParser(description="PIMCO fundDetails 多市场全量拉取入 pimco_* 表")
    ap.add_argument("--only", default="", help="按 FULLNAME 逗号分隔过滤(缺省=全市场)")
    ap.add_argument("--skip-benchmark", action="store_true",
                    help="跳过 benchmark 富化(省去逐基金 documents+PDF 请求)")
    args = ap.parse_args()
    only = {s.strip() for s in args.only.split(",") if s.strip()}

    settings = get_settings()
    engine = sa.create_engine(settings.db_url)
    store = RawStore(settings.data_root)

    print("== 1. 建表(幂等) ==")
    exec_ddl(engine)
    print("   pimco_fund_info / pimco_shareclass_info 就绪")

    print(f"== 2. 逐市场拉取 fundDetails{MARKETS} ==")
    session = requests.Session()
    src_rows: list[dict] = []
    raw_paths: list[str] = []
    for m in MARKETS:
        content, payload = fetch_fund_details(session, m)
        for r in payload["data"]:
            r["SOURCE_MARKET"] = m
        raw_paths.append(register_raw(store, engine, content, payload, m))
        print(f"   [{m}] HTTP 200, {len(payload['data'])} 行, "
              f"asOfDate={payload['asOfDate']['latestDay']}")
        src_rows.extend(payload["data"])
    print(f"   raw: {[p for p in raw_paths]}")

    print("== 3. 选基金 ==")
    if only:
        src_rows = [r for r in src_rows if fund_fullname(
            r.get("Name") or "", [r]) in only]
    print(f"   命中 {len(src_rows)} 个份额类")

    print("== 4. 分组聚合 + 发号 ==")
    groups = group_funds(src_rows)
    fund_codes = make_fund_codes(list(groups))
    fund_rows = [build_fund_row(m, key, grp, fund_codes[(m, key)])
                 for (m, key), grp in groups.items()]
    # FULLNAME 跨组冲突(备用规则回退撞名)属数据异常, 拒绝落库
    seen_full: dict[tuple[str, str], str] = {}
    for f in fund_rows:
        k = (f["SOURCE_MARKET"], f["FULLNAME"])
        if k in seen_full:
            raise ValueError(f"FULLNAME 冲突: {k} 来自多个分组, 拒绝落库")
        seen_full[k] = f["FUND_CODE"]
    fund_rows.sort(key=lambda f: (f["SOURCE_MARKET"], f["FULLNAME"]))
    full2key = {(m, fund_fullname(k, grp)): (m, k) for (m, k), grp in groups.items()}
    for f in fund_rows:  # 入库前 fund 身份 = (市场, FULLNAME)
        f["_FUND_FULLNAME"] = f["FULLNAME"]
    pairs = []
    for (m, key), grp in groups.items():
        for r in grp:
            alt = r.get("ISIN") or r.get("Cusip")
            if not alt:
                raise ValueError(f"行缺 ISIN 且缺 CUSIP, 无法发号: {r.get('Name')}")
            pairs.append((m, fund_fullname(key, grp), alt))
    sec_ids = assign_sec_ids(pairs)
    class_rows = []
    cls_by_fund = {}
    for f in fund_rows:
        m, key = full2key[(f["SOURCE_MARKET"], f["_FUND_FULLNAME"])]
        cls_by_fund[(f["SOURCE_MARKET"], f["_FUND_FULLNAME"])] = groups[(m, key)]
        for r in groups[(m, key)]:
            c = map_shareclass_row(r, fund_id=-1,
                                   sec_id=sec_ids[(m, r.get("ISIN") or r.get("Cusip"))],
                                   market=m)
            c["_FUND_KEY"] = (f["SOURCE_MARKET"], f["_FUND_FULLNAME"])
            class_rows.append(c)
    print(f"   {len(fund_rows)} fund + {len(class_rows)} shareclass"
          f"(SEC_ID 按 (市场,FULLNAME,ISIN/CUSIP) 排序; 范围变化会重排, 身份以"
          f" (SOURCE_MARKET, CUSIP) 为准)")

    print("== 5. 入库前校验(check_landed) ==")
    v1 = check_landed(fund_rows, class_rows, src_rows)
    if v1:
        for x in v1:
            print(f"   VIOLATION: {x}")
        return 1
    print(f"   通过({len(fund_rows)} fund + {len(class_rows)} shareclass)")

    print("== 6. 入库(ODKU 幂等) ==")
    load(engine, fund_rows, class_rows)

    print("== 7. 入库后校验(db_checks) ==")
    v2 = db_checks(engine,
                   [{"SOURCE_MARKET": f["SOURCE_MARKET"], "FULLNAME": f["FULLNAME"]}
                    for f in fund_rows], len(class_rows), src_rows)
    if v2:
        for x in v2:
            print(f"   VIOLATION: {x}")
        return 1
    print("   通过")

    print("== 8. benchmark 富化(逐基金 Fact Sheet PDF, ~2s/基金) ==")
    if args.skip_benchmark:
        print("   跳过(--skip-benchmark)")
    else:
        bs = enrich_benchmarks(engine, session, store, fund_rows, cls_by_fund)
        print(f"   命中 {bs['ok']}/{len(fund_rows)} | 无文档 {bs['no_doc']} | "
              f"解析失败 {bs['no_parse']} | 下载失败 {bs['dl_fail']}")

    print("== 9. 落库结果 ==")
    with engine.connect() as conn:
        for f in fund_rows:
            fid, cnt, incept, bench = conn.execute(sa.text(
                "SELECT f.FUND_ID, COUNT(s.SEC_ID), MIN(s.ISSUE_DATE), f.BENCHMARK "
                "FROM pimco_fund_info f"
                " LEFT JOIN pimco_shareclass_info s ON s.FUND_ID=f.FUND_ID"
                " WHERE f.SOURCE_MARKET=:m AND f.FULLNAME=:n GROUP BY f.FUND_ID"),
                {"m": f["SOURCE_MARKET"], "n": f["FULLNAME"]}).first()
            pm = f["PORTFOLIO_MANAGER"] or "(US无源)"
            print(f"   [{f['FUND_CODE']}] {f['SOURCE_MARKET']}/{f['FULLNAME']}"
                  f" (FUND_ID={fid}): {cnt} 份额类, {f['FUND_TYPE']}, "
                  f"BASE={f['BASE_CURRENCY']}, INCEPT={incept}, "
                  f"BENCH={ (bench or '-')[:40] }, PM={pm[:40]}")
    print(f"E2E 完成: 全部校验通过({len(fund_rows)} fund + {len(class_rows)} shareclass)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
