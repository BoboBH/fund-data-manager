"""申赎状态公告 pipeline(SubsPipeline): FC190090/100/110 解析落地
eid_fund_subs_ann(事件时序), 台账防重复。

与分红/经理变更 pipeline 同构, 本模块只实现申赎业务三件套:

1. PDF(基类 ensure_pdf): RAW 归档固定 document_pdf 域(与 pdf_backlog/dividend
   同域复用 ensure_bulletin_pdf)—— PDF_PATH 在盘直接读(零下载); 缺失且
   UPLOAD_INFO_ID 非空 → 下载三重校验归档登记回填(FC190 公告量大, 全量回溯
   下载是多夜任务, 由 limit/budget_min 护栏分夜推进); 无 PDF → text=None 走
   标题口径(LOW 占位);
2. 解析落地(process_doc): derive_action(标题+正文状态规则, 与 shareclass-
   enrich 共用 funddm/eid/subs_rules —— 单侧调优双侧生效)→ 按 UK(ANNOUNCE_
   DETAIL_ID, FUND_CODE) ODKU 幂等落地(重解析置信度/字段翻新不残留旧行)+
   DONE 台账同一事务原子(失败整体回滚, 无半落地状态)。本 pipeline 只承载
   事件时序原样解析结果: 份额表当前状态快照(SUBS_STATUS/SUBS_STATUS_DATE/
   MAX_PURCHASE)归 ETL 统一处理层/shareclass-enrich 维护, 不在此直写;
3. 台账(基类): eid_process_log(PROCESS_TYPE='subs_parse',
   TARGET_ID=CAST(UPLOAD_INFO_DETAIL_ID AS CHAR)) ODKU, FAILED 下轮重试。

语义门禁: derive_action 返回 None 的公告(FC190100"调整大额"方向不明 /
FC190090 纯开放赎回)不产事件行 —— 不冒标; 台账 DONE 留痕(noevent)防每轮
重扫, 不静默丢失(运维可按 DETAIL LIKE 'noevent%' 补查)。

流程编排(扫描反连接台账防重/排序/limit/逐份独立事务+失败隔离/批次终态/统计)
由基类 DocumentPipeline.run 承担。limit 不下推 SQL(gaiyao/manager_change 型
口径): announcements 记窗口全量, limit 只截断待处理清单 —— DONE 行不占名额,
大回溯积压可整批推进; order_desc=True 最新优先(部分处理时每只基金的最新状态
先落地)。

subs_pipeline(...) 为兼容薄封装: {"status", "announcements", "processed",
"failed", "skipped_done", "error", "events", "high", "medium", "low",
"noevent"}。大范围回溯建议按月切片(--start/--end 显式起止)控制单窗口体量
—— 扫描有上界收口, 任意方向逐月推进窗互斥不漏行。
"""
from __future__ import annotations

import datetime as dt
import logging

from sqlalchemy.dialects.mysql import insert

from funddm.db.models import t_subs_ann
from funddm.eid.subs_rules import SUBS_REPORT_CODES, derive_action
from funddm.pipelines.document_base import DocumentPipeline

log = logging.getLogger("funddm.pipelines.subs")

PROCESS_TYPE = "subs_parse"     # 台账处理类型
DOMAIN = "document_pdf"         # RAW 归档域(与 pdf_backlog/dividend 同域)
BATCH_DOMAIN = "subs_pipeline"  # 批次域独立(BATCH_ID=<date>_<domain>_<seq>
                                # 限 32 字符, 长域名会 1406 截断报错)

# ODKU 更新列(不含 UK 列 ANNOUNCE_DETAIL_ID/FUND_CODE)
_UPDATES = ["FUND_SHORT_NAME", "REPORT_CODE", "ACTION_TYPE", "ANNOUNCE_DATE",
            "EFFECT_DATE", "MAX_PURCHASE", "CONFIDENCE", "PARSE_NOTE"]


