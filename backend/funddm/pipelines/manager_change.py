"""经理变更公告 pipeline(ManagerChangePipeline): FC100050 解析落地
eid_fund_manager_change_ann, 台账防重复。

与分红 pipeline(DividendPipeline)同构, 本模块只实现经理变更业务三件套:

1. PDF(基类 ensure_pdf): RAW 归档固定 document_pdf 域(与 pdf_backlog/dividend
   同域复用 ensure_bulletin_pdf)—— PDF_PATH 在盘直接读(零下载); 缺失且
   UPLOAD_INFO_ID 非空 → 下载三重校验归档登记回填; 无 PDF → text=None 走
   仅标题 LOW 占位行(code 门禁恒产 ≥1 行, 不静默丢失);
2. 解析落地(process_doc): parse_manager_change(表格 新任/离任基金经理姓名
   标签 + 散文 聘任/解聘/不再担任 双路, 多经理顿号分隔)→ 按 UK(ANNOUNCE_
   DETAIL_ID, FUND_CODE) 先删后插(同公告同基金重解析幂等, 置信度升级不残留
   旧行)+ DONE 台账同一事务原子; HIGH 且 IN_MANAGERS 非空 → 派生
   eid_fund_info.MANAGER_NAME 现任经理快照(留任共同经理+新任顿号合并; 无
   共同管理证据时与既有快照并集, 不丢已知在任经理), 且仅当本行是该基金最新
   HIGH 新任公告(窗口内存在更新的 HIGH IN 行则不覆盖) —— 处理序无关;
3. 台账(基类): eid_process_log(PROCESS_TYPE='manager_change_parse',
   TARGET_ID=CAST(UPLOAD_INFO_DETAIL_ID AS CHAR)) ODKU, FAILED 下轮重试。

流程编排(扫描反连接台账防重/排序/limit/逐份独立事务+失败隔离/批次终态/统计)
由基类 DocumentPipeline.run 承担。limit 不下推 SQL(gaiyao 型口径):
announcements=窗口全量, limit 只截断待处理清单 —— 经理变更公告量小(月级个
位数), 大回溯时 DONE 行不应占 limit 名额。

manager_change_pipeline(...) 为兼容薄封装: {"status", "announcements",
"processed", "failed", "skipped_done", "error", "rows", "high", "medium",
"low", "snapshot"}; order_desc=True 最新优先。大范围回溯建议按月切片
(--start 逐月推进)控制单窗口体量。
"""
from __future__ import annotations

import datetime as dt
import logging

import sqlalchemy as sa

from funddm.db.dao import insert_rows
from funddm.db.models import t_fund_info, t_manager_change
from funddm.eid.manager_change_parser import parse_manager_change
from funddm.pipelines.document_base import DocumentPipeline

log = logging.getLogger("funddm.pipelines.manager_change")

PROCESS_TYPE = "manager_change_parse"   # 台账处理类型
DOMAIN = "document_pdf"                 # RAW 归档域(与 pdf_backlog/dividend 同域)
BATCH_DOMAIN = "manager_change"         # 批次域独立(BATCH_ID=<date>_<domain>_<seq>
                                        # 限 32 字符, 长域名会 1406 截断报错)
REPORT_CODE = "FC100050"                # 基金经理变更公告


