"""分红 pipeline(DividendPipeline): 台账防重复的分红公告解析落地。

扫描 eid_bulletin 近 N 天(或显式 start_date)分红公告(默认 FC130050, 可含
FC130060 货币基金收益支付; codes 可扩) → 逐份:

1. PDF(基类 ensure_pdf): 复用 document_pdf.ensure_bulletin_pdf —— PDF_PATH
   在盘直接读(零下载); 缺失且 UPLOAD_INFO_ID 非空 → instance_show_pdf_id.do?
   instanceid=UID(单参数)下载 → 三重校验(失败重下 1 次) → RawStore 归档
   document_pdf/<UDID>.pdf → eid_raw_fetch_catalog 登记 → PDF_PATH 回填
   (登记+回填同事务); 无 PDF 可得 → text=None 走标题规则兜底(FC130050 恒产
   ≥1 行, extract_events 占位规则, 不静默丢失);
2. 解析落地(process_doc): fitz 文本(基类提取)→ extract_events 分红行
   (FC130060 即货币收益支付类型)→ 按公告先删后插 eid_event_dividend(与
   collectors/events.py 同幂等口径: SOURCE_TYPE='ANNOUNCE' 显式、PARSE_NOTE=
   title 注释与提取注释拼接、EX_DATE 未解析置 '1000-01-01' 哨兵占位保 UK
   稳定)+ DONE 台账同一事务原子(失败整体回滚, 无半落地状态);
3. 台账(基类): eid_process_log(PROCESS_TYPE='dividend_parse',
   TARGET_ID=CAST(UPLOAD_INFO_DETAIL_ID AS CHAR)) ODKU。防重复: 扫描 LEFT
   JOIN 台账只排除 DONE —— FAILED 行下轮自动重试。

流程编排(扫描反连接台账防重/排序/limit/逐份独立事务+失败隔离/批次终态/统计)
由基类 DocumentPipeline.run 承担, 本模块只实现分红业务三件套:

- scan_rows: _scan_bulletins(codes, limit=...) —— LIMIT 在 SQL 截断(旧版
  口径: announcements=截断后行数, DONE 行计入 limit 并以 skipped_done 计数;
  UPLOAD_DATE DESC 最新优先); UPLOAD_INFO_ID 空的公告不排除(无 PDF 走标题
  规则);
- batch_scope: {"codes","start","limit"} 与旧版逐键一致(同参重跑复用同批次
  行); RAW 归档固定 document_pdf 域(与 pdf_backlog 同域复用 ensure_bulletin_pdf),
  批次域独立 dividend_pipeline;
- process_doc 摘要 {"events": 插入事件行数} 由基类并入 stats(success_key=None,
  旧版 stats 无成功份数键)。

dividend_pipeline(...) 为兼容薄封装(参数与 stats 键不变: {"status", "error",
"announcements", "events", "failed", "skipped_done"}), 以 order_desc=True
(旧版扫描序 UPLOAD_DATE DESC 最新优先)执行; 批次收尾 DONE 时 ERROR_MSG 记
毒份清单(与 pdf_backlog 同口径, FAILED 台账已逐行留痕)。
"""
from __future__ import annotations

import datetime as dt
import logging

import sqlalchemy as sa

from funddm.collectors.document_pdf import _register
from funddm.collectors.events import _UPDATES
from funddm.db.dao import insert_rows
from funddm.db.models import t_event_dividend
from funddm.eid.extractors import extract_events
from funddm.eid.xbrl_dividend_parser import (looks_like_dividend_xbrl,
                                             parse_dividend_xbrl)
from funddm.eid.endpoints import ENDPOINTS
from funddm.pipelines.document_base import DocumentPipeline

log = logging.getLogger("funddm.pipelines.dividend")

PROCESS_TYPE = "dividend_parse"                  # 台账处理类型
DOMAIN = "document_pdf"                          # RAW 归档域(与 pdf_backlog 同域)
BATCH_DOMAIN = "dividend_pipeline"               # 批次 DOMAIN(RAW 归档域独立)
DEFAULT_CODES = ("FC130050",)                    # 分红公告; 可加 FC130060(货币收益支付)
_EX_SENTINEL = "1000-01-01"                      # EX_DATE 未解析占位(DDL 约定, UK 稳定)
_DIV_UPDATES = _UPDATES[t_event_dividend]        # ODKU 列与 events.py 同源(不含 UK 列)
XBRL_DOMAIN = "xbrl_instance"                    # XBRL 实例 HTML 归档域
_XBRL_MIN_BYTES = 1024