class SubsPipeline(DocumentPipeline):
    """FC190 申赎状态公告: 基类负责扫描/台账/PDF 确保/失败隔离, 本类只做
    状态规则解析 + 事件落地。fund_codes 定向基金码(可多个, 定向补数/测试用;
    缺省 None 全市场)。"""

    ledger_type = PROCESS_TYPE
    domain = DOMAIN                  # RAW 归档固定 document_pdf 域
    batch_domain = BATCH_DOMAIN      # 批次域独立
    success_key = "processed"
    summary_keys = ("events", "high", "medium", "low", "noevent")  # 预置 0

    def __init__(self, engine, client, store, settings,
                 fund_codes: list[str] | None = None):
        super().__init__(engine, client, store, settings)
        # scope 寻址键: 列表预排序(dao 侧 sort_keys 只排 dict 键, list 序敏感)
        self.fund_codes = sorted(fund_codes) if fund_codes else []

    def scan_rows(self, start_date: str, end_date: str, limit: int | None) -> list[dict]:
        # limit 不下推 SQL: announcements 记窗口全量, limit 只截断待处理清单
        # (基类做) —— DONE 行不占 limit 名额(大回溯积压可整批推进); end_date
        # 透传上界收口窗口(前向逐月推进窗互斥, 不再结构性漏早月行)。
        return self._scan_bulletins(list(SUBS_REPORT_CODES), start_date, end_date,
                                    fund_codes=self.fund_codes or None)

    def batch_scope(self, start_date: str, limit: int | None) -> dict:
        return {"fund_codes": self.fund_codes, "start": start_date, "limit": limit}

    def skip_doc(self, row: dict) -> str | None:
        """无 FUND_CODE 公告(公司级/索引行缺基金码, 实证 1705629 等 4 条/日):
        事件表 FUND_CODE NOT NULL 永不可落地 → 预检跳过, 不走 FAILED 每日重试
        循环(2026-12-23 缺陷修复)。"""
        if not row.get("FUND_CODE"):
            return f"无FUND_CODE rc={row['REPORT_CODE']} {row['REPORT_NAME'][:60]}"
        return None

    def process_doc(self, row: dict, text: str | None) -> dict:
        """申赎业务: derive_action → UK ODKU 落地 eid_fund_subs_ann + DONE 台账
        (同事务原子)。语义不明(None)不产行, DONE(noevent) 留痕。返回 stats 摘要。"""
        parsed = derive_action(row["REPORT_CODE"], row["REPORT_NAME"], text)
        udid = str(row["ANNOUNCE_DETAIL_ID"])
        pdf_flag = f"pdf:{'有' if row.get('PDF_PATH') else '无'}"
        if parsed is None:  # 调整大额/纯赎回开放等: 不冒标, 台账留痕防重扫
            with self.engine.begin() as c:
                self._ledger(c, udid, "DONE",
                             f"noevent rc={row['REPORT_CODE']} {pdf_flag} "
                             f"{row['REPORT_NAME'][:80]}")
            return {"noevent": 1}
        landing = {"ANNOUNCE_DETAIL_ID": row["ANNOUNCE_DETAIL_ID"],
                   "FUND_CODE": row["FUND_CODE"],
                   "FUND_SHORT_NAME": row.get("FUND_SHORT_NAME"),
                   "REPORT_CODE": row["REPORT_CODE"],
                   "ACTION_TYPE": parsed["ACTION_TYPE"],
                   "ANNOUNCE_DATE": row.get("UPLOAD_DATE"),
                   "EFFECT_DATE": parsed["EFFECT_DATE"],
                   "MAX_PURCHASE": parsed["MAX_PURCHASE"],
                   "CONFIDENCE": parsed["CONFIDENCE"],
                   "PARSE_NOTE": parsed["PARSE_NOTE"]}
        conf = parsed["CONFIDENCE"].lower()
        with self.engine.begin() as c:  # 落地 + DONE 同事务: 任一异常整体回滚
            stmt = insert(t_subs_ann).values(**landing)
            c.execute(stmt.on_duplicate_key_update(
                **{k: stmt.inserted[k] for k in _UPDATES}))
            self._ledger(c, udid, "DONE",
                         f"{conf} action={parsed['ACTION_TYPE']} "
                         f"limit={parsed['MAX_PURCHASE']} date={parsed['EFFECT_DATE']} "
                         f"{pdf_flag}")
        return {"events": 1, conf: 1}


def subs_pipeline(engine, client, store, settings, days: int = 7,
                  start_date: str | None = None,
                  end_date: str | None = None,
                  limit: int | None = None,
                  fund_codes: list[str] | None = None) -> dict:
    """申赎状态pipeline(兼容薄封装): 扫描近 N 天(或显式 start~end 窗口)
    FC190090/FC190100/FC190110 公告(台账防重复, FAILED 下轮重试)→逐份确保
    PDF 已下载/复用→derive_action 状态规则→UK ODKU 落地 eid_fund_subs_ann
    事件时序→台账 DONE。end_date 缺省今日; limit 截断待处理清单(最新优先,
    分夜跑); 语义不明公告只记台账; fund_codes 定向基金码(定向补数, 缺省全
    市场)。大范围回溯按月切片(--start/--end 显式起止)。"""
    start = start_date or (dt.date.today() - dt.timedelta(days=days)).isoformat()
    pipe = SubsPipeline(engine, client, store, settings, fund_codes=fund_codes)
    return pipe.run(start, end_date or dt.date.today().isoformat(),
                    limit=limit, order_desc=True)