class ManagerChangePipeline(DocumentPipeline):
    """FC100050 经理变更公告: 基类负责扫描/台账/PDF 确保/失败隔离, 本类只做
    经理变更业务。"""

    ledger_type = PROCESS_TYPE
    domain = DOMAIN                  # RAW 归档固定 document_pdf 域
    batch_domain = BATCH_DOMAIN      # 批次域独立
    success_key = "processed"
    summary_keys = ("rows", "high", "medium", "low", "snapshot")  # 预置 0

    def scan_rows(self, start_date: str, end_date: str, limit: int | None) -> list[dict]:
        # limit 不下推 SQL: announcements 记窗口全量, limit 只截断待处理清单
        # (基类做) —— DONE 行不占 limit 名额(大回溯积压可整批推进)。
        return self._scan_bulletins([REPORT_CODE], start_date)

    def batch_scope(self, start_date: str, limit: int | None) -> dict:
        return {"start": start_date, "limit": limit}

    def process_doc(self, row: dict, text: str | None) -> dict:
        """经理变更业务: parse_manager_change → UK 先删后插 + (HIGH 新任)
        fund_info 快照派生 + DONE 台账(同事务原子)。返回 stats 摘要 dict。"""
        parsed = parse_manager_change(text, row["REPORT_NAME"])
        ann_row = {"ANNOUNCE_DETAIL_ID": row["ANNOUNCE_DETAIL_ID"],
                   "FUND_CODE": row["FUND_CODE"],
                   "FUND_SHORT_NAME": row.get("FUND_SHORT_NAME"),
                   "ANNOUNCE_DATE": row.get("UPLOAD_DATE"),
                   "CHANGE_DATE": parsed["CHANGE_DATE"],
                   "OUT_MANAGERS": parsed["OUT_MANAGERS"],
                   "IN_MANAGERS": parsed["IN_MANAGERS"],
                   "CONFIDENCE": parsed["CONFIDENCE"],
                   "PARSE_NOTE": parsed["PARSE_NOTE"]}
        conf = parsed["CONFIDENCE"].lower()
        updates = ["FUND_SHORT_NAME", "ANNOUNCE_DATE", "CHANGE_DATE", "OUT_MANAGERS",
                   "IN_MANAGERS", "CONFIDENCE", "PARSE_NOTE"]
        with self.engine.begin() as c:  # 落地+快照+DONE 同事务: 任一异常整体回滚
            c.execute(sa.text("DELETE FROM eid_fund_manager_change_ann "
                              "WHERE ANNOUNCE_DETAIL_ID=:a AND FUND_CODE=:f"),
                      {"a": row["ANNOUNCE_DETAIL_ID"], "f": row["FUND_CODE"]})
            insert_rows(c, t_manager_change, [ann_row], updates)
            snapshot = False
            if parsed["CONFIDENCE"] == "HIGH" and parsed["IN_MANAGERS"]:
                snapshot = self._derive_manager_snapshot(c, row, parsed)
            self._ledger(c, str(row["ANNOUNCE_DETAIL_ID"]), "DONE",
                         f"{conf} in={parsed['IN_MANAGERS']} out={parsed['OUT_MANAGERS']} "
                         f"pdf:{'有' if row.get('PDF_PATH') else '无'}")
        return {"rows": 1, conf: 1, "snapshot": 1 if snapshot else 0}

    def _derive_manager_snapshot(self, conn, row: dict, parsed: dict) -> bool:
        """现任经理快照派生(eid_fund_info.MANAGER_NAME, 顿号多值对齐 master
        PORTFOLIO_MANAGER 约定)。仅 HIGH 新任行且为该基金最新 HIGH IN 公告时
        写(存在更新 HIGH IN 行则本行是旧闻, 不覆盖)。名单=留任共同经理+新任
        (增聘表格显式给出共同管理名单); 无共同管理证据时与既有快照并集保序,
        不丢已知在任经理。"""
        detail_id, fund_code = row["ANNOUNCE_DETAIL_ID"], row["FUND_CODE"]
        ann_date = row.get("UPLOAD_DATE")
        newer = conn.execute(sa.text(
            "SELECT COUNT(*) FROM eid_fund_manager_change_ann "
            "WHERE FUND_CODE=:f AND CONFIDENCE='HIGH' AND IN_MANAGERS IS NOT NULL "
            "AND NOT (ANNOUNCE_DETAIL_ID=:a) AND "
            "(ANNOUNCE_DATE > :d OR (ANNOUNCE_DATE = :d AND ANNOUNCE_DETAIL_ID > :a))"),
            {"f": fund_code, "a": detail_id, "d": ann_date}).scalar()
        if newer:
            return False
        in_names = [n for n in (parsed["IN_MANAGERS"] or "").split("、") if n]
        co_names = [n for n in (parsed.get("CO_MANAGERS") or "").split("、") if n]
        roster: list[str] = []
        if co_names:  # 增聘表格显式给出全部在任名单: 留任+新任即权威名单
            roster = co_names + in_names
        else:         # 无共同管理证据: 既有快照在前(保序) + 新任追加, 不丢已知在任
            cur = conn.execute(sa.text("SELECT MANAGER_NAME FROM eid_fund_info "
                                       "WHERE FUND_CODE=:f"),
                               {"f": fund_code}).scalar_one_or_none()
            roster = [n for n in (cur or "").split("、") if n] + in_names
        merged: list[str] = []
        for n in roster:
            if n not in merged:
                merged.append(n)
        if not merged:
            return False
        conn.execute(sa.text("UPDATE eid_fund_info SET MANAGER_NAME=:m "
                             "WHERE FUND_CODE=:f"),
                     {"m": "、".join(merged)[:256], "f": fund_code})
        return True


def manager_change_pipeline(engine, client, store, settings, days: int = 7,
                            start_date: str | None = None,
                            limit: int | None = None) -> dict:
    """经理变更pipeline(兼容薄封装): 扫描近 N 天(或显式 start_date)FC100050
    经理变更公告(台账防重复, FAILED 下轮重试)→逐份确保 PDF 已下载/复用→解析→
    UK 先删后插 eid_fund_manager_change_ann→HIGH 新任行派生 fund_info 快照→
    台账 DONE。limit 截断待处理清单(最新优先, 分夜跑); 大范围回溯按月切片。"""
    start = start_date or (dt.date.today() - dt.timedelta(days=days)).isoformat()
    pipe = ManagerChangePipeline(engine, client, store, settings)
    return pipe.run(start, dt.date.today().isoformat(), limit=limit, order_desc=True)
