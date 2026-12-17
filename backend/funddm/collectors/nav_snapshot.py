"""每日净值快照采集。domain=nav_snapshot。

- snapshot 模式: 单日全量(publicDailyReportData), 入口 run_with_date(date)。
- catchup 模式: 区间补漏(getPublicFundJZInfoMore, 按 startDate/endDate 过滤)。

落地链路: raw-first 落盘(基类) → registry/info 骨架(首见去重) → eid_fund_nav 份额行
(唯一键 EID_FUND_ID+CLASS_CODE+VALUATION_DATE, ODKU 幂等重放)。
"""
from __future__ import annotations
import logging

from funddm.collectors.base import PagedCollector
from funddm.db.dao import insert_rows
from funddm.db.models import t_fund_nav, t_fund_info, t_fund_registry
from funddm.eid.endpoints import ENDPOINTS, build_ao
from funddm.eid.parsers import nav_rows_to_db, parse_nav_page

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
        # 空页止损: rows 为空时不得再以原 start 造游标(200+空页+total 未变是
        # 服务端常见异常形状, 旧逻辑 start+0<total → 同游标死循环)
        nxt = {"start": start + len(rows)} if rows and start + len(rows) < total else None
        if not rows and start < total:
            log.warning("empty page at start=%s but total=%s — stopping batch early", start, total)
        return payload, nxt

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
