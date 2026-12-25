"""经理变更公告 pipeline(ManagerChangePipeline): FC100050 双源解析落地
eid_fund_manager_change_ann, 台账防重复。

与分红 pipeline(DividendPipeline)同构, 本模块只实现经理变更业务三件套:

1. PDF(基类 ensure_pdf): RAW 归档固定 document_pdf 域(与 pdf_backlog/dividend
   同域复用 ensure_bulletin_pdf)—— PDF_PATH 在盘直接读(零下载); 缺失且
   UPLOAD_INFO_ID 非空 → 下载三重校验归档登记回填; 归档契约不变(审计回溯与
   PDF 回退共用);
2. 解析落地(process_doc, 双源: XBRL 优先 + PDF 回退):
   - XBRL 源(_ensure_xbrl_html): 公告行 XBRL_PATH 在盘直接读(零下载, xbrl_
     backlog 归档件); 否则 XBRL_INSTANCE_ID(搜索 JSON idStr, 非 PDF 行才有)
     非空时下载 instance_html_view.do?instanceid=<iid>&uploadInfoDetailId=<
     udid>(与 xbrl_backlog 同参数形状, 归档 xbrl_instance/<iid>.html+登记+
     回填 XBRL_PATH, 重跑零下载)。内容校验=HTTP 200+≥1024B+经理变更表格标记
     (404 页 ~1KB 会过体积线, 标记线必须有)。
     实证注记(2026-12-19 探针, 3 请求封顶): instance_html_view.do?instanceid=
     UPLOAD_INFO_ID → HTTP 404(uid 非该端点 id 空间); 直连 /xbrl/REPORT/HTML/
     2026/FC100050/CN_50020000_002656_FC100050_20260001/... → 200 结构化
     XHTML, 但该 URL 需 管理人代码+年度序号 两段, 公告行不含, 不可构造 ——
     故 XBRL 路由只走 XBRL_INSTANCE_ID(idStr) 参数形状(设计文档实测 246KB
     XHTML)。当前 FC100050 公告行 TABLE_NAME='PDF' 无 idStr → XBRL 源暂不
     触发, 全走 PDF 回退(SOURCE_KIND='PDF'); 待 XBRL 专区(indexXbrlData.json,
     公告类 idStr)接线回填 XBRL_INSTANCE_ID 后自动激活, 无需再改本模块。
   - 解析: parse_manager_change_xbrl(XBRL 三列模型 IN/OUT/OTHER, CONFIDENCE
     恒 HIGH)成功产段 → SOURCE_KIND='XBRL'; 无 XBRL 或解析不出段 → 回退
     parse_manager_change(PDF 文本)→ SOURCE_KIND='PDF'。多段变更(UK 约束
     一公告一基金一行)合并为一行: OUT/IN/OTHER 并集顿号, CHANGE_DATE 取首个
     非空, PARSE_NOTE 注明 多段xN —— 段级明细经 XBRL_PATH/PDF 回溯。
   - 按 UK(ANNOUNCE_DETAIL_ID, FUND_CODE) 先删后插(同公告同基金重解析幂等,
     置信度升级不残留旧行)+ DONE 台账同一事务原子; OTHER_MANAGERS=三列模型
     第三列(XBRL 共同管理列 / PDF CO_MANAGERS 同义映射); HIGH 且 IN_MANAGERS
     非空 → 派生 eid_fund_info.MANAGER_NAME 现任经理快照(留任共同经理+新任
     顿号合并; 无共同管理证据时与既有快照并集, 不丢已知在任经理), 且仅当本行
     是该基金最新 HIGH 新任公告(窗口内存在更新的 HIGH IN 行则不覆盖) ——
     处理序无关;
3. 台账(基类): eid_process_log(PROCESS_TYPE='manager_change_parse',
   TARGET_ID=CAST(UPLOAD_INFO_DETAIL_ID AS CHAR)) ODKU, FAILED 下轮重试。

存量 56 行(52 HIGH PDF 源)保留不动: 迁移默认 SOURCE_KIND='PDF'; 不强制回溯
重跑(重跑需 XBRL_INSTANCE_ID, 现公告行无该列值, 无 XBRL 数据可比对)。

流程编排(扫描反连接台账防重/排序/limit/逐份独立事务+失败隔离/批次终态/统计)
由基类 DocumentPipeline.run 承担。limit 不下推 SQL(gaiyao 型口径):
announcements=窗口全量, limit 只截断待处理清单 —— 经理变更公告量小(月级个
位数), 大回溯时 DONE 行不应占 limit 名额。

manager_change_pipeline(...) 为兼容薄封装: {"status", "announcements",
"processed", "failed", "skipped_done", "error", "rows", "high", "medium",
"low", "snapshot"}; order_desc=True 最新优先。大范围回溯建议按月切片
(--start/--end 显式起止)控制单窗口体量 —— 扫描有上界收口, 任意方向逐月
推进窗互斥不漏行。
"""
from __future__ import annotations

import datetime as dt
import logging

import sqlalchemy as sa

