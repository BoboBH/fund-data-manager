"""每日净值快照采集。domain=nav_snapshot。

- snapshot 模式: 单日全量(publicDailyReportData), 入口 run_with_date(date)。
  ★ 日常 NAV 主路径: 全市场单日 ~3.6 万行(~122 页), T+1 拉取即得全量。
- catchup 模式: 区间补漏(getPublicFundJZInfoMore, 按 startDate/endDate 过滤)。
  ★★ 2026-12-20 端点行为实证(重要):
  · 多日窗口: iTotalDisplayRecords 严重缩水(7 日窗报 ~7,200 vs 实际 ~14 万;
    周切片历史走查的"2025-01 边界"即假边界) → 数据残缺, 禁止直接用多日窗口;
  · 单日窗口(start==end): 完全正常(total 准 + 300 行/页, ~3.7 万行/126 页/日)
    —— 日常 NAV 主路径, CLI nav-catchup 已改为内部按单日循环;
  · nav_daily(publicDailyReportData): 页宽被钳 20 行/页(300/20/mDataProp 变体
    均无效), 1,890 页/日不可用 → NAV 场景弃用; 其 registry/info 副作用仍被
    bootstrap-funds 用于宇宙引导。

落地链路: raw-first 落盘(基类) → registry/info 骨架(首见去重) → eid_fund_nav 份额行
(唯一键 EID_FUND_ID+CLASS_CODE+VALUATION_DATE, ODKU 幂等重放)。
注意: fund_info 仅更新 SHORT_NAME 列、registry 不更新 TRACK_FLAG —— 快照重放
不会覆盖 INFO_STATUS/富集列(费率/基准等由 gaiyao/backfill 流程专管)。
"""
from __future__ import annotations
import logging
import time

from funddm.collectors.base import PagedCollector
from funddm.db.dao import insert_rows
from funddm.db.models import t_fund_nav, t_fund_info, t_fund_registry
from funddm.eid.endpoints import ENDPOINTS, build_ao
from funddm.eid.parsers import nav_rows_to_db, parse_nav_page

EMPTY_PAGE_RETRIES = 2   # 空页重试: 重建窗口/瞬时形状下页空但 total 未变, 限速重试后仍空才止损
RETRY_SLEEP_S = 3.0      # 重试间隔秒(限流节奏内)

log = logging.getLogger("funddm.nav_snapshot")


