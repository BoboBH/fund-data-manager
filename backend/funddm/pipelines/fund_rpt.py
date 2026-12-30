"""EID 季报/年报解析 pipeline(EidFundRptPipeline, 2026-12-22)。

扫描 eid_bulletin 定期报告公告(FB030020/FB030030 季报族, 可扩 HY/FY 码; 可
fund_codes 定向)→ XBRL 优先(advanced_search_xbrl 回填 XBRL_INSTANCE_ID →
instance_html_view 结构化实例页直读, 零 PDF 下载)→ 解析落地 eid_fund_rpt_*
五表(statement/metric/holding/alloc/perf, BULLETIN_ID 先删后插)→ 台账 DONE。
无 XBRL 实例的公告: 台账 DONE + noevent 留痕(不下载 PDF, 用户指定避免)。

落地表(backend/sql/eid_fund_rpt_*.sql, 【EID数据源表】)与解析器
funddm/eid/fund_rpt_xbrl.parse_instance 见各文件设计说明。
台账: PROCESS_TYPE='fund_rpt_parse', TARGET_ID=公告明细 id。
"""
from __future__ import annotations

import logging
import time

import sqlalchemy as sa

import json

from funddm.collectors.xbrl_ids import _COLS, _XBRL_SEARCH
from funddm.eid.endpoints import ENDPOINTS, build_ao
from funddm.eid.fund_rpt_xbrl import parse_instance
from funddm.pipelines.document_base import DocumentPipeline

log = logging.getLogger("funddm.pipelines.fund_rpt")

PROCESS_TYPE = "fund_rpt_parse"
DOMAIN = "xbrl_instance"                    # 与 manager/dividend XBRL 归档同域
BATCH_DOMAIN = "fund_rpt_pipeline"
REPORT_CODES = ("FB030010", "FB030020", "FB030030", "FB030040",
                "FB020010", "FB010010")
# 季报四码(XBRL 实证 2026-12-22): FB030010=Q1(1560)/FB030020=Q2(15054)/
# FB030030=Q3(17801)/FB030040=Q4(2520), 报告类型由标题"第X季度"映射;
# 中报/年报(XBRL 下拉实证): FB020010=中期报告(110022 实例 1 份实证)/
# FB010010=年度报告(110022 探测 0, 年报 XBRL 报送滞后待观察)

INS_STATEMENT = sa.text(
    "INSERT INTO eid_fund_rpt_statement "
    "(BULLETIN_ID, EID_FUND_ID, RPT_TYPE, PERIOD_START, PERIOD_END, "
    "ANNOUNCE_DATE, TITLE, SRC_PDF_RAW_PATH) "
    "VALUES (:BULLETIN_ID, :EID_FUND_ID, :RPT_TYPE, :PERIOD_START, :PERIOD_END, "
    ":ANNOUNCE_DATE, :TITLE, :SRC_PDF_RAW_PATH)")
