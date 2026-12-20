"""天天基金网全市场净值快照 pipeline(EmNavPipeline) → em_fund_nav。

列表接口 Fund_JJJZ_Data.aspx?t=1&lx=0 只给"当前快照"(全市场 ~2.6 万行,
页宽 500 实证可用 = 53 页), 历史靠每日跑自然累积(惯例 T+1 晚间跑)。
2026-12-20 设计补录: 每次拉取落 showday 两个净值日——当日主行 + 前日行
(仅 UNIT/ACC 数值, 受限 ODKU 列集), 列转行物化多一日历史。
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
            prev_date = parse_date(showday[1])  # 前日净值日(列转行物化用; 可 None)
            total_pages = parsed["pages"]
            # 标量守恒护栏: pages 应等于 ceil(record/PAGE_WIDTH)(±1 容忍边界),
            # 防源端 pages 标量损坏时按狂大页数空翻
            expected = -(-parsed["record"] // PAGE_WIDTH)
            if total_pages not in (expected, expected + 1):
                raise ValueError(
                    f"nav pages scalar inconsistent: pages={total_pages}, "
                    f"record={parsed['record']}, width={PAGE_WIDTH}")
            self._commit_page(1, params, res, parsed["rows"], showday, pull, val_date,
                              prev_date, stats)
            consec_fail = 0
            for page_no in range(2, total_pages + 1):
                try:
                    params = build_nav_params(page_no, PAGE_WIDTH)
                    res = self.client.get(NAV_PATH, params)
                    parsed = parse_nav_body(res.content)
                    self._commit_page(page_no, params, res, parsed["rows"], showday,
                                      pull, val_date, prev_date, stats)
                    consec_fail = 0
                except Exception:  # noqa: BLE001 — 页级隔离, 毒页记账后继续
                    stats["pages_failed"].append(page_no)
                    consec_fail += 1
                    log.exception("nav page %d failed", page_no)
                    if consec_fail >= 3:
                        log.warning("nav %d consecutive page failures — abort remaining pages",
                                    consec_fail)
                        break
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
                     prev_date, stats) -> None:
        """单页事务: raw 归档+目录登记 + 行 ODKU(当日主行+前日行) + 游标簿记(原子)。"""
        rows = [map_nav_row(r, showday, pull) for r in src_rows]
        with self.engine.begin() as conn:
            register_page(conn, self.store, self.batch_id, DOMAIN, NAV_PATH, params,
                          res, data_date=val_date,
                          relkey=f"nav/{pull.isoformat()}/p{page_no:03d}.txt")
            insert_rows(conn, t_em_fund_nav, rows, NAV_UPDATES)
            # 前日列转行(设计补录 2026-12-20): 每次拉取落 2 个净值日。前日行用
            # 受限 ODKU 列集(仅 UNIT/ACC/FUND_NAME)——不得触碰既有行的 PRE_*/状态列,
            # 否则次日 prev 发射会清掉主行的前日数据; 状态列源站无前日口径, 恒 NULL。
            if prev_date is not None:
                prev_rows = [
                    {"FUND_CODE": r["FUND_CODE"], "FUND_NAME": r["FUND_NAME"],
                     "UNIT_NAV": r["PRE_UNIT_NAV"], "ACC_NAV": r["PRE_ACC_NAV"],
                     "PRE_UNIT_NAV": None, "PRE_ACC_NAV": None,
                     "SUBS_STATUS": None, "REDEEM_STATUS": None,
                     "VAL_DATE": prev_date, "PULL_DATE": pull}
                    for r in rows if r["PRE_UNIT_NAV"] is not None]
                insert_rows(conn, t_em_fund_nav, prev_rows,
                            ["FUND_NAME", "UNIT_NAV", "ACC_NAV"])
            update_batch_cursor(conn, self.batch_id, {"page": page_no},
                                stats["rows"] + len(rows), stats["requests"] + 1)
        stats["rows"] += len(rows)
        stats["requests"] += 1
        log.info("nav page %d rows=%d (val_date=%s)", page_no, len(rows), val_date)


def em_nav_daily(engine, client, store, settings, pull_date: str | None = None) -> dict:
    """CLI 薄封装: 全市场净值快照(pull_date 缺省今日; 惯例 T+1 晚间跑)。"""
    return EmNavPipeline(engine, client, store, settings).run(pull_date=pull_date)
