"""天天基金网按基金历史净值 pipeline(EmNavHistoryPipeline) → em_fund_nav。

源: api.fund.eastmoney.com/f10/lsjz?fundCode=<码>&pageIndex=N&pageSize=20
(2026-12-20 实证: 服务端钳 20 行/页, FSRQ 降序, TotalCount 全史行数;
Referer 必带 fundf10.eastmoney.com/jjjz_<码>.html, 缺失 ErrCode=-999)。
响应纯 JSON, 逐行含真实日期+当日申赎状态——比列表接口更全, 可将"前日转行"
产生的无状态行升级为真实历史状态。
窗口语义: [--start, --end](end 缺省今日), FSRQ 降序翻页, 页内全部早于 start
即停(后页必更旧); 窗外行(晚于 end)不入库但继续翻页。页事务 raw+ODKU 原子,
ODKU 更新列 [UNIT_NAV, ACC_NAV, SUBS_STATUS, REDEEM_STATUS, PULL_DATE]——
不触碰 FUND_NAME/PRE_*(源无此数据, 保住既有行的前日列)。单基金失败记账
codes_failed 后继续下一只(页失败即止该基金剩余页, 有界)。限流由 EmClient
统一执行(项目规则)。
"""
from __future__ import annotations

import datetime as dt
import json
import logging

from funddm.db.dao import (finish_batch, get_or_create_batch, insert_rows,
                           is_backed_off, update_batch_cursor)
from funddm.db.models import t_em_fund_nav
from funddm.em.parsers import _num, parse_date
from funddm.em.rawreg import register_page

log = logging.getLogger("funddm.em.nav_history")

API_BASE = "https://api.fund.eastmoney.com"
LSJZ_PATH = "/f10/lsjz"
DOMAIN = "eastmoney"                   # RAW 归档域 + 目录 DOMAIN(与 nav/div 一致)
BATCH_DOMAIN = "em_nav_history"        # 批次域; BATCH_ID=日期_域_序号(VARCHAR32) → 域名须短
LSJZ_PAGE_SIZE = 20                    # 服务端硬钳实证(更大 pageSize 回显仍 20)
LSJZ_UPDATES = ["UNIT_NAV", "ACC_NAV", "SUBS_STATUS", "REDEEM_STATUS", "PULL_DATE"]


def lsjz_referer(code: str) -> str:
    return f"http://fundf10.eastmoney.com/jjjz_{code}.html"


def build_lsjz_params(code: str, page_no: int) -> dict:
    return {"fundCode": code, "pageIndex": str(page_no),
            "pageSize": str(LSJZ_PAGE_SIZE)}


def parse_lsjz_body(content: bytes) -> dict:
    """lsjz JSON → {rows, total}。ErrCode!=0 / Data 缺失 → ValueError(参数/改版
    信号, 不静默当空); LSJZList 空 → rows=[](该基金无数据或窗口外)。"""
    data = json.loads(content.decode("utf-8", errors="replace"))
    if data.get("ErrCode") != 0:
        raise ValueError(f"lsjz ErrCode={data.get('ErrCode')!r} (ErrMsg={data.get('ErrMsg')!r})")
    payload = data.get("Data")
    if not isinstance(payload, dict):
        raise ValueError("lsjz body missing Data object")
    rows = payload.get("LSJZList") or []
    total = data.get("TotalCount") or 0
    return {"rows": rows, "total": int(total)}


def map_lsjz_row(code: str, rec: dict, pull: dt.date) -> dict | None:
    """LSJZList 行 → em_fund_nav 行 dict; FSRQ 空的行跳过(None)。FSRQ 坏格式
    抛错炸页(fail-loud)。FUND_NAME/PRE_* 列源无 → 不写(insert 落 NULL)。"""
    if not rec.get("FSRQ"):
        return None
    return {
        "FUND_CODE": code,
        "VAL_DATE": parse_date(rec["FSRQ"]),
        "UNIT_NAV": _num(rec.get("DWJZ")),
        "ACC_NAV": _num(rec.get("LJJZ")),
        "SUBS_STATUS": rec.get("SGZT") or None,
        "REDEEM_STATUS": rec.get("SHZT") or None,
        "PULL_DATE": pull,
    }