INS_METRIC = sa.text(
    "INSERT INTO eid_fund_rpt_metric (STATEMENT_ID, CLASS_CODE, FUND_CODE, "
    "PROFIT_REALIZED, PROFIT_PERIOD, AVG_PROFIT_PER_SHARE, TNA_CLASS, NAV_END, "
    "SHARES_BEGIN, SHARES_END, PURCH_SHARES, REDEM_SHARES, "
    "HOLDER_COUNT, INST_PCT, RETAIL_PCT, TA, TNA, "
    "MAT_MAX, MAT_MIN, MAT_END, SMD_MAX, SMD_MIN, SMD_END, "
    "DEV_HIGH, DEV_LOW, DEV_AVG, DEV_GT05_COUNT) VALUES (:STATEMENT_ID, "
    ":CLASS_CODE, :FUND_CODE, :PROFIT_REALIZED, :PROFIT_PERIOD, "
    ":AVG_PROFIT_PER_SHARE, :TNA_CLASS, :NAV_END, :SHARES_BEGIN, :SHARES_END, "
    ":PURCH_SHARES, :REDEM_SHARES, :HOLDER_COUNT, :INST_PCT, :RETAIL_PCT, "
    ":TA, :TNA, :MAT_MAX, :MAT_MIN, :MAT_END, :SMD_MAX, :SMD_MIN, :SMD_END, "
    ":DEV_HIGH, :DEV_LOW, :DEV_AVG, :DEV_GT05_COUNT) "
    "ON DUPLICATE KEY UPDATE FUND_CODE=VALUES(FUND_CODE), "
    "PROFIT_REALIZED=VALUES(PROFIT_REALIZED), "
    "PROFIT_PERIOD=VALUES(PROFIT_PERIOD), "
    "AVG_PROFIT_PER_SHARE=VALUES(AVG_PROFIT_PER_SHARE), TNA_CLASS=VALUES(TNA_CLASS), "
    "NAV_END=VALUES(NAV_END), SHARES_BEGIN=VALUES(SHARES_BEGIN), "
    "SHARES_END=VALUES(SHARES_END), PURCH_SHARES=VALUES(PURCH_SHARES), "
    "REDEM_SHARES=VALUES(REDEM_SHARES), "
    "HOLDER_COUNT=VALUES(HOLDER_COUNT), INST_PCT=VALUES(INST_PCT), "
    "RETAIL_PCT=VALUES(RETAIL_PCT), TA=VALUES(TA), TNA=VALUES(TNA), "
    "MAT_MAX=VALUES(MAT_MAX), MAT_MIN=VALUES(MAT_MIN), MAT_END=VALUES(MAT_END), "
    "SMD_MAX=VALUES(SMD_MAX), SMD_MIN=VALUES(SMD_MIN), SMD_END=VALUES(SMD_END), "
    "DEV_HIGH=VALUES(DEV_HIGH), DEV_LOW=VALUES(DEV_LOW), DEV_AVG=VALUES(DEV_AVG), "
    "DEV_GT05_COUNT=VALUES(DEV_GT05_COUNT)")
INS_HOLDING = sa.text(
    "INSERT INTO eid_fund_rpt_holding (STATEMENT_ID, ASSET_TYPE, SYMBOL, NAME, "
    "`RANK`, QUANTITY, MKT_VALUE, PCT_TNA) VALUES (:STATEMENT_ID, :ASSET_TYPE, "
    ":SYMBOL, :NAME, :RANK, :QUANTITY, :MKT_VALUE, :PCT_TNA) "
    "ON DUPLICATE KEY UPDATE ASSET_TYPE=VALUES(ASSET_TYPE), NAME=VALUES(NAME), "
    "QUANTITY=VALUES(QUANTITY), MKT_VALUE=VALUES(MKT_VALUE), PCT_TNA=VALUES(PCT_TNA)")
INS_ALLOC = sa.text(
    "INSERT INTO eid_fund_rpt_alloc (STATEMENT_ID, ASSET_CLASS, ITEM_NAME, "
    "AMOUNT, PCT_ASSET, PCT_TNA) VALUES (:STATEMENT_ID, :ASSET_CLASS, "
    ":ITEM_NAME, :AMOUNT, :PCT_ASSET, :PCT_TNA) "
    "ON DUPLICATE KEY UPDATE AMOUNT=VALUES(AMOUNT), PCT_ASSET=VALUES(PCT_ASSET), "
    "PCT_TNA=VALUES(PCT_TNA)")
INS_PERF = sa.text(
    "INSERT INTO eid_fund_rpt_perf (STATEMENT_ID, CLASS_CODE, STAGE, NAV_RET, "
    "NAV_STD, BENCH_RET, BENCH_STD) VALUES (:STATEMENT_ID, :CLASS_CODE, "
    ":STAGE, :NAV_RET, :NAV_STD, :BENCH_RET, :BENCH_STD) "
    "ON DUPLICATE KEY UPDATE NAV_RET=VALUES(NAV_RET), NAV_STD=VALUES(NAV_STD), "
    "BENCH_RET=VALUES(BENCH_RET), BENCH_STD=VALUES(BENCH_STD)")

