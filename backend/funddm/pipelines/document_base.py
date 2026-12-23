"""文档处理 pipeline 基类(模板方法): 扫描/台账防重/PDF确保/失败隔离/统计。

DocumentPipeline.run() 固定流程(子类只实现业务处理):

1. 扫描: 子类 scan_rows() 提供窗口内候选公告行, 反连接 eid_process_log
   (PROCESS_TYPE=ledger_type AND STATUS='DONE' AND TARGET_ID=
   CAST(UPLOAD_INFO_DETAIL_ID AS CHAR) COLLATE utf8mb4_general_ci)防重复 ——
   通常经基类 _scan_bulletins() 复用公共反连接 SQL(FAILED 不在 JOIN 条件内
   → 不置 DONE_SEEN → 下轮自动重扫重试); DONE 行计入 announcements 并以
   skipped_done 计数, 不处理;
2. 排序: 待处理清单按 (UPLOAD_DATE, ANNOUNCE_DETAIL_ID) 排序 ——
   order_desc=True 最新优先(既有 pipeline 缺省口径), False 最旧优先
   (limit 截断下保证老积压先清);
3. limit 截断待处理清单(分夜跑; 子类亦可在 SQL 侧截断, 如 dividend);
4. 预算保护: budget_min(分钟) —— 每份处理前检查已耗时, 超预算即停(正常收尾:
   status 仍 DONE, stats["budget_stop"]=True), 与 limit 同为体量护栏;
5. 逐份处理(每份独立事务 + 异常隔离): ensure_pdf() 共享 PDF 确保下载+归档+
   登记+PDF_PATH 回填并提取文本 → 子类 process_doc(row, text) 解析+落地+
   DONE 台账(自管事务, 落地与 DONE 同事务原子, 失败整体回滚无半落地状态);
   单份异常 → 台账 FAILED(独立事务补记) + failed 清单后继续, 不中止整批;
6. 批次簿记: 待处理非空才经 get_or_create_batch 建行(batch_domain), 收尾
   update_batch_cursor + finish_batch 终态(DONE 时 ERROR_MSG 记毒份清单,
   与 pdf_backlog 同口径); 扫描失败/批次级灾难 status=FAILED。

子类实现三件套 + 可选钩子:
- ledger_type:   台账 PROCESS_TYPE(eid_process_log.UK 一半, 每域一个);
- scan_rows():   候选公告行; 每行至少含 ANNOUNCE_DETAIL_ID/UPLOAD_INFO_ID,
                 FUND_CODE, REPORT_CODE, REPORT_NAME, UPLOAD_DATE, PDF_PATH,
                 DONE_SEEN(基类据此跳过 DONE), 通常经 _scan_bulletins();
- process_doc(): 单份业务(解析+落地+DONE 台账经 _ledger), 返回该份摘要
                 dict —— 数值键并入 stats(如 {"events": n}), 其余键忽略;
- domain:        RAW 归档域(RawStore 子目录 + eid_raw_fetch_catalog.DOMAIN);
- batch_domain:  批次域(eid_crawl_batch.DOMAIN, 缺省同 domain; dividend 的
                 RAW 固定 document_pdf 域而批次域独立, 故分开);
- success_key:   成功份数的 stats 键(缺省 "processed"; None 不计数 ——
                 dividend 旧版 stats 只有 events 总数无成功份数键);
- summary_keys:  stats 数值摘要键元组(预置 0, 零处理时键仍在 —— 旧版口径),
                 process_doc 返回的同名数值逐份累加;
- batch_scope(): 批次 scope dict(get_or_create_batch 按其寻址复用批次行,
                 内容须与旧版逐键一致, 否则同参重跑另建批次行, 清理/复用
                 口径漂移)。
"""
from __future__ import annotations

import abc
import datetime as dt
import logging
import time

import fitz
import sqlalchemy as sa
from sqlalchemy import bindparam
from sqlalchemy.dialects.mysql import insert

from funddm.collectors.document_pdf import ensure_bulletin_pdf
from funddm.db.dao import finish_batch, get_or_create_batch, update_batch_cursor
from funddm.db.models import t_process_log

log = logging.getLogger("funddm.pipelines.document_base")


