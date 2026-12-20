"""天天基金网按基金历史分红 pipeline(EmDivHistoryPipeline) → em_fund_div。

源: fundf10.eastmoney.com/fhsp_<码>.html 静态服务端渲染页(2026-12-20 实证:
单请求全史无分页, 与 dt=8 全市场口径对照一致; 金额为 每10份派现金X元 →
每份=X/10)。已排除死路: F10DataApi.aspx 弃用空返回; lsjz FHFCZ 标记不全
(000032 四笔仅标一笔); api.fund.eastmoney.com/f10/FHSPList 路由不存在。
窗口 [--start,--end](end 缺省今日)按 EX_DATE 客户端过滤。无分红基金渲染
'暂无分红信息!' → 0 行 DONE。ODKU 更新列含 FUND_NAME(源 title 提供)。
拆分信息表(fhxq, dt=9 语义)明确不入本表。限流由 EmClient 统一执行(项目规则)。
"""
from __future__ import annotations

import datetime as dt
import logging
import re
from decimal import Decimal, InvalidOperation

from funddm.db.dao import (finish_batch, get_or_create_batch, insert_rows,
                           is_backed_off, update_batch_cursor)
from funddm.db.models import t_em_fund_div
from funddm.em.parsers import decode_body, parse_date
from funddm.em.rawreg import register_page

log = logging.getLogger("funddm.em.div_history")

DOMAIN = "eastmoney"                   # RAW 归档域 + 目录 DOMAIN(与 nav/div 一致)
BATCH_DOMAIN = "em_div_history"        # 批次域; BATCH_ID=日期_域_序号(VARCHAR32) → 域名须短
API_BASE = "https://fundf10.eastmoney.com"
DIV_HISTORY_UPDATES = ["FUND_NAME", "RECORD_DATE", "PAY_DATE", "PER_UNIT_DIV",
                       "SOURCE_YEAR"]
_TITLE_RE = re.compile(r"<title>([^<(]+)\((\w+)\)基金分红送配")
_PER10_RE = re.compile(r"每10份派现金([0-9.]+)元")


def fhsp_path(code: str) -> str:
    return f"/fhsp_{code}.html"


def parse_div_history_html(content: bytes) -> dict:
    """fhsp 静态页 → {fund_name, rows}。rows: [{RECORD_DATE, EX_DATE,
    PER_UNIT_DIV, PAY_DATE}](每份口径)。无分红页 rows=[]。除息日坏格式 →
    ValueError(fail-loud); 派现文本解析失败 → 该行跳过并计数。"""
    text = decode_body(content)
    m = _TITLE_RE.search(text)
    if not m:
        # 静默 None 会经 ODKU 把既有行 FUND_NAME 反复刷回 NULL(与金额列同类缺陷), 炸页
        raise ValueError("fhsp title unparseable (layout change?)")
    fund_name = m.group(1).strip()
    i = text.find("comm cfxq")
    if i < 0:
        raise ValueError("fhsp body missing cfxq table (layout change?)")
    j = text.find("</table>", i)
    if j < 0:
        raise ValueError("fhsp cfxq table unterminated")
    seg = text[i:j]
    rows = []
    skipped = 0
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", seg, re.S):
        cells = [re.sub(r"<[^>]+>", "", c).strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if not cells or "暂无" in cells[0]:
            continue
        if len(cells) < 5:
            raise ValueError(f"fhsp row narrow (<5 cells): {cells!r}")
        ex = parse_date(cells[2])
        if ex is None:
            raise ValueError(f"fhsp row blank EX_DATE: {cells!r}")
        m10 = _PER10_RE.search(cells[3])
        if not m10:
            # 金额文本不可解析(如 '--')→ 整行跳过: 否则落库成 NULL 金额 UK 行,
            # 且 ODKU 重跑会把既有行的 PER_UNIT_DIV 反复刷回 NULL(规格审查修复)
            skipped += 1
            continue
        try:
            per_unit = Decimal(m10.group(1)) / 10
        except InvalidOperation:
            skipped += 1
            continue
        rows.append({"RECORD_DATE": parse_date(cells[1]),
                     "EX_DATE": ex,
                     "PER_UNIT_DIV": per_unit,
                     "PAY_DATE": parse_date(cells[4])})
    if skipped:
        log.warning("fhsp %s rows skipped (amount text unparsed): %d",
                    fund_name, skipped)
    return {"fund_name": fund_name, "rows": rows}


class EmDivHistoryPipeline:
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
            if is_backed_off(self.engine, DOMAIN, "/fhsp"):
                log.warning("eastmoney fhsp endpoint in backoff window, skip")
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
                    log.exception("div_history code %s failed", code)
        except Exception as e:  # noqa: BLE001 — 整批收口(簿记失败等)
            stats["status"] = "FAILED"
            stats["error"] = str(e)[:1000]
            log.exception("em div history batch failed")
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
        """单基金: 一请求取全史 → EX_DATE 窗口过滤 → ODKU。失败上抛。
        单基金事务: raw 归档+目录登记 + 行 ODKU + 游标簿记(原子)。"""
        path = fhsp_path(code)
        res = self.client.get(path, health_endpoint="/fhsp")
        parsed = parse_div_history_html(res.content)
        rows = []
        for r in parsed["rows"]:
            if start <= r["EX_DATE"] <= end:
                rows.append({"FUND_CODE": code, "FUND_NAME": parsed["fund_name"],
                             "SOURCE_YEAR": r["EX_DATE"].year, **r})
        with self.engine.begin() as conn:
            # params 传 {}: fhsp 无查询串, 空参 dict 序列化稳定 → PARAM_SHA256 幂等
            register_page(conn, self.store, self.batch_id, DOMAIN, path, {}, res,
                          data_date=None,
                          relkey=f"div_history/{code}.html")
            insert_rows(conn, t_em_fund_div, rows, DIV_HISTORY_UPDATES)
            update_batch_cursor(conn, self.batch_id, {"code": code},
                                stats["rows"] + len(rows), stats["requests"] + 1)
        stats["rows"] += len(rows)
        stats["requests"] += 1
        log.info("div_history %s rows=%d (window %d)", code,
                 len(parsed["rows"]), len(rows))


def em_div_history(engine, client, store, settings, codes: list[str],
                   start_date: str, end_date: str | None = None) -> dict:
    """CLI 薄封装: 按基金代码列表+起止日期拉历史分红入 em_fund_div。
    成本: 1 请求/基金(fhsp 静态全史), 极廉价; 注意客户端须以 base_url=API_BASE
    (fundf10.eastmoney.com) 构建——与默认 em 客户端不同源。"""
    return EmDivHistoryPipeline(engine, client, store, settings).run(
        codes, start_date, end_date)