# 先删后插的子表白名单(f-string 拼接, 无外部输入)
_RPT_TABLES = ("eid_fund_rpt_holding", "eid_fund_rpt_alloc",
               "eid_fund_rpt_perf", "eid_fund_rpt_metric")


def _period_start(period_end: str, rpt_type: str) -> str | None:
    """季末/年末日 → 报告期起始日(Qn=对应日历季首日; HY/FY=当年首日——
    年报报告期为当年全年, 曾误写上年首日致 FY PERIOD_START 早一年, 单测抓出)。"""
    try:
        year = int(period_end[:4])
    except ValueError:
        return None
    if rpt_type in ("Q1", "Q2", "Q3", "Q4"):
        return f"{year}{_Q_START[int(rpt_type[1])]}"
    if rpt_type == "HY":
        return f"{year}-01-01"
    if rpt_type == "FY":
        return f"{year}-01-01"
    return None


_Q_START = {1: "-01-01", 2: "-04-01", 3: "-07-01", 4: "-10-01"}


def _mk_statement(row: dict, parsed: dict) -> dict:
    st = parsed["statement"]
    pe = st["period_end"]
    return {
        "BULLETIN_ID": row["ANNOUNCE_DETAIL_ID"],
        "EID_FUND_ID": row.get("FUND_ID"),  # 基类扫描列: EID 基金 id
        "RPT_TYPE": st["rpt_type"],
        "PERIOD_START": _period_start(pe, st["rpt_type"]),
        "PERIOD_END": pe,
        "ANNOUNCE_DATE": st.get("announce_date") or None,
        "TITLE": st.get("title"),
        "SRC_PDF_RAW_PATH": row.get("PDF_PATH"),
    }