from funddm.collectors.document_pdf import _register
from funddm.db.dao import insert_rows
from funddm.db.models import t_fund_info, t_manager_change
from funddm.eid.endpoints import ENDPOINTS
from funddm.eid.manager_change_parser import parse_manager_change
from funddm.eid.xbrl_manager_parser import (looks_like_manager_xbrl,
                                            parse_manager_change_xbrl)
from funddm.pipelines.document_base import DocumentPipeline

log = logging.getLogger("funddm.pipelines.manager_change")

PROCESS_TYPE = "manager_change_parse"   # 台账处理类型
DOMAIN = "document_pdf"                 # RAW 归档域(与 pdf_backlog/dividend 同域)
BATCH_DOMAIN = "manager_change"         # 批次域独立(BATCH_ID=<date>_<domain>_<seq>
                                        # 限 32 字符, 长域名会 1406 截断报错)
REPORT_CODE = "FC100050"                # 基金经理变更公告
XBRL_DOMAIN = "xbrl_instance"           # XBRL 视图 RAW 归档域(与 xbrl_backlog 同域同名)
_XBRL_MIN_BYTES = 1024                  # 与 xbrl_backlog 同阈值(404 页 ~1.1KB 靠标记线排除)


def _merge_segments(segs: list[dict]) -> dict:
    """XBRL 多段变更 → 单落地行 dict(PDF 解析同形, 供快照派生复用):
    OUT/IN/OTHER 保序并集顿号, CHANGE_DATE 取首个非空, PARSE_NOTE=首段注记+
    多段xN。UK(ANNOUNCE_DETAIL_ID, FUND_CODE) 一公告一基金一行, 段级明细经
    XBRL_PATH/PDF 归档件回溯。"""
    def _join(key: str) -> str | None:
        names: list[str] = []
        for s in segs:
            for n in (s.get(key) or "").split("、"):
                if n and n not in names:
                    names.append(n)
        return "、".join(names) or None

    change_date = next((s["CHANGE_DATE"] for s in segs if s.get("CHANGE_DATE")), None)
    notes = [segs[0].get("PARSE_NOTE") or ""]
    if len(segs) > 1:
        notes.append(f"多段x{len(segs)}")
    return {"CHANGE_DATE": change_date,
            "OUT_MANAGERS": _join("OUT_MANAGERS"),
            "IN_MANAGERS": _join("IN_MANAGERS"),
            "CO_MANAGERS": _join("OTHER_MANAGERS"),
            "CONFIDENCE": "HIGH",
            "PARSE_NOTE": ";".join(n for n in notes if n)[:500] or None}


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
        # (基类做) —— DONE 行不占 limit 名额(大回溯积压可整批推进); end_date
        # 透传上界收口窗口(前向逐月推进窗互斥, 不再结构性漏早月行)。
        return self._scan_bulletins([REPORT_CODE], start_date, end_date)

    def skip_doc(self, row: dict) -> str | None:
        """公司级公告(如"聘任基金经理助理"1108163/1108165 等, FUND_CODE 空):
        事件表 FUND_CODE NOT NULL 永不可落地 → 预检跳过, 不走 FAILED 每日重试
        循环(2026-12-25, 同 subs 模式)。"""
        if not row.get("FUND_CODE"):
            return f"公司级公告无FUND_CODE {row['REPORT_NAME'][:60]}"
        return None

    def batch_scope(self, start_date: str, limit: int | None) -> dict:
        return {"start": start_date, "limit": limit}

    def prefer_xbrl(self, row: dict) -> bool:
        """XBRL id 在手(advanced_search_xbrl.do 回填) → 跳过 PDF 预取(单请求)。"""
        return bool(row.get("XBRL_INSTANCE_ID"))

    def process_doc(self, row: dict, text: str | None) -> dict:
        """经理变更业务(双源: XBRL 优先, PDF 回退): 解析 → UK 先删后插 +
        (HIGH 新任)fund_info 快照派生 + DONE 台账(同事务原子)。返回 stats。"""
        html, xurl = self._ensure_xbrl_html(row)
        parsed: dict | None = None
        src = "PDF"
        if html:
            segs = parse_manager_change_xbrl(html)
            if segs:
                parsed, src = _merge_segments(segs), "XBRL"
        if parsed is None:  # 无 XBRL/无表格/三列全空 → PDF 文本回退
            if text is None and self.prefer_xbrl(row):
                # XBRL 优先跳过了预取 → 补取 PDF 文本再回退
                _, text = self.ensure_pdf(row)
            parsed = parse_manager_change(text, row["REPORT_NAME"])
        ann_row = {"ANNOUNCE_DETAIL_ID": row["ANNOUNCE_DETAIL_ID"],
                   "FUND_CODE": row["FUND_CODE"],
                   "FUND_SHORT_NAME": row.get("FUND_SHORT_NAME"),
                   "ANNOUNCE_DATE": row.get("UPLOAD_DATE"),
                   "CHANGE_DATE": parsed["CHANGE_DATE"],
                   "OUT_MANAGERS": parsed["OUT_MANAGERS"],
                   "IN_MANAGERS": parsed["IN_MANAGERS"],
                   "OTHER_MANAGERS": parsed.get("CO_MANAGERS") or parsed.get("OTHER_MANAGERS"),
                   "CONFIDENCE": parsed["CONFIDENCE"],
                   "PARSE_NOTE": parsed["PARSE_NOTE"],
                   "SOURCE_KIND": src,
                   "XBRL_URL": (xurl or row.get("XBRL_PATH")) if src == "XBRL" else None}
        conf = parsed["CONFIDENCE"].lower()
        updates = ["FUND_SHORT_NAME", "ANNOUNCE_DATE", "CHANGE_DATE", "OUT_MANAGERS",
                   "IN_MANAGERS", "OTHER_MANAGERS", "CONFIDENCE", "PARSE_NOTE",
                   "SOURCE_KIND", "XBRL_URL"]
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
                         f"pdf:{'有' if row.get('PDF_PATH') else '无'} src={src}")
        return {"rows": 1, conf: 1, "snapshot": 1 if snapshot else 0}

    def _ensure_xbrl_html(self, row: dict) -> tuple[str | None, str | None]:
        """确保单份公告的 XBRL 实例视图 HTML 可得, 返回 (html 文本, 审计 URL)。

        1) XBRL_PATH 在盘直接读(零下载, xbrl_backlog/本 pipeline 归档件);
        2) XBRL_INSTANCE_ID(搜索 JSON idStr)非空 → 下载 instance_html_view
           (instanceid+uploadInfoDetailId, 与 xbrl_backlog 同形状), 校验
           (200+体积+经理表格标记, 失败重下 1 次)→ 归档 xbrl_instance/<iid>.html
           +登记+回填 eid_bulletin.XBRL_PATH;
        3) 无 XBRL 证据 / 下载或校验失败 → (None, None) 调用方回退 PDF 解析。
        异常不外抛(client 内部已重试 3 次): XBRL 路由失败只降级, 不致单份
        FAILED —— PDF 回退路径仍能产出占位行。"""
        iid, udid = row.get("XBRL_INSTANCE_ID"), row["ANNOUNCE_DETAIL_ID"]
        url = None
        if iid:
            url = (f"{self.settings.base_url}{ENDPOINTS['xbrl_view']}"
                   f"?instanceid={iid}&uploadInfoDetailId={udid}")
        xp = row.get("XBRL_PATH")
        if xp and (self.store.root / xp).is_file():  # 在盘复用(零下载)
            return (self.store.root / xp).read_text(encoding="utf-8", errors="replace"), url
        if not iid:
            return None, None
        params = {"instanceid": iid, "uploadInfoDetailId": udid}
        try:
            res = self.client.get(ENDPOINTS["xbrl_view"], params)
            if not self._valid_xbrl(res.content):
                res = self.client.get(ENDPOINTS["xbrl_view"], params)
            if not self._valid_xbrl(res.content):
                log.warning("bad xbrl view iid=%s (%dB) after retry, fall back to pdf",
                            iid, len(res.content))
                return None, None
        except Exception:  # noqa: BLE001 — 网络层已重试; 路由失败降级不外抛
            log.exception("xbrl view fetch failed iid=%s, fall back to pdf", iid)
            return None, None
        stored = self.store.save(XBRL_DOMAIN, f"{iid}.html", res.content, meta={
            "url": url, "params": params, "batch_id": self._batch_id,
            "http_status": res.status_code, "content_type": res.content_type})
        with self.engine.begin() as c:  # 登记+回填同一事务(与 ensure_pdf 同契约)
            _register(c, self._batch_id, XBRL_DOMAIN, ENDPOINTS["xbrl_view"], params,
                      url, res, stored, row.get("UPLOAD_DATE"))
            c.execute(sa.text("UPDATE eid_bulletin SET XBRL_PATH=:p "
                              "WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                      {"p": stored.rel_path, "u": udid})
        row["XBRL_PATH"] = stored.rel_path  # 回写可见(与基类 PDF_PATH 同口径)
        return res.content.decode("utf-8", errors="replace"), url

    @staticmethod
    def _valid_xbrl(content: bytes) -> bool:
        """XBRL 视图内容校验: 最小体积 + 经理变更表格标记(404 页 ~1.1KB 会过
        体积线, 标记线必须有; 与解析标签同源 MARKERS)。"""
        if not content or len(content) < _XBRL_MIN_BYTES:
            return False
        return looks_like_manager_xbrl(content.decode("utf-8", errors="replace"))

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
                            end_date: str | None = None,
                            limit: int | None = None) -> dict:
    """经理变更pipeline(兼容薄封装): 扫描近 N 天(或显式 start_date)FC100050
    经理变更公告(台账防重复, FAILED 下轮重试)→逐份确保 PDF 已下载/复用→解析→
    UK 先删后插 eid_fund_manager_change_ann→HIGH 新任行派生 fund_info 快照→
    台账 DONE。limit 截断待处理清单(最新优先, 分夜跑); 大范围回溯按月切片。"""
    start = start_date or (dt.date.today() - dt.timedelta(days=days)).isoformat()
    pipe = ManagerChangePipeline(engine, client, store, settings)
    end = end_date or dt.date.today().isoformat()
    return pipe.run(start, end, limit=limit, order_desc=True)
