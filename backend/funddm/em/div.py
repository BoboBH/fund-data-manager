"""天天基金网分红 pipeline(EmDivPipeline) → em_fund_div。

接口 funddataIndex_Interface.aspx?dt=8(基金分红; 拆分 dt=9 不在本表范围),
固定 100 行/页(页宽参数实测不生效), rank=FSRQ 除息日降序 + year 过滤
(2026 年实证 67 页)。增量: 当年翻页, 页内全部 EX_DATE < 水位线(今日-lookback)
即停(源按除息日降序, 后续页必更旧); 回补: lookback=0 无水位线翻到页尾。
页级独立事务(raw+ODKU), 年首页1失败记账转下一年, 年内毒页记账即止转下一年
(源按除息日降序, 毒页后续页无增量价值, 不空烧限流请求)。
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
        self._last_rows: list = []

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
            rows = self._last_rows
            if (watermark and rows
                    and all(r["EX_DATE"] < watermark for r in rows)):
                log.info("div year %d page1 fully older than watermark %s — stop",
                         year, watermark)
                return
        except Exception as e:  # noqa: BLE001
            stats["pages_failed"].append(f"{year}/p1")
            stats["error"] = stats["error"] or f"year {year} page1: {e}"[:500]
            log.exception("div year %d page1 failed", year)
            return
        for page_no in range(2, total_pages + 1):
            try:
                params = build_div_params(page_no, year)
                res = self.client.get(DIV_PATH, params)
                parsed = parse_div_body(res.content)
                self._commit_page(year, page_no, params, res, parsed["rows"], stats)
            except Exception:  # noqa: BLE001 — 毒页记账即止(后续页不再尝试)
                stats["pages_failed"].append(f"{year}/p{page_no}")
                log.exception("div year %d page %d failed", year, page_no)
                break
            rows = self._last_rows
            if (watermark and rows
                    and all(r["EX_DATE"] < watermark for r in rows)):
                log.info("year %d page %d fully older than watermark %s — stop",
                         year, page_no, watermark)
                break
            if not rows:
                log.warning("div year %d page %d empty — stop year (pageinfo scalar "
                            "likely overstates pages)", year, page_no)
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
        log.info("div year %d page %d rows=%d", year, page_no, len(rows))


def em_div_daily(engine, client, store, settings, lookback_days: int = 10) -> dict:
    """CLI 薄封装: 当年分红增量(除息日降序翻页至 today-lookback 水位线)。

    跨年盲区: 仅拉当年——12月底漏跑而1月初未补的去年事件需手动 backfill 旧年份。
    """
    year = dt.date.today().year
    return EmDivPipeline(engine, client, store, settings).run(
        [year], lookback_days=lookback_days)


def em_div_backfill(engine, client, store, settings, years: list[int]) -> dict:
    """CLI 薄封装: 指定年份全量回补(无水位线翻到页尾; 2026 约 67 页 7 分钟)。"""
    return EmDivPipeline(engine, client, store, settings).run(
        list(years), lookback_days=0)