class DocumentPipeline(abc.ABC):
    """文档处理 pipeline 基类: run() 为模板方法, 子类只实现业务处理。"""

    ledger_type: str = ""            # eid_process_log.PROCESS_TYPE(子类必给)
    domain: str = ""                 # RawStore 归档域(子类必给)
    batch_domain: str | None = None  # 批次域(eid_crawl_batch.DOMAIN), 缺省同 domain
    success_key: str | None = "processed"  # 成功份数 stats 键; None 不计数
    summary_keys: tuple = ()         # stats 数值摘要键(预置 0, process_doc 累加)

    def __init__(self, engine, client, store, settings):
        self.engine = engine
        self.client = client
        self.store = store
        self.settings = settings
        self._batch_id: str | None = None  # run() 建批次后回填, 供 ensure_pdf 登记

    # ---------- 子类必实现 ----------

    @abc.abstractmethod
    def scan_rows(self, start_date: str, end_date: str, limit: int | None) -> list[dict]:
        """候选公告行(反连接本 ledger_type 的 DONE 台账)。每行至少含
        ANNOUNCE_DETAIL_ID/UPLOAD_INFO_ID, FUND_CODE, REPORT_CODE, REPORT_NAME,
        UPLOAD_DATE, PDF_PATH, DONE_SEEN。start_date/end_date 为窗口起止, 子类
        应原样透传 _scan_bulletins(上界收口: 前向逐月推进窗不再吞掉后续月份;
        end_date=None 开放上界向后兼容)。limit 语义由子类定:
        SQL 侧截断(dividend: DONE 行计入 limit)或交基类截断待处理清单(gaiyao)。"""

    @abc.abstractmethod
    def process_doc(self, row: dict, text: str | None) -> dict:
        """单份业务: 解析 + 落地 + DONE 台账(self._ledger, 与落地同事务原子)。
        返回该份的摘要 dict(数值键并入 stats, 如 {"events": n}); 抛异常由
        run() 记 FAILED 台账后继续下一份。"""

    # ---------- 共享: 扫描 / 台账 / PDF 确保 ----------

    def _scan_bulletins(self, codes, start_date: str, end_date: str | None = None,
                        limit: int | None = None, *, require_uid: bool = False,
                        fund_codes: list[str] | None = None) -> list[dict]:
        """eid_bulletin 公共扫描: 窗口内(start~end 闭区间)REPORT_CODE IN codes
        的公告 LEFT JOIN DONE 台账(DONE_SEEN), UPLOAD_DATE DESC + UDID DESC 最新
        优先。end_date=None 开放上界(向后兼容); 显式上界收口窗口 —— 前向逐月
        推进时各窗互斥, 不再结构性漏早月行(倒走月窗全覆盖的前提)。limit 非
        None 时 SQL 侧截断(DONE 行计入 limit); require_uid 排除 UPLOAD_INFO_ID
        空行(无 PDF 可下, 永不可处理, gaiyao 口径); fund_codes 定向基金码。
        CAST 结果默认取连接排序规则(MySQL 8 为 utf8mb4_0900_ai_ci), 与表列
        general_ci 相撞报 1267 —— 显式 COLLATE 对齐(1267 实证)。"""
        sql = (
            "SELECT b.UPLOAD_INFO_DETAIL_ID ANNOUNCE_DETAIL_ID, "
            "b.UPLOAD_INFO_ID UPLOAD_INFO_ID, b.FUND_ID FUND_ID, "
            "b.XBRL_INSTANCE_ID XBRL_INSTANCE_ID, b.XBRL_PATH XBRL_PATH, "
            "b.FUND_CODE FUND_CODE, b.FUND_SHORT_NAME FUND_SHORT_NAME, "
            "b.REPORT_CODE REPORT_CODE, b.REPORT_NAME REPORT_NAME, "
            "b.UPLOAD_DATE UPLOAD_DATE, b.PDF_PATH PDF_PATH, "
            "(pl.ID IS NOT NULL) DONE_SEEN "
            "FROM eid_bulletin b LEFT JOIN eid_process_log pl "
            "ON pl.PROCESS_TYPE = :ptype AND pl.STATUS = 'DONE' "
            "AND pl.TARGET_ID = CAST(b.UPLOAD_INFO_DETAIL_ID AS CHAR) "
            "COLLATE utf8mb4_general_ci "
            "WHERE b.REPORT_CODE IN :codes AND b.UPLOAD_DATE >= :start{end}"
            "{uid}{fund} ORDER BY b.UPLOAD_DATE DESC, "
            "b.UPLOAD_INFO_DETAIL_ID DESC{lim}")
        sql = sql.format(
            end=" AND b.UPLOAD_DATE <= :end" if end_date else "",
            uid=" AND b.UPLOAD_INFO_ID IS NOT NULL" if require_uid else "",
            fund=" AND b.FUND_CODE IN :fcs" if fund_codes else "",
            lim=" LIMIT :lim" if limit is not None else "")
        stmt = sa.text(sql).bindparams(bindparam("codes", expanding=True))
        if fund_codes:
            stmt = stmt.bindparams(bindparam("fcs", expanding=True))
        params: dict = {"codes": list(codes), "start": start_date,
                        "ptype": self.ledger_type}
        if end_date:
            params["end"] = end_date
        if fund_codes:
            params["fcs"] = list(fund_codes)
        if limit is not None:
            params["lim"] = max(0, limit)
        with self.engine.connect() as conn:
            rows = conn.execute(stmt, params).mappings().all()
        return [dict(r) for r in rows]  # dict 化: ensure_pdf 需回写 row["PDF_PATH"]

    def batch_scope(self, start_date: str, limit: int | None) -> dict:
        """批次 scope(get_or_create_batch 寻址键, 键序无关 —— dao 侧 sort_keys)。
        子类覆盖时须与旧版逐键一致, 否则同参重跑另建批次行, 漂移清理/复用口径。"""
        return {"start": start_date, "limit": limit}

    def _ledger(self, conn, target: str, status: str, detail: str | None = None) -> None:
        """台账 ODKU: (PROCESS_TYPE, TARGET_ID) 唯一, 重处理翻新 STATUS/DETAIL。"""
        stmt = insert(t_process_log).values(
            PROCESS_TYPE=self.ledger_type, TARGET_ID=target, STATUS=status, DETAIL=detail)
        conn.execute(stmt.on_duplicate_key_update(STATUS=status, DETAIL=detail))

    def prefer_xbrl(self, row: dict) -> bool:
        """XBRL 优先钩子(2026-12-20): True = 该行跳过 ensure_pdf 预取(XBRL 路由
        单请求即可解析, 省一半请求)。子类 XBRL 路由失败需 PDF 时, 在 process_doc
        内自行补调 ensure_pdf(row)。默认 False(保持旧流程)。"""
        return False

    def skip_doc(self, row: dict) -> str | None:
        """预检跳过钩子(2026-12-23): 返回原因串 = 该份结构性不可处理 → 不经
        ensure_pdf/process_doc 直接跳过, 台账 DONE("skip: 原因") 留痕防重扫
        (noevent 同口径, 不产 FAILED 重试循环), stats["skipped_precheck"] 计数
        (键仅在有跳过时出现)。默认 None(不跳过, 保持旧流程)。适用: 源行缺
        关键列(如 subs 无 FUND_CODE 撞落地表 NOT NULL)等永不可处理份。"""
        return None

    def ensure_pdf(self, row: dict) -> tuple[str | None, str | None]:
        """确保单份公告 PDF 已归档, 返回 (RAW 相对路径, 全文文本)。

        PDF_PATH 已有且文件在盘 → 直接读盘复用(零下载, 路径=既有 PDF_PATH);
        缺失且 UPLOAD_INFO_ID 非空 → ensure_bulletin_pdf 下载 → 三重校验(魔数/
        体积/fitz, 失败重下 1 次) → RawStore 归档 <domain>/<UDID>.pdf →
        eid_raw_fetch_catalog 登记 → 回填 eid_bulletin.PDF_PATH(登记+回填同一
        事务: 后续解析失败不丢已下载件), row["PDF_PATH"] 同步刷新(子类可据此
        判 'pdf 有/无'); UPLOAD_INFO_ID 空(且无在盘件) → (None, None), 调用方
        走标题规则兜底。校验仍失败抛 BadPdfError(外层记 FAILED, 下轮重试)。"""
        udid = row["ANNOUNCE_DETAIL_ID"]
        content, rel_path = ensure_bulletin_pdf(
            self.engine, self.client, self.store, self.settings, self._batch_id,
            udid, row.get("UPLOAD_INFO_ID"), row.get("UPLOAD_DATE"),
            stem=str(udid), pdf_path=row.get("PDF_PATH"), domain=self.domain)
        if rel_path:
            row["PDF_PATH"] = rel_path  # 下载/复用结果回写, 子类可见
        if content is None:
            return None, None
        return rel_path, _pdf_text(content)

    # ---------- 模板方法 ----------

    def run(self, start_date: str, end_date: str, limit: int | None = None,
            order_desc: bool = False, budget_min: int | None = None) -> dict:
        """模板方法: 扫描(台账防重) → 排序 → limit → 预算护栏 → 逐份(确保 PDF →
        子类业务 → DONE 台账) → 单份异常 FAILED 隔离 → 批次终态。
        start_date/end_date 为扫描窗口(经子类 scan_rows 透传 _scan_bulletins
        起止界); order_desc=True 最新优先;
        budget_min 为时间预算(分钟), 超出即停(正常收尾)。返回 stats:
        {"status", "announcements": 窗口公告数, <success_key>: 成功份数,
        "failed": [(UDID, 错误摘要)...], "skipped_done": DONE 跳过数, "error",
        "budget_stop"(超预算时), "skipped_precheck"(skip_doc 命中时),
        **process_doc 数值摘要}。"""
        stats: dict = {"status": "DONE", "announcements": 0, "failed": [],
                       "skipped_done": 0, "error": None}
        if self.success_key:
            stats[self.success_key] = 0
        for k in self.summary_keys:  # 预置 0: 与旧版一致, 零处理时键仍在
            stats[k] = 0
        t0 = time.monotonic()
        budget_sec = None if budget_min is None else max(0, budget_min) * 60
        try:
            rows = self.scan_rows(start_date, end_date, limit)
        except Exception as e:  # noqa: BLE001 — 扫描失败无方可处理, 折叠为 FAILED
            log.exception("%s scan failed", self.domain)
            stats.update(status="FAILED", error=str(e)[:1000])
            return stats
        stats["announcements"] = len(rows)
        pending = [r for r in rows if not r.get("DONE_SEEN")]
        stats["skipped_done"] = len(rows) - len(pending)
        pending.sort(key=lambda r: (r.get("UPLOAD_DATE") or dt.date.min,
                                    r.get("ANNOUNCE_DETAIL_ID") or 0),
                     reverse=order_desc)
        if limit is not None:
            pending = pending[:max(0, limit)]
        if not pending:
            return stats
        batch = None
        n_ok = n_bad = 0  # 成功/失败份数(批次簿记口径: 不含预算停下的未处理份)
        try:
            with self.engine.begin() as c:
                batch = get_or_create_batch(c, self.batch_domain or self.domain,
                                            self.batch_scope(start_date, limit))
            self._batch_id = batch["BATCH_ID"]
            for row in pending:
                if budget_sec is not None and time.monotonic() - t0 >= budget_sec:
                    stats["budget_stop"] = True  # 预算护栏: 剩余份留待下轮
                    break
                udid = str(row["ANNOUNCE_DETAIL_ID"])
                try:
                    reason = self.skip_doc(row)
                    if reason is not None:  # 结构性不可处理: DONE 留痕防重扫
                        with self.engine.begin() as c:
                            self._ledger(c, udid, "DONE", f"skip: {reason}"[:1000])
                        stats["skipped_precheck"] = stats.get("skipped_precheck", 0) + 1
                        continue
                    if self.prefer_xbrl(row):
                        text = None  # XBRL 优先: 不预取 PDF(单请求解析; 回退时子类自补)
                    else:
                        _, text = self.ensure_pdf(row)
                    summary = self.process_doc(row, text) or {}
                    n_ok += 1
                    if self.success_key:
                        stats[self.success_key] += 1
                    for k, v in summary.items():  # 数值摘要并入 stats(如 events)
                        if isinstance(v, (int, float)) and not isinstance(v, bool):
                            stats[k] = stats.get(k, 0) + v
                except Exception as e:  # noqa: BLE001 — 单份失败不中止: FAILED 后继续
                    n_bad += 1
                    log.exception("%s %s failed", self.domain, udid)
                    stats["failed"].append((udid, str(e)[:200]))
                    try:
                        with self.engine.begin() as c:
                            self._ledger(c, udid, "FAILED", str(e)[:1000])
                    except Exception:  # noqa: BLE001 — FAILED 补记失败不掩盖原错误
                        log.exception("%s ledger FAILED write %s", self.domain, udid)
        except Exception as e:  # noqa: BLE001 — 批次/连接级整体灾难, 置 FAILED
            stats.update(status="FAILED", error=str(e)[:1000])
            log.exception("%s pipeline aborted", self.domain)
        finally:
            if batch is not None:  # 批次终态: DONE+毒份清单 / FAILED+灾难摘要
                if stats["failed"] and stats["status"] == "DONE":
                    note = "; ".join(f"{u}: {m}" for u, m in stats["failed"])
                    stats["error"] = f"failed announcements: {note[:900]}"
                try:
                    with self.engine.begin() as c:
                        update_batch_cursor(c, batch["BATCH_ID"], None,
                                            rows_done=n_ok, requests_done=n_ok + n_bad)
                        finish_batch(c, batch["BATCH_ID"], stats["status"], stats["error"])
                except Exception:  # noqa: BLE001 — 终态写失败不外抛、不掩盖原结果
                    log.exception("finish failed for batch %s", batch["BATCH_ID"])
        return stats


def _pdf_text(content: bytes | None) -> str | None:
    """PDF 字节 → 全文文本; 无字节/解析失败返回 None(调用方标题规则兜底)。"""
    if not content:
        return None
    try:
        with fitz.open(stream=content, filetype="pdf") as doc:
            return "\n".join(pg.get_text() for pg in doc)
    except Exception:  # noqa: BLE001 — 损坏件文本层不可得, 不致命
        log.exception("pdf text extract fail")
        return None