class EidFundRptPipeline(DocumentPipeline):
    """FB030020/30 定期报告: 基类负责扫描/台账/XBRL 确保/失败隔离, 本类只做
    季报解析业务(XBRL-only, 不下载 PDF——用户指定)。"""

    ledger_type = PROCESS_TYPE
    domain = DOMAIN
    batch_domain = BATCH_DOMAIN
    success_key = "statements"
    summary_keys = ("statements", "metric_rows", "noevent")  # 预置 0

    def __init__(self, engine, client, store, settings, codes=None,
                 fund_codes: list[str] | None = None):
        super().__init__(engine, client, store, settings)
        self.codes = list(codes) or list(REPORT_CODES)
        self.fund_codes = fund_codes
        self._fid_cache: dict[str, int | None] = {}

    def _fid(self, fund_code: str) -> int | None:
        """fund_code → eid_fund_info.EID_FUND_ID(缓存; 未入档基金返回 None)。"""
        if fund_code not in self._fid_cache:
            with self.engine.begin() as c:
                self._fid_cache[fund_code] = c.execute(sa.text(
                    "SELECT EID_FUND_ID FROM eid_fund_info WHERE FUND_CODE=:c "
                    "LIMIT 1"), {"c": fund_code}).scalar()
        return self._fid_cache[fund_code]

    def scan_rows(self, start_date: str, end_date: str, limit: int | None) -> list[dict]:
        """扫描源 = advanced_search_xbrl.do。
        fund_codes 定向(非空) → 按【基金×公告码】搜索(全局分页深度上限绕开);
        fund_codes 空 → 【全市场窗口模式】按公告码+日期窗分页枚举全部实例
        (2026-12-30 实证: FB010010 年报窗 2026-03-26..03-31 共 13,219 实例,
        深度无上限可翻至末页, 133 页即扫完)。ODKU/seen 去重, limit 截断。"""
        if not self.fund_codes:
            return self._scan_window(start_date, end_date, limit)
        out: list[dict] = []
        seen: set[int] = set()

        def _search(fcode: str, code: str) -> list[dict]:
            extra = {'fundType': '', 'reportTypeCode': code, 'reportYear': '',
                     'fundCompanyShortName': '', 'fundCode': fcode,
                     'fundShortName': '', 'startUploadDate': start_date,
                     'endUploadDate': end_date}
            start, rows = 0, []
            while True:
                params = build_ao(extra, start=start, length=100,
                                  icolumns=len(_COLS), mdata_props=_COLS)
                res = self.client.get(_XBRL_SEARCH, params)
                data = json.loads(res.content.decode("utf-8", errors="replace"))
                batch = data.get("aaData") or []
                rows.extend(batch)
                start += len(batch)
                if not batch or start >= int(data.get("iTotalDisplayRecords") or 0):
                    break
            return rows

        for fcode in (self.fund_codes or []):
            fid = self._fid(fcode)
            for code in self.codes:
                for r in _search(fcode, code):
                    uid = int(r.get("uploadInfoId") or 0)
                    if not uid or uid in seen:
                        continue
                    seen.add(uid)
                    # 已入档公告回查真实明细 id(仅 instanceid 即可取实例页);
                    # 未入档(索引覆盖缝隙)→ 源锚用 XBRL uploadInfoId 本身
                    with self.engine.begin() as c:
                        bid = c.execute(sa.text(
                            "SELECT UPLOAD_INFO_DETAIL_ID FROM eid_bulletin "
                            "WHERE REPORT_CODE=:rc AND FUND_CODE=:fc "
                            "AND UPLOAD_DATE=:ud LIMIT 1"),
                            {"rc": code, "fc": fcode,
                             "ud": r.get("uploadDate") or r.get("reportSendDate")}).scalar()
                    anchor = bid or uid
                    out.append({
                        "ANNOUNCE_DETAIL_ID": anchor,    # 源锚(索引id或XBRL id)
                        "UPLOAD_INFO_ID": uid,
                        "FUND_ID": r.get("fundId") or fid,
                        "FUND_CODE": r.get("fundCode") or fcode,
                        "REPORT_CODE": code,
                        "REPORT_NAME": r.get("reportDesp"),
                        "UPLOAD_DATE": r.get("uploadDate") or r.get("reportSendDate"),
                        "XBRL_INSTANCE_ID": uid,          # XBRL 优先标记
                        "XBRL_PATH": None, "PDF_PATH": None, "DONE_SEEN": False,
                    })
                    if limit is not None and len(out) >= limit:
                        return out
        return out

    def _scan_window(self, start_date: str, end_date: str,
                     limit: int | None) -> list[dict]:
        """全市场窗口扫描: 按【公告码×日期窗】分页枚举全部 XBRL 实例
        (fundCode 不过滤; 2026-12-30 实证 FB010010 年报窗深度无上限可翻尽,
        13,219 实例 133 页)。每码独立分页, seen 去重, limit 截断。"""
        out: list[dict] = []
        seen: set[int] = set()

        def _search(code: str) -> list[dict]:
            extra = {'fundType': '', 'reportTypeCode': code, 'reportYear': '',
                     'fundCompanyShortName': '', 'fundCode': '',
                     'fundShortName': '', 'startUploadDate': start_date,
                     'endUploadDate': end_date}
            start, rows, retries = 0, [], 0
            lost = 0
            total = None
            block_waits = 0
            while True:
                params = build_ao(extra, start=start, length=50,
                                  icolumns=len(_COLS), mdata_props=_COLS)
                res = self.client.get(_XBRL_SEARCH, params)
                data = json.loads(res.content.decode("utf-8", errors="replace"))
                total = int(data.get("iTotalDisplayRecords") or 0)
                batch = data.get("aaData") or []
                if total == 0 and block_waits < 8:
                    # 整窗封锁形态(total=0, 数小时前同查询 13,219): EID 自适应
                    # 反爬分钟级抖动 → 长等待等待解封(单请求探针可通过而扫描被
                    # 封的形态 2026-12-30 反复实证), 台账防重保证不重不漏
                    block_waits += 1
                    log.warning("window scan 整窗封锁等待 %d/8: code=%s (120s)",
                                block_waits, code)
                    time.sleep(120)
                    continue
                if not batch and start < total and retries < 5:
                    # 返空守卫: 未到末页却空页 = 页长钳 20/间歇返空 → 退避重试
                    retries += 1
                    log.warning("window scan 空页重试 %d: code=%s start=%d/%s",
                                retries, code, start, total)
                    time.sleep(60)
                    continue
                if not batch:
                    if start >= total or total == 0:
                        break                        # 正常扫完(或无数据)
                    lost += min(50, total - start)   # 重试耗尽仍空 → 跳页前进,
                    log.warning("window scan 跳页: start=%d total=%s (累计丢失~%d)",
                                start, total, lost)  # 丢失范围下轮重扫自愈
                    start += 50
                    if start >= total:
                        break
                    continue
                retries = 0
                rows.extend(batch)
                start += len(batch)
                if start >= total:
                    break
            return rows

        for code in self.codes:
            for r in _search(code):
                uid = int(r.get("uploadInfoId") or 0)
                if not uid or uid in seen:
                    continue
                seen.add(uid)
                out.append({
                    "ANNOUNCE_DETAIL_ID": uid,       # 源锚=XBRL 实例 id(唯一)
                    "UPLOAD_INFO_ID": uid,
                    "FUND_ID": r.get("fundId"),
                    "FUND_CODE": r.get("fundCode"),
                    "REPORT_CODE": code,
                    "REPORT_NAME": r.get("reportDesp"),
                    "UPLOAD_DATE": r.get("uploadDate") or r.get("reportSendDate"),
                    "XBRL_INSTANCE_ID": uid,
                    "XBRL_PATH": None, "PDF_PATH": None, "DONE_SEEN": False,
                })
                if limit is not None and len(out) >= limit:
                    return out
        return out

    def batch_scope(self, start_date: str, limit: int | None) -> dict:
        return {"start": start_date, "limit": limit,
                "fund_codes": self.fund_codes}

    def prefer_xbrl(self, row: dict) -> bool:
        return bool(row.get("XBRL_INSTANCE_ID"))

    def _valid_xbrl(self, content: bytes) -> bool:
        if not content or len(content) < 1024:
            return False
        return "主要财务指标" in content.decode("utf-8", errors="replace")

    def _ensure_xbrl_html(self, row: dict) -> tuple[str | None, str | None]:
        """确保单份公告的 XBRL 实例视图 HTML 可得, 返回 (html, 审计 URL)。
        在盘复用 → 下载(instance_html_view, 校验失败重下 1 次)→ 归档登记+
        回填 eid_bulletin.XBRL_PATH; 无 id/失败 → (None, None)。异常不外抛。"""
        iid = row.get("XBRL_INSTANCE_ID")
        udid = row["ANNOUNCE_DETAIL_ID"]  # 源锚(索引明细id或XBRL uploadInfoId)
        url = (f"{self.settings.base_url}{ENDPOINTS['xbrl_view']}"
               f"?instanceid={iid}") if iid else None
        xp = row.get("XBRL_PATH")
        if xp and (self.store.root / xp).is_file():
            return (self.store.root / xp).read_text(encoding="utf-8",
                                                    errors="replace"), url
        if not iid:
            return None, None
        params = {"instanceid": iid}  # 实证仅 instanceid 即返回完整实例页
        try:
            res = self.client.get(ENDPOINTS["xbrl_view"], params)
            if not self._valid_xbrl(res.content):
                res = self.client.get(ENDPOINTS["xbrl_view"], params)
            if not self._valid_xbrl(res.content):
                return None, None
            import hashlib
            stored = self.store.save(DOMAIN, f"{iid}.html", res.content, meta={
                "url": self.settings.base_url + ENDPOINTS["xbrl_view"],
                "params": params, "http_status": res.status_code,
                "content_type": res.content_type})
            with self.engine.begin() as c:
                c.execute(sa.text(
                    "INSERT INTO eid_raw_fetch_catalog (BATCH_ID, DOMAIN, ENDPOINT, "
                    "PARAM_JSON, PARAM_SHA256, URL, HTTP_STATUS, CONTENT_TYPE, "
                    "CONTENT_BYTES, RAW_PATH, FETCHED_AT) SELECT :b, 'xbrl_instance', "
                    ":ep, :pj, :psh, :u, :st, :ct, :cb, :rp, NOW() WHERE NOT EXISTS "
                    "(SELECT 1 FROM eid_raw_fetch_catalog WHERE DOMAIN='xbrl_instance' "
                    "AND RAW_PATH=:rp)"),
                    {"b": getattr(self, "_batch_id", None) or "manual", "ep":
                     ENDPOINTS["xbrl_view"], "pj": '{"instanceid": %d}' % iid,
                     "psh": __import__("hashlib").sha256(
                         ("{\"instanceid\": %d}" % iid).encode()).hexdigest(),
                     "u": url, "st": res.status_code, "ct": res.content_type,
                     "cb": len(res.content), "rp": stored.rel_path})
                c.execute(sa.text("UPDATE eid_bulletin SET XBRL_PATH=:p "
                                  "WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                          {"p": stored.rel_path, "u": udid})
            return (res.content.decode("utf-8", errors="replace"), url)
        except Exception:  # noqa: BLE001 — client 内部已重试; XBRL 失败降级
            log.exception("xbrl view fetch failed fund=%s iid=%s", udid, iid)
            return None, None

    def process_doc(self, row: dict, text: str | None) -> dict:
        """季报业务(XBRL-only): 实例页解析 → 五表先删后插 → DONE 台账。
        无 XBRL 实例 → DONE(noevent) 留痕, 不产数据行、不下载 PDF。"""
        bid = row["ANNOUNCE_DETAIL_ID"]
        html, _ = self._ensure_xbrl_html(row)
        parsed = parse_instance(html) if html else None
        # bulletin 只是索引: 实例页解析不出任何数据行(四子表全空)→ 不写 statement,
        # 仅台账 noevent 留痕(bulletin 无数据时不落报告实体)
        data_rows = (sum(len(parsed.get(k) or []) for k in
                         ("metric", "holding", "alloc", "perf")) if parsed else 0)
        if not parsed or data_rows == 0:
            with self.engine.begin() as c:
                self._ledger(c, str(bid), "DONE", "noevent:无XBRL实例或解析为空")
            return {"noevent": 1}

        st_row = _mk_statement(row, parsed)
        with self.engine.begin() as c:
            # 先删后插按强幂等 UK (EID_FUND_ID, RPT_TYPE, PERIOD_END):
            # 同报告重处理(含换源锚) → 同 UK → 先删后插不增殖
            for tbl in _RPT_TABLES:
                c.execute(sa.text(f"DELETE FROM {tbl} WHERE STATEMENT_ID IN "
                                  "(SELECT ID FROM eid_fund_rpt_statement "
                                  "WHERE EID_FUND_ID=:f AND RPT_TYPE=:t "
                                  "AND PERIOD_END=:p)"),
                          {"f": st_row["EID_FUND_ID"], "t": st_row["RPT_TYPE"],
                           "p": st_row["PERIOD_END"]})
            c.execute(sa.text("DELETE FROM eid_fund_rpt_statement "
                              "WHERE EID_FUND_ID=:f AND RPT_TYPE=:t AND PERIOD_END=:p"),
                      {"f": st_row["EID_FUND_ID"], "t": st_row["RPT_TYPE"],
                       "p": st_row["PERIOD_END"]})
            c.execute(INS_STATEMENT, st_row)
            sid = c.execute(sa.text("SELECT ID FROM eid_fund_rpt_statement "
                                    "WHERE EID_FUND_ID=:f AND RPT_TYPE=:t "
                                    "AND PERIOD_END=:p"),
                            {"f": st_row["EID_FUND_ID"], "t": st_row["RPT_TYPE"],
                             "p": st_row["PERIOD_END"]}).scalar()

            def _bind(m: dict) -> dict:
                # 参数归一: 解析器 dict 缺键 → None(INSERT 全列命名参数);
                # 类别键为小写 class_code(解析器产出), 期间占位 → 基金级('');
                # FUND_CODE = 份额类别交易代码(产品概况"下属N级基金"简称/代码
                # 成对行解析, 键为完整简称或类别后缀) → 缺失回退本基金代码
                cc = (m.get("class_code") or "")
                if "报告期" in cc:
                    cc = ""
                cfc = parsed["statement"].get("class_fund_codes") or {}
                return {"STATEMENT_ID": sid, "CLASS_CODE": cc,
                        "FUND_CODE": cfc.get(cc) or (row.get("FUND_CODE") or ""),
                        "PROFIT_REALIZED": m.get("profit_realized"),
                        "PROFIT_PERIOD": m.get("profit_period"),
                        "AVG_PROFIT_PER_SHARE": m.get("avg_profit_per_share"),
                        "TNA_CLASS": m.get("tna_class"), "NAV_END": m.get("nav_end"),
                        "SHARES_BEGIN": m.get("shares_begin"),
                        "SHARES_END": m.get("shares_end"),
                        "PURCH_SHARES": m.get("shares_purch"),
                        "REDEM_SHARES": m.get("shares_redem"),
                        "HOLDER_COUNT": m.get("holder_count"),
                        "INST_PCT": m.get("inst_pct"),
                        "RETAIL_PCT": m.get("retail_pct"),
                        "TA": m.get("ta"), "TNA": m.get("tna"),
                        "MAT_MAX": m.get("mat_max"), "MAT_MIN": m.get("mat_min"),
                        "MAT_END": m.get("mat_end"), "SMD_MAX": m.get("smd_max"),
                        "SMD_MIN": m.get("smd_min"), "SMD_END": m.get("smd_end"),
                        "DEV_HIGH": m.get("dev_high"), "DEV_LOW": m.get("dev_low"),
                        "DEV_AVG": m.get("dev_avg"),
                        "DEV_GT05_COUNT": m.get("dev_gt05_count"),
                        "ASSET_TYPE": m.get("asset_type"), "SYMBOL": m.get("symbol"),
                        "NAME": m.get("name"), "RANK": m.get("rank"),
                        "QUANTITY": m.get("quantity"), "MKT_VALUE": m.get("mkt_value"),
                        "PCT_TNA": m.get("pct_tna"),
                        "ASSET_CLASS": m.get("asset_class"), "ITEM_NAME": m.get("item_name"),
                        "AMOUNT": m.get("amount"), "PCT_ASSET": m.get("pct_asset"),
                        "STAGE": m.get("stage"), "NAV_RET": m.get("nav_ret"),
                        "NAV_STD": m.get("nav_std"), "BENCH_RET": m.get("bench_ret"),
                        "BENCH_STD": m.get("bench_std")}

            if parsed.get("metric"):
                c.execute(INS_METRIC, [_bind(m) for m in parsed["metric"]])
            if parsed.get("holding"):
                c.execute(INS_HOLDING, [_bind(m) for m in parsed["holding"]])
            if parsed.get("alloc"):
                c.execute(INS_ALLOC, [_bind(m) for m in parsed["alloc"]])
            if parsed.get("perf"):
                c.execute(INS_PERF, [_bind(m) for m in parsed["perf"]])
            self._ledger(c, str(bid), "DONE",
                         f"statements:1 metric:{len(parsed['metric'])} "
                         f"holding:{len(parsed['holding'])} "
                         f"alloc:{len(parsed['alloc'])} perf:{len(parsed['perf'])} "
                         f"src:XBRL")
        return {"statements": 1,
                "metric_rows": len(parsed["metric"])}