class DividendPipeline(DocumentPipeline):
    """分红公告解析: 基类负责扫描/台账/PDF 确保/失败隔离, 本类只做分红业务。

    双源(2026-12-20): XBRL 分红实例 HTML 优先(/xbrl/REPORT/HTML/..., 结构化
    分级方案表, HIGH 置信 + 每份额类别一行) + PDF 文本回退(extract_events,
    MEDIUM)。实例发现需 实例名映射(CN_{机构id}_{基金码}_{码}_{年}{序号}),
    instance_names 参数显式传入 {ANNOUNCE_DETAIL_ID: 实例名}; 无映射的公告
    走 PDF 回退——批量实例名发现(机构id 映射+序号试探)另行设计。"""

    ledger_type = PROCESS_TYPE
    domain = DOMAIN                  # RAW 归档固定 document_pdf 域
    batch_domain = BATCH_DOMAIN      # 批次域独立(RAW 与 pdf_backlog 同域)
    success_key = None               # 旧版 stats 无成功份数键, 只有 events 总数
    summary_keys = ("events",)       # 预置 0(零处理时键仍在, 旧版口径)

    def __init__(self, engine, client, store, settings, codes: list[str] | None = None,
                 instance_names: dict[str, str] | None = None):
        super().__init__(engine, client, store, settings)
        self.codes = list(codes) if codes else list(DEFAULT_CODES)
        self.instance_names = dict(instance_names or {})

    def scan_rows(self, start_date: str, end_date: str, limit: int | None) -> list[dict]:
        # LIMIT 下推 SQL(旧版口径): announcements=截断后行数, DONE 行计入 limit;
        # end_date 透传上界收口窗口
        return self._scan_bulletins(self.codes, start_date, end_date, limit=limit)

    def batch_scope(self, start_date: str, limit: int | None) -> dict:
        # 与旧版 get_or_create_batch scope 逐键一致(codes 列表已预排序, dao
        # 侧 sort_keys 序稳定)
        return {"codes": self.codes, "start": start_date, "limit": limit}

    def prefer_xbrl(self, row: dict) -> bool:
        """XBRL id 在手 → 跳过 PDF 预取(单请求解析; 失败回退时补取)。"""
        return bool(row.get("XBRL_INSTANCE_ID")) or bool(
            self.instance_names.get(str(row["ANNOUNCE_DETAIL_ID"])))

    def process_doc(self, row: dict, text: str | None) -> dict:
        """分红业务(双源): XBRL 实例 HTML 优先 → 分级多行(每份额类别一行,
        PER_UNIT_AMOUNT=元/10份÷10, HIGH); 无实例映射或解析失败 → PDF 文本
        extract_events 回退(MEDIUM, 单行)。按公告先删后插 eid_event_dividend +
        DONE 台账(同事务原子)。返回 {"events": 插入事件行数}(基类并入 stats)。"""
        xname = self.instance_names.get(str(row["ANNOUNCE_DETAIL_ID"]))
        iid = row.get("XBRL_INSTANCE_ID")
        parsed = src = None
        if iid:  # 主路径: bulletin.XBRL_INSTANCE_ID(advanced_search_xbrl.do 回填)
            html, xurl = self._ensure_xbrl_view(row, int(iid))
            if html:
                parsed = parse_dividend_xbrl(html)
                if parsed:
                    src = "XBRL"
                else:
                    log.warning("xbrl dividend parse empty udid=%s iid=%s, fall back",
                                row["ANNOUNCE_DETAIL_ID"], iid)
        if parsed is None and xname:  # 辅路径: 显式实例名(/xbrl/REPORT/HTML/...)
            html, xurl = self._ensure_xbrl_html(row, xname)
            if html:
                parsed = parse_dividend_xbrl(html)
                if parsed:
                    src = "XBRL"
                else:
                    log.warning("xbrl dividend parse empty udid=%s name=%s, fall back to pdf",
                                row["ANNOUNCE_DETAIL_ID"], xname)
        rows = []
        if parsed:
            base_note = f"XBRL:{xname};title={row['REPORT_NAME'][:60]}"
            for cl in parsed["classes"]:
                rows.append({
                    "ANNOUNCE_DETAIL_ID": row["ANNOUNCE_DETAIL_ID"],
                    "SOURCE_TYPE": "XBRL",       # UK 列: XBRL/PDF 各自成行, 重放升级不互撞
                    "EID_FUND_ID": row["FUND_ID"],
                    "FUND_CODE": cl["FUND_CODE"],
                    "FUND_SHORT_NAME": cl.get("SHORT_NAME") or row["FUND_SHORT_NAME"],
                    "DIVIDEND_TYPE": parsed["DIVIDEND_TYPE"],
                    "RECORD_DATE": parsed.get("RECORD_DATE"),
                    "EX_DATE": parsed.get("EX_DATE") or _EX_SENTINEL,
                    "PAY_DATE": parsed.get("PAY_DATE"),
                    "PER_UNIT_AMOUNT": (cl["PER_10"] / 10 if cl.get("PER_10") is not None else None),
                    "CONFIDENCE": parsed["CONFIDENCE"],
                    "PARSE_NOTE": f"{base_note};per10={cl['PER_10']}",
                })
        else:
            if text is None and self.prefer_xbrl(row):
                # XBRL 路由失败(跳过了预取) → 补取 PDF 文本再走标题/文本规则
                _, text = self.ensure_pdf(row)
            events = extract_events(row["REPORT_CODE"], row["REPORT_NAME"], text)
            for ev in events:
                # 提取器注释(REIT总额分配 total=...)与 title 注释拼接保留(同 events.py,
                # 不能被 title 注释整体覆盖, 否则总额信息入库即丢)
                note = f"title={row['REPORT_NAME'][:80]}"
                if ev.get("PARSE_NOTE"):
                    note = f"{note};{ev['PARSE_NOTE']}"
                rows.append({"ANNOUNCE_DETAIL_ID": row["ANNOUNCE_DETAIL_ID"],
                             "EID_FUND_ID": row["FUND_ID"],
                             "FUND_CODE": row["FUND_CODE"],
                             "FUND_SHORT_NAME": row["FUND_SHORT_NAME"],
                             "SOURCE_TYPE": "ANNOUNCE",  # UK 列, DDL 默认 'ANNOUNCE', 显式提供
                             **ev, "PARSE_NOTE": note,
                             "EX_DATE": ev.get("EX_DATE") or _EX_SENTINEL})
        with self.engine.begin() as c:  # 先删后插 + DONE 同事务: 任一异常整体回滚
            c.execute(sa.text("DELETE FROM eid_event_dividend WHERE ANNOUNCE_DETAIL_ID=:a"),
                      {"a": row["ANNOUNCE_DETAIL_ID"]})
            insert_rows(c, t_event_dividend, rows, _DIV_UPDATES)
            # pdf 有/无以 row["PDF_PATH"] 为准(基类 ensure_pdf 已回写)
            self._ledger(c, str(row["ANNOUNCE_DETAIL_ID"]), "DONE",
                         f"events:{len(rows)} src={src or 'PDF'} "
                         f"pdf:{'有' if row.get('PDF_PATH') else '无'}")
        return {"events": len(rows)}

    def _ensure_xbrl_view(self, row: dict, iid: int) -> tuple[str | None, str | None]:
        """XBRL 实例视图(instance_html_view.do?instanceid=<XBRL id>)——iid 来自
        advanced_search_xbrl.do 回填的 bulletin.XBRL_INSTANCE_ID(XBRL 体系 id,
        与公告明细 id 不同空间)。校验/归档/回填与名字路径同契约, 失败不外抛。"""
        udid = row["ANNOUNCE_DETAIL_ID"]
        params = {"instanceid": iid, "uploadInfoDetailId": udid}
        url = self.settings.base_url + ENDPOINTS["xbrl_view"]
        try:
            res = self.client.get(ENDPOINTS["xbrl_view"], params)
            if not self._valid_xbrl(res.content):
                res = self.client.get(ENDPOINTS["xbrl_view"], params)
            if not self._valid_xbrl(res.content):
                log.warning("bad dividend xbrl view iid=%s (%dB) after retry, fall back",
                            iid, len(res.content))
                return None, None
        except Exception:  # noqa: BLE001
            log.exception("dividend xbrl view fetch failed iid=%s, fall back", iid)
            return None, None
        stored = self.store.save(XBRL_DOMAIN, f"{iid}.html", res.content, meta={
            "url": url, "params": params, "batch_id": self._batch_id,
            "http_status": res.status_code, "content_type": res.content_type})
        with self.engine.begin() as c:
            _register(c, self._batch_id, XBRL_DOMAIN, ENDPOINTS["xbrl_view"], params,
                      url, res, stored, row.get("UPLOAD_DATE"))
            c.execute(sa.text("UPDATE eid_bulletin SET XBRL_PATH=:p "
                              "WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                      {"p": stored.rel_path, "u": udid})
        row["XBRL_PATH"] = stored.rel_path
        return res.content.decode("utf-8", errors="replace"), url

    def _ensure_xbrl_html(self, row: dict, name: str) -> tuple[str | None, str | None]:
        """确保分红 XBRL 实例 HTML 可得(给定实例名), 返回 (html 文本, URL)。

        URL: /xbrl/REPORT/HTML/{UPLOAD_DATE年}/{REPORT_CODE}/{name}/{name}.html
        (2026-12-20 用户样例实证)。校验(HTTP 200 + 体积 + 分红标记, 失败重下
        1 次)→ RawStore 归档 xbrl_instance/{name}.html + 登记 + 回填
        eid_bulletin.XBRL_PATH。失败不外抛 → 调用方回退 PDF。"""
        year = str(row.get("UPLOAD_DATE") or "")[:4] or "2026"
        tail = f"{name}/{name}.html"
        url = f"/xbrl/REPORT/HTML/{year}/{row['REPORT_CODE']}/{tail}"
        try:
            res = self.client.get(url, None)
            if not self._valid_xbrl(res.content):
                res = self.client.get(url, None)
            if not self._valid_xbrl(res.content):
                log.warning("bad dividend xbrl name=%s (%dB) after retry, fall back to pdf",
                            name, len(res.content))
                return None, None
        except Exception:  # noqa: BLE001 — 网络层已重试; 路由失败降级不外抛
            log.exception("dividend xbrl fetch failed name=%s, fall back to pdf", name)
            return None, None
        stored = self.store.save(XBRL_DOMAIN, f"{name}.html", res.content, meta={
            "url": self.settings.base_url + url, "params": None,
            "batch_id": self._batch_id, "http_status": res.status_code,
            "content_type": res.content_type})
        with self.engine.begin() as c:  # 登记+回填同一事务(与 manager_change 同契约)
            _register(c, self._batch_id, XBRL_DOMAIN, url, None,
                      self.settings.base_url + url, res, stored, row.get("UPLOAD_DATE"))
            c.execute(sa.text("UPDATE eid_bulletin SET XBRL_PATH=:p "
                              "WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                      {"p": stored.rel_path, "u": row["ANNOUNCE_DETAIL_ID"]})
        row["XBRL_PATH"] = stored.rel_path
        return res.content.decode("utf-8", errors="replace"), self.settings.base_url + url

    @staticmethod
    def _valid_xbrl(content: bytes) -> bool:
        """实例视图内容校验: 最小体积 + 分红标记(404 页过不了标记线)。"""
        if not content or len(content) < _XBRL_MIN_BYTES:
            return False
        return looks_like_dividend_xbrl(content.decode("utf-8", errors="replace"))


def dividend_pipeline(engine, client, store, settings,
                      days: int = 7, start_date: str | None = None,
                      end_date: str | None = None, limit: int | None = None,
                      report_codes: list[str] | None = None,
                      instance_names: dict[str, str] | None = None) -> dict:
    """分红pipeline(兼容薄封装): 最近N天(或显式 start~end 窗口)的分红公告(默认
    FC130050, 可含FC130060) -> XBRL 实例优先(instance_names 显式映射; 批量实例
    发现另行设计) -> PDF确保已下载 -> 文本提取 -> 事件解析 -> 按公告先删后插 ->
    台账(PROCESS_TYPE='dividend_parse', TARGET_ID=ANNOUNCE_DETAIL_ID)防重复。
    end_date 缺省今日。"""
    start = start_date or (dt.date.today() - dt.timedelta(days=days)).isoformat()
    codes = sorted(set(report_codes)) if report_codes else list(DEFAULT_CODES)
    pipe = DividendPipeline(engine, client, store, settings, codes=codes,
                            instance_names=instance_names)
    return pipe.run(start, end_date or dt.date.today().isoformat(),
                    limit=limit, order_desc=True)
