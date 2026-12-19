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

from funddm.collectors.events import _UPDATES
from funddm.db.dao import insert_rows
from funddm.db.models import t_event_dividend
from funddm.eid.extractors import extract_events
from funddm.pipelines.document_base import DocumentPipeline

log = logging.getLogger("funddm.pipelines.dividend")

PROCESS_TYPE = "dividend_parse"                  # 台账处理类型
DOMAIN = "document_pdf"                          # RAW 归档域(与 pdf_backlog 同域)
BATCH_DOMAIN = "dividend_pipeline"               # 批次 DOMAIN(RAW 归档域独立)
DEFAULT_CODES = ("FC130050",)                    # 分红公告; 可加 FC130060(货币收益支付)
_EX_SENTINEL = "1000-01-01"                      # EX_DATE 未解析占位(DDL 约定, UK 稳定)
_DIV_UPDATES = _UPDATES[t_event_dividend]        # ODKU 列与 events.py 同源(不含 UK 列)


class DividendPipeline(DocumentPipeline):
    """分红公告解析: 基类负责扫描/台账/PDF 确保/失败隔离, 本类只做分红业务。"""

    ledger_type = PROCESS_TYPE
    domain = DOMAIN                  # RAW 归档固定 document_pdf 域
    batch_domain = BATCH_DOMAIN      # 批次域独立(RAW 与 pdf_backlog 同域)
    success_key = None               # 旧版 stats 无成功份数键, 只有 events 总数
    summary_keys = ("events",)       # 预置 0(零处理时键仍在, 旧版口径)

    def __init__(self, engine, client, store, settings, codes: list[str] | None = None):
        super().__init__(engine, client, store, settings)
        self.codes = list(codes) if codes else list(DEFAULT_CODES)

    def scan_rows(self, start_date: str, end_date: str, limit: int | None) -> list[dict]:
        # LIMIT 下推 SQL(旧版口径): announcements=截断后行数, DONE 行计入 limit;
        # end_date 透传上界收口窗口
        return self._scan_bulletins(self.codes, start_date, end_date, limit=limit)

    def batch_scope(self, start_date: str, limit: int | None) -> dict:
        # 与旧版 get_or_create_batch scope 逐键一致(codes 列表已预排序, dao
        # 侧 sort_keys 序稳定)
        return {"codes": self.codes, "start": start_date, "limit": limit}

    def process_doc(self, row: dict, text: str | None) -> dict:
        """分红业务: extract_events → 按公告先删后插 eid_event_dividend + DONE
        台账(同事务原子)。返回 {"events": 插入事件行数}(基类并入 stats)。"""
        events = extract_events(row["REPORT_CODE"], row["REPORT_NAME"], text)
        rows = []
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
                         f"events:{len(rows)} pdf:{'有' if row.get('PDF_PATH') else '无'}")
        return {"events": len(rows)}


def dividend_pipeline(engine, client, store, settings,
                      days: int = 7, start_date: str | None = None,
                      end_date: str | None = None, limit: int | None = None,
                      report_codes: list[str] | None = None) -> dict:
    """分红pipeline(兼容薄封装): 最近N天(或显式 start~end 窗口)的分红公告(默认
    FC130050, 可含FC130060) -> PDF确保已下载(复用document_pdf下载逻辑) ->
    文本提取 -> 事件解析 -> 按公告先删后插 -> 台账(PROCESS_TYPE='dividend_parse',
    TARGET_ID=ANNOUNCE_DETAIL_ID)防重复。end_date 缺省今日。"""
    start = start_date or (dt.date.today() - dt.timedelta(days=days)).isoformat()
    codes = sorted(set(report_codes)) if report_codes else list(DEFAULT_CODES)
    pipe = DividendPipeline(engine, client, store, settings, codes=codes)
    return pipe.run(start, end_date or dt.date.today().isoformat(),
                    limit=limit, order_desc=True)