class EmNavHistoryPipeline:
    def __init__(self, engine, client, store, settings):
        self.engine, self.client, self.store, self.settings = engine, client, store, settings
        self.batch_id: str | None = None

    def run(self, codes: list[str], start_date: str, end_date: str | None = None) -> dict:
        end = dt.date.fromisoformat(end_date) if end_date else dt.date.today()
        start = dt.date.fromisoformat(start_date)
        ordered = sorted(set(codes))       # scope 与循环共用同一去重序列(键序稳定)
        stats = {"requests": 0, "rows": 0, "codes_failed": [], "status": "DONE",
                 "error": None}
        batch = None
        try:
            if start > end:
                raise ValueError(f"invalid window: start {start} > end {end}")
            if is_backed_off(self.engine, DOMAIN, LSJZ_PATH):
                log.warning("eastmoney lsjz endpoint in backoff window, skip")
                stats["status"] = "SKIPPED_BACKOFF"
                return stats
            with self.engine.begin() as conn:
                batch = get_or_create_batch(conn, BATCH_DOMAIN,
                                            {"codes": ordered, "start": start.isoformat(),
                                             "end": end.isoformat()})
                self.batch_id = batch["BATCH_ID"]
            for code in ordered:
                try:
                    self._run_code(code, start, end, stats)
                except Exception as e:  # noqa: BLE001 — 单基金失败隔离, 记账后继续
                    stats["codes_failed"].append(code)
                    stats["error"] = stats["error"] or f"{code}: {e}"[:500]
                    log.exception("nav_history code %s failed", code)
        except Exception as e:  # noqa: BLE001 — 整批收口(簿记失败等)
            stats["status"] = "FAILED"
            stats["error"] = str(e)[:1000]
            log.exception("em nav history batch failed")
        if batch is not None:
            if stats["codes_failed"]:
                stats["status"] = "FAILED"
                stats["error"] = (f"codes failed: {stats['codes_failed']}; "
                                  f"{stats['error'] or ''}")[:1000]
            try:
                with self.engine.begin() as conn:
                    finish_batch(conn, batch["BATCH_ID"], stats["status"], stats["error"])
            except Exception:  # noqa: BLE001
                log.exception("finish failed for batch %s", batch["BATCH_ID"])
                stats["status"] = "FAILED"
                stats["error"] = stats["error"] or f"finish failed: {batch['BATCH_ID']}"
        return stats

    def _run_code(self, code: str, start: dt.date, end: dt.date, stats: dict) -> None:
        """单基金 FSRQ 降序翻页。首页失败即该基金失败(异常上抛)。
        停页条件(先到先停): 页全旧于 start(水位线; 页1 命中同样止) /
        页2+ 空页(陈旧 TotalCount 信号, div 空页止年同款护栏)。"""
        pull = dt.date.today()
        params = build_lsjz_params(code, 1)
        res = self.client.get(LSJZ_PATH, params, headers={"Referer": lsjz_referer(code)})
        parsed = parse_lsjz_body(res.content)
        total = parsed["total"]
        total_pages = -(-total // LSJZ_PAGE_SIZE) if total else 0
        stop, _ = self._commit_code_page(code, 1, params, res, parsed["rows"], start,
                                         end, pull, stats)
        if total_pages <= 1 or stop:
            return
        for page_no in range(2, total_pages + 1):
            params = build_lsjz_params(code, page_no)
            res = self.client.get(LSJZ_PATH, params,
                                  headers={"Referer": lsjz_referer(code)})
            parsed = parse_lsjz_body(res.content)
            stop, n_rows = self._commit_code_page(code, page_no, params, res,
                                                  parsed["rows"], start, end, pull,
                                                  stats)
            if stop:
                break
            if not n_rows:
                log.warning("nav_history %s page %d empty — stop (stale TotalCount?)",
                            code, page_no)
                break

    def _commit_code_page(self, code, page_no, params, res, src_rows, start, end,
                          pull, stats) -> tuple[bool, int]:
        """单页事务: raw 归档+目录登记 + 行 ODKU + 游标簿记(原子)。
        返回 (stop, 映射行数); stop=True=页全旧于 start(FSRQ 降序 → 后页必更旧)。
        行数按映射行计(含窗外行)——空页判据是"源端无行", 窗外行不得误判为空页
        提前终止(复审回归修复 2026-12-20)。"""
        rows = [m for m in (map_lsjz_row(code, r, pull) for r in src_rows) if m]
        stop = bool(rows) and all(r["VAL_DATE"] < start for r in rows)
        window_rows = [r for r in rows if start <= r["VAL_DATE"] <= end]
        with self.engine.begin() as conn:
            register_page(conn, self.store, self.batch_id, DOMAIN, LSJZ_PATH,
                          params, res, data_date=None,
                          relkey=f"nav_history/{code}/p{page_no:03d}.json")
            insert_rows(conn, t_em_fund_nav, window_rows, LSJZ_UPDATES)
            update_batch_cursor(conn, self.batch_id, {"code": code, "page": page_no},
                                stats["rows"] + len(window_rows), stats["requests"] + 1)
        stats["rows"] += len(window_rows)
        stats["requests"] += 1
        log.info("nav_history %s page %d rows=%d (window %d)", code, page_no,
                 len(rows), len(window_rows))
        return stop, len(rows)


def em_nav_history(engine, client, store, settings, codes: list[str],
                   start_date: str, end_date: str | None = None) -> dict:
    """CLI 薄封装: 按基金代码列表+起止日期拉历史净值入 em_fund_nav。
    成本参考: 20 行/页(服务端钳), 单基金一年 ≈13 页 ≈80s(限流 4.5~7.5s/页)。"""
    return EmNavHistoryPipeline(engine, client, store, settings).run(
        codes, start_date, end_date)
