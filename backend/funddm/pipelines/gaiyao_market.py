"""gaiyao-market: 市场全量概要解析 pipeline(GaiyaoPipeline, 台账防重复, 分夜跑可配)。

与单基金 gaiyao_refresh(索引→按份额分组→下载)互补: 本 pipeline 不发索引请求,
直接扫 eid_bulletin 近 N 天(或显式 start_date)FA010070/FA010080 概要公告
(全市场; fund_codes 可定向补数), 逐份:

1. PDF(基类 ensure_pdf): PDF_PATH 已有且文件在盘 → 直接读取不重下; 悬空/为空
   → instance_show_pdf_id.do?instanceid=UPLOAD_INFO_ID(单参数, 实证带
   uploadInfoDetailId 反被 404)下载 → 三重校验(魔数/体积/fitz, 失败重下 1 次)
   → RawStore 存 gaiyao_market/<UDID>.pdf + eid_raw_fetch_catalog 登记
   → 回填 eid_bulletin.PDF_PATH(与 pdf_backlog 同口径);
2. 文本(基类提取): fitz 全文 → 少于 10 字符视为扫描件(图像 PDF):
   台账 DONE + DETAIL='image pdf', 不重试;
3. 解析落地(process_doc): parse_gaiyao → apply_gaiyao_result(main_code=公告
   FUND_CODE, fid=公告 FUND_ID) —— 份额费率 + 家族字段一次落地, 与 DONE 台账
   同事务原子(失败整体回滚, 无半落地状态);
4. 台账(基类): eid_process_log(PROCESS_TYPE='gaiyao_parse',
   TARGET_ID=CAST(UPLOAD_INFO_DETAIL_ID AS CHAR)) 唯一键 ODKU。

流程编排(扫描反连接台账防重/排序/limit/逐份独立事务+失败隔离/批次终态/统计)
由基类 DocumentPipeline.run 承担, 本模块只实现概要业务三件套:

- scan_rows: _scan_bulletins(GAIYAO_CODES, require_uid=True, fund_codes=...),
  UPLOAD_INFO_ID 空 = 无 PDF 可下, 永不可处理, 排除; limit 不下推 SQL ——
  旧版口径: announcements=窗口全量, skipped_done=窗口全 DONE, limit 只截断
  待处理清单(基类做);
- batch_scope: {"days","start","limit"} 与旧版逐键一致(同参重跑复用同批次行);
- success_key='parsed'(stats 键与旧版一致)。

gaiyao_market_pipeline(...) 为兼容薄封装(参数与 stats 键不变:
{"status", "announcements", "parsed", "failed", "skipped_done", "error"}),
以 order_desc=True(旧版扫描序 UPLOAD_DATE DESC 最新优先)执行。
"""
from __future__ import annotations

import datetime as dt
import logging

from funddm.collectors.gaiyao import GAIYAO_CODES, apply_gaiyao_result
from funddm.eid.gaiyao_parser import parse_gaiyao
from funddm.pipelines.document_base import DocumentPipeline

log = logging.getLogger("funddm.pipelines.gaiyao_market")

PROCESS_TYPE = "gaiyao_parse"  # 台账处理类型(其他处理域按自定类型复用同表)
DOMAIN = "gaiyao_market"       # RAW 归档域 + 批次 DOMAIN
_MIN_TEXT = 10                 # 文字层阈值: 少于该字符数视为扫描件(DONE 不重试)


class GaiyaoPipeline(DocumentPipeline):
    """市场全量概要解析: 基类负责扫描/台账/PDF 确保/失败隔离, 本类只做概要业务。"""

    ledger_type = PROCESS_TYPE
    domain = DOMAIN               # RAW 归档域 + 批次域(gaiyao_market)
    success_key = "parsed"        # stats 键与旧版 gaiyao_market_pipeline 一致

    def __init__(self, engine, client, store, settings,
                 fund_codes: list[str] | None = None, days: int = 7):
        super().__init__(engine, client, store, settings)
        self.fund_codes = list(fund_codes) if fund_codes else None
        self.days = days  # 仅用于批次 scope 复现旧版寻址键

    def scan_rows(self, start_date: str, end_date: str, limit: int | None) -> list[dict]:
        # limit 不下推 SQL: 旧版口径 announcements/skipped_done 记窗口全量,
        # limit 只截断待处理清单(基类做); end_date 透传上界收口窗口。
        return self._scan_bulletins(GAIYAO_CODES, start_date, end_date,
                                    require_uid=True, fund_codes=self.fund_codes)

    def batch_scope(self, start_date: str, limit: int | None) -> dict:
        # 与旧版 get_or_create_batch scope 逐键一致(同参重跑复用同批次行)
        return {"days": self.days, "start": start_date, "limit": limit}

    def process_doc(self, row: dict, text: str | None) -> dict:
        """概要业务: 扫描件 DONE 收口 / parse_gaiyao → apply_gaiyao_result 落地
        + DONE 台账(同事务原子)。摘要经台账 DETAIL 留痕, 无数值并项。"""
        udid = str(row["ANNOUNCE_DETAIL_ID"])
        if text is None:  # 理论不可达(扫描已排除 UPLOAD_INFO_ID 空): 保守按失败重试
            raise ValueError(f"pdf text unavailable udid={udid}")
        if len(text.strip()) < _MIN_TEXT:  # 扫描件: 无文字层, DONE 收口不重试
            with self.engine.begin() as c:
                self._ledger(c, udid, "DONE", "image pdf")
            return {}
        doc = parse_gaiyao(text)
        with self.engine.begin() as c:  # 落地 + DONE 原子: 任一异常整体回滚
            applied = apply_gaiyao_result(c, doc, main_code=row["FUND_CODE"],
                                          fid=row["FUND_ID"],
                                          ann_id=row["ANNOUNCE_DETAIL_ID"])
            detail = f"code={applied['class_code']}" if applied["class_code"] else "no code"
            self._ledger(c, udid, "DONE", detail)
        return {}


def gaiyao_market_pipeline(engine, client, store, settings, days: int = 7,
                           start_date: str | None = None,
                           end_date: str | None = None, limit: int | None = None,
                           fund_codes: list[str] | None = None) -> dict:
    """市场全量概要解析(兼容薄封装): 扫描近 N 天(或显式 start~end 窗口)概要
    公告(台账防重复)→逐份下载/复用 PDF→解析→落地→台账。start_date 缺省
    today-days 回推, end_date 缺省今日; limit 截断待处理清单(最新优先, 分夜跑);
    fund_codes 定向基金码(补数/测试, 缺省全市场)。单份失败记 FAILED 台账 +
    failed 清单后继续, 不中止整批。"""
    start = start_date or (dt.date.today() - dt.timedelta(days=days)).isoformat()
    pipe = GaiyaoPipeline(engine, client, store, settings,
                          fund_codes=fund_codes, days=days)
    return pipe.run(start, end_date or dt.date.today().isoformat(),
                    limit=limit, order_desc=True)
