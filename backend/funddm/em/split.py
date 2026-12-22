"""天天基金网拆分/份额折算 pipeline(EmSplitPipeline) → em_fund_split。

接口 funddataIndex_Interface.aspx?dt=9(拆分信息; 分红 dt=8 在 em_fund_div,
两接口语义互斥独立成表), 固定 100 行/页(页宽参数实测不生效), rank=FSRQ
拆分日降序 + year 过滤(2026 年实证 1 页, 全量约 43 页)。增量: 当年翻页,
页内全部 SPLIT_DATE < 水位线(今日-lookback)即停(源按拆分日降序, 后续页必
更旧); 回补: lookback=0 无水位线翻到页尾。页级独立事务(raw+ODKU), 年首页1
失败记账转下一年, 年内毒页记账即止转下一年(源按拆分日降序, 毒页后续页无
增量价值, 不空烧限流请求)。重跑 ODKU 幂等(UK FUND_CODE+SPLIT_DATE+
SPLIT_TYPE)。限流由 EmClient 统一执行(项目规则)。
"""
from __future__ import annotations

import datetime as dt
import logging

from funddm.db.dao import (finish_batch, get_or_create_batch, insert_rows,
                           is_backed_off, update_batch_cursor)
from funddm.db.models import t_em_fund_split
from funddm.em.client import build_split_params
from funddm.em.parsers import map_split_row, parse_split_body
from funddm.em.rawreg import register_page

log = logging.getLogger("funddm.em.split")

DOMAIN = "eastmoney"
BATCH_DOMAIN = "em_split_pipeline"
SPLIT_PATH = "/Data/funddataIndex_Interface.aspx"
SPLIT_UPDATES = ["FUND_NAME", "SPLIT_TYPE", "SPLIT_RATIO", "EXTRA_TEXT", "SOURCE_YEAR"]


class EmSplitPipeline:
    def __init__(self, engine, client, store, settings):
        self.engine, self.client, self.store, self.settings = engine, client, store, settings
        self.batch_id: str | None = None
        self._last_rows: list = []

    def run(self, years: list[int], lookback_days: int = 0) -> dict:
        stats = {"requests": 0, "rows": 0, "pages_failed": [], "status": "DONE",
                 "error": None}
        batch = None
        try:
            if is_backed_off(self.engine, DOMAIN, SPLIT_PATH):
                log.warning("eastmoney split endpoint in backoff window, skip")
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
            log.exception("em split batch failed")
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
            params = build_split_params(1, year)
            res = self.client.get(SPLIT_PATH, params)
            parsed = parse_split_body(res.content)
            total_pages = parsed["total_pages"]
            self._commit_page(year, 1, params, res, parsed["rows"], stats)
            rows = self._last_rows
            if (watermark and rows
                    and all(r["SPLIT_DATE"] < watermark for r in rows)):
                log.info("split year %d page1 fully older than watermark %s — stop",
                         year, watermark)
                return
        except Exception as e:  # noqa: BLE001
            stats["pages_failed"].append(f"{year}/p1")
            stats["error"] = stats["error"] or f"year {year} page1: {e}"[:500]
            log.exception("split year %d page1 failed", year)
            return
        for page_no in range(2, total_pages + 1):
            try:
                params = build_split_params(page_no, year)
                res = self.client.get(SPLIT_PATH, params)
                parsed = parse_split_body(res.content)
                self._commit_page(year, page_no, params, res, parsed["rows"], stats)
            except Exception:  # noqa: BLE001 — 毒页记账即止(后续页不再尝试)
                stats["pages_failed"].append(f"{year}/p{page_no}")
                log.exception("split year %d page %d failed", year, page_no)
                break
            rows = self._last_rows
            if (watermark and rows
                    and all(r["SPLIT_DATE"] < watermark for r in rows)):
                log.info("year %d page %d fully older than watermark %s — stop",
                         year, page_no, watermark)
                break
            if not rows:
                log.warning("split year %d page %d empty — stop year (pageinfo scalar "
                            "likely overstates pages)", year, page_no)
                break

    def _commit_page(self, year, page_no, params, res, src_rows, stats) -> None:
        """单页事务: raw 归档+目录登记 + 行 ODKU + 游标簿记(原子)。"""
        rows = [map_split_row(r, year) for r in src_rows]
        with self.engine.begin() as conn:
            register_page(conn, self.store, self.batch_id, DOMAIN, SPLIT_PATH, params,
                          res, data_date=None,
                          relkey=f"split/{year}/p{page_no:03d}.txt")
            insert_rows(conn, t_em_fund_split, rows, SPLIT_UPDATES)
            update_batch_cursor(conn, self.batch_id, {"year": year, "page": page_no},
                                stats["rows"] + len(rows), stats["requests"] + 1)
        stats["rows"] += len(rows)
        stats["requests"] += 1
        self._last_rows = rows  # 供水位线判定(页事务成功提交后)
        log.info("split year %d page %d rows=%d", year, page_no, len(rows))