class NavSnapshotCollector(PagedCollector):
    """domain=nav_snapshot。mode: snapshot(单日,publicDailyReportData) / catchup(区间,nav_more)。

    DATA_DATE 语义: 窗口标签日(快照=估值日,补漏=窗口末日), 非行级日期;
    行级日期以 raw 内 VALUATION_DATE 为准 — 下游 ETL 勿按 DATA_DATE 过滤行。
    """
    domain = "nav_snapshot"
    endpoint = ENDPOINTS["nav_daily"]

    def __init__(self, *a, mode: str = "snapshot", date: str = "",
                 start_date: str = "", end_date: str = "", **kw):
        super().__init__(*a, **kw)
        self.mode, self.date, self.start_date, self.end_date = mode, date, start_date, end_date
        if mode == "catchup" and start_date and end_date and start_date != end_date:
            # 2026-12-20 实证: 多日窗口端点 total 严重缩水 → 提前收尾数据残缺。
            # 不硬禁(单日窄窗追迟到行仍有效), 但必须在日志留下使用信号。
            log.warning("catchup 多日窗口(%s~%s)端点 total 实证缩水, 行数水位核验后才能 "
                        "视为完整 — 全量补漏请改用 snapshot 模式逐日拉取",
                        start_date, end_date)
        # relkey 目录: snapshot=单日 date; catchup=start__end 窗口目录 —— 窗口末日==快照日
        # 时二者同名会互相覆盖页面文件(回归: 2026-12-17 当天补漏页覆盖快照页), 故分离。
        self.relkey_date = (date if mode == "snapshot"
                            else f"{start_date}__{end_date}") or "unknown"
        # 端点随模式: 登记 ENDPOINT/URL 与退避门控都按实际请求的端点簿记
        self.endpoint = ENDPOINTS["nav_more"] if mode == "catchup" else ENDPOINTS["nav_daily"]

    def scope(self):
        return ({"mode": "snapshot", "date": self.date} if self.mode == "snapshot"
                else {"mode": "catchup", "start": self.start_date, "end": self.end_date})

    def data_date(self, payload, cursor):
        return self.date or self.end_date or None

    # 净值端点列序: 4×fund1 + valuationDate。缺 mDataProp 时服务端把 iDisplayLength
    # 钳制回 ~20 行/页(2026-12-17 实证: 带 mDataProp + length=300 → 300 行/页)。
    MDATA_PROPS = ["fund1", "fund1", "fund1", "fund1", "valuationDate"]
    last_total = 0           # 源端声明的当日总行数(对账锚, fetch_page 每次刷新)

    def fetch_page(self, cursor: dict | None):
        start = (cursor or {}).get("start", 0)
        if self.mode == "snapshot":
            extra, url = {}, ENDPOINTS["nav_daily"]
        else:
            extra = {"fundType": "", "fundCompanyShortName": "", "fundCode": "", "fundName": "",
                     "startDate": self.start_date, "endDate": self.end_date}
            url = ENDPOINTS["nav_more"]
        params = build_ao(extra, start=start, length=self.settings.page_size_nav, icolumns=5,
                          mdata_props=self.MDATA_PROPS)
        self._last_params = params  # 契约: 供基类登记 PARAM_JSON/PARAM_SHA256
        payload = self.client.get_json(url, params)
        total, rows = parse_nav_page(payload)
        self.last_total = total
        # 空页限速重试: total 未覆盖完但页空 — 重建窗口/瞬时形状(2026-12-22 实证
        # 12-21 白天爬取中途页空早停, 只拿 47%)。重试 2 次仍空才止损。
        retries = 0
        while not rows and start < total and retries < EMPTY_PAGE_RETRIES:
            retries += 1
            time.sleep(RETRY_SLEEP_S)
            log.warning("empty page at start=%s (total=%s) — retry %d/%d",
                        start, total, retries, EMPTY_PAGE_RETRIES)
            payload = self.client.get_json(url, params)
            total, rows = parse_nav_page(payload)
            self.last_total = total
        # 止损: rows 为空时不得再以原 start 造游标(200+空页+total 未变是
        # 服务端常见异常形状, 旧逻辑 start+0<total → 同游标死循环)
        nxt = {"start": start + len(rows)} if rows and start + len(rows) < total else None
        if not rows and start < total:
            log.warning("empty page at start=%s but total=%s after %d retries — "
                        "stopping batch early (residual covered by reconcile pass)",
                        start, total, EMPTY_PAGE_RETRIES)
        return payload, nxt

    def run_reconciled(self, max_passes: int = 3) -> dict:
        """run() + 对账重扫: 抓取行数 < 源 total 98% 时整遍重扫(最多 max_passes 遍)。

        ODKU 幂等——重扫只补缺不重复; 每遍内空页仍走 fetch_page 限速重试。
        重建窗口早停/瞬时空页造成的缺口由此收敛——确保源端有啥就能拿回啥。"""
        stats = self.run()
        for attempt in range(2, max_passes + 1):
            total = getattr(self, "last_total", 0) or 0
            rows = stats.get("rows", 0) or 0
            if not total or rows >= total * 0.98:
                break
            log.warning("reconcile pass %d: rows=%d < total=%d — re-crawling",
                        attempt, rows, total)
            stats = self.run()
        stats["source_total"] = getattr(self, "last_total", 0)
        return stats

    def handle_page(self, payload: dict, page_meta: dict):
        total, rows = parse_nav_page(payload)
        nav, funds, registry = nav_rows_to_db(rows, source_batch_id=self.batch_id,
                                              fetch_id=page_meta["fetch_id"])
        skipped = len(rows) - len(nav)
        if skipped:
            log.info("page start=%s skipped %d malformed rows (missing fid/code/valuationDate)",
                     (page_meta.get("cursor") or {}).get("start", 0), skipped)
        with self.engine.begin() as c:
            insert_rows(c, t_fund_registry, registry, ["FUND_NAME"])  # TRACK_FLAG 不覆盖: 人工置 0 不得被采集重置
            insert_rows(c, t_fund_info, funds, ["SHORT_NAME"])
            insert_rows(c, t_fund_nav, nav,
                        ["SHARE_NAV", "TOTAL_NAV", "ASSET_NAV", "GAIN_PER", "GAIN_PER_WAN",
                         "SEVEN_DAY_YIELD", "UPLOAD_DATE", "FETCH_ID"])

    def run_with_date(self, date: str) -> dict:
        """快照入口：date=估值日。"""
        self.date = date
        self.relkey_date = date
        return self.run()

    def relkey(self, payload: dict, cursor: dict) -> str:
        return f"{self.relkey_date}/page_{(cursor or {}).get('start', 0):06d}.json"