def em_split_daily(engine, client, store, settings, lookback_days: int = 10) -> dict:
    """CLI 薄封装: 当年拆分/折算增量(拆分日降序翻页至 today-lookback 水位线)。

    未来除权事件(拆分日在未来)排源序最前, lookback=10 即覆盖 T±7 窗口。
    跨年盲区: 仅拉当年——12月底漏跑而1月初未补的去年事件需手动 backfill 旧年份。
    """
    year = dt.date.today().year
    return EmSplitPipeline(engine, client, store, settings).run(
        [year], lookback_days=lookback_days)


def em_split_backfill(engine, client, store, settings, years: list[int]) -> dict:
    """CLI 薄封装: 指定年份全量回补(无水位线翻到页尾)。"""
    return EmSplitPipeline(engine, client, store, settings).run(
        list(years), lookback_days=0)


def em_split_backfill_all(engine, client, store, settings,
                          max_pages: int | None = None) -> dict:
    """全量回补(权威模式): 无 year 过滤, 源端完整视图单遍爬取(2026-12-22 对账
    实证: 按年爬取的 year 过滤与拆分日不完全对齐, 缺 96 行分级基金折算/分拆;
    无 year 视图 43 页 4234 唯一键为准)。SOURCE_YEAR 从拆分日年份推导留痕。
    空页止损(页序尾空即收); ODKU 幂等, 与按年回补/每日增量互不覆盖(UK 相同)。"""
    stats = {"requests": 0, "rows": 0, "pages_failed": [], "status": "DONE",
             "error": None}
    batch_id = None
    try:
        if is_backed_off(engine, DOMAIN, SPLIT_PATH):
            log.warning("eastmoney split endpoint in backoff window, skip")
            stats["status"] = "SKIPPED_BACKOFF"
            return stats
        with engine.begin() as conn:
            batch = get_or_create_batch(conn, BATCH_DOMAIN, {"mode": "all"})
            batch_id = batch["BATCH_ID"]
        page, total_pages = 1, None
        while (total_pages is None or page <= total_pages) and (
                max_pages is None or page <= max_pages):
            params = build_split_params(page)  # year='' → 完整视图
            res = client.get(SPLIT_PATH, params)
            r = parse_split_body(res.content)
            total_pages = r["total_pages"]
            rows = [map_split_row(row, None) for row in r["rows"]]
            for m in rows:
                if m.get("SPLIT_DATE"):
                    m["SOURCE_YEAR"] = m["SPLIT_DATE"].year
            with engine.begin() as conn:
                register_page(conn, store, batch_id, DOMAIN, SPLIT_PATH, params,
                              res, data_date=None,
                              relkey=f"split/all/p{page:03d}.txt")
                insert_rows(conn, t_em_fund_split, rows, SPLIT_UPDATES)
                update_batch_cursor(conn, batch_id, {"page": page},
                                    stats["rows"] + len(rows), stats["requests"] + 1)
            stats["rows"] += len(rows)
            stats["requests"] += 1
            log.info("split all page %d/%d rows=%d", page, total_pages, len(rows))
            if not rows:
                log.warning("split all page %d empty — stop (pageinfo likely overstates)", page)
                break
            page += 1
    except Exception as e:  # noqa: BLE001
        stats["status"] = "FAILED"
        stats["error"] = str(e)[:1000]
        log.exception("em split all failed")
    if batch_id is not None:
        if stats["pages_failed"]:
            stats["status"] = "FAILED"
            stats["error"] = stats["error"] or f"pages failed: {stats['pages_failed']}"
        try:
            with engine.begin() as conn:
                finish_batch(conn, batch_id, stats["status"], stats["error"])
        except Exception:  # noqa: BLE001
            log.exception("finish failed for batch %s", batch_id)
    return stats
