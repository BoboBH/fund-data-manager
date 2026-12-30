"""单基金产品资料概要刷新(FA010070/FA010080 概要更新公告 → PDF → 解析 → 落地)。

全流程 gaiyao_refresh(engine, client, store, settings, fund_code, ...):

1. 索引: BulletinIndexCollector(codes=['FA010070','FA010080'], fund_code=基金码)
   按月度切片(start_date 回溯至 end_date, 缺省今日)逐月跑 —— 月度切片防服务端
   单窗口行数跨度上限; 公告行 ODKU 幂等入 eid_bulletin(重跑不重复)。
2. 分组: 按 REPORT_NAME 括注(全/半角, 如 "（易方达信用债债券T）"/"(A类份额)")
   识别份额类, 每类保留 UPLOAD_DATE 最大(并列取 UPLOAD_INFO_DETAIL_ID 最大)的
   最新一份概要; 标题无括注 = 主份额概要, 归组键 fund_code(份额身份由解析期的
   下属基金代码/基金代码自证, 主份额概要两者同为主代码)。
3. 下载: instance_show_pdf_id.do?instanceid=UPLOAD_INFO_ID(单参数, 实证带
   uploadInfoDetailId 反被 404)→ 三重校验(魔数/体积/fitz 可开, 失败重下 1 次)
   → RawStore 存 gaiyao/<基金码>/<uid>.pdf + eid_raw_fetch_catalog 登记
   (DOMAIN='gaiyao', DATA_DATE=公告 UPLOAD_DATE)→ 回填 eid_bulletin.PDF_PATH
   (与 pdf_backlog 同口径, 防后续 pdf-backlog 重复下载)。
4. 解析: fitz 提取文本 → gaiyao_parser.parse_gaiyao。
5. 落地(保护原则: 只补不洗 —— 解析为 None 的列不写, 既有值绝不清空):
   - eid_fund_shareclass_info 按 CODE=下属基金代码 ODKU(新份额代码自动建行,
     EID_FUND_ID 取公告 FUND_ID/缺省合成 G<码>, CLASS_CODE='-' 分类无源占位);
     update_cols 逐行动态取非 None 的 NAME/SHARE_SEQ/三费率 —— INCEPTION_DATE/
     CLASS_CODE 恒不触碰。
   - eid_fund_info 按 FUND_CODE 更新家族行: MANAGER_NAME/五段投资文本/基准/
     运作方式/开放频率/交易币种/GAIYAO_DATE(取编制日期最新一份), FOUND_DATE 仅
     在其为 NULL 时以概要合同生效日回填(验证口径, 不覆盖既有); 无家族行且公告
     带 FUND_ID 时以 FUND_ID 为 EID_FUND_ID 建骨架行。
批次经 get_or_create_batch('gaiyao') 簿记, 结束 finish_batch。返回
{"status", "funds": 1, "classes": n, "pdfs": k, "error"}: 索引切片失败/毒 PDF
为非致命信号(error 非空 status 仍 DONE), 主流程异常折叠为 FAILED。

落地原语 apply_gaiyao_result(解析 dict → shareclass/fund_info ODKU)同时被
市场全量概要 pipeline(funddm.pipelines.gaiyao_market)复用。
"""
from __future__ import annotations

import datetime as dt
import logging
import re

import fitz
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import insert

from funddm.collectors.bulletin_index import BulletinIndexCollector
from funddm.collectors.document_pdf import _register, validate_pdf
from funddm.db.dao import finish_batch, get_or_create_batch, insert_rows, update_batch_cursor
from funddm.db.models import (t_bulletin, t_fund_info, t_shareclass,
                              t_shareclass_fee)
from funddm.eid.endpoints import ENDPOINTS
from funddm.eid.gaiyao_parser import parse_gaiyao

log = logging.getLogger("funddm.gaiyao")

GAIYAO_CODES = ("FA010070", "FA010080")  # 概要(首发)/概要更新
_CLASS_LABEL = re.compile(r"[（(]([^（()）]+)[）)]")  # 标题括注=份额类标识

# 概要 → 列宽截断表(eid_fund_info); 段落原文超列宽截断, 全文以 RAW 概要 PDF 为准。
# 宽度 None = 不截断(日期型)。概要披露的家族字段(简称/管理人/托管人/类型)一并
# 落 fund_info(用户 2026-12-25 指定: 公告涉及的字段都应落地; 费率留在份额类别表
# ——多类基金费率按类别, fund_info 费率归详情页回填)。
_FIT_INFO = {"MANAGER_NAME": 256, "OPERATION_MODE": 30, "OPEN_FREQ": 30,
             "CURRENCY": 3, "BENCHMARK": 500, "INVESTMENT_OBJECTIVE": 2000,
             "INVESTMENT_SCOPE": 2000, "INVESTMENT_STRATEGY": 2000,
             "RISK_PROFILE": 500, "GAIYAO_DATE": None,
             "SHORT_NAME": 256, "ORGAN_NAME": 256, "CUSTODIAN_NAME": 256,
             "FUND_TYPE_NAME": 64}


def _fit_doc(doc: dict) -> dict:
    """解析键 → fund_info 列别名(简称/类型列名与概要键不同), 其余透传。"""
    d = dict(doc)
    d["SHORT_NAME"] = d.get("MAIN_NAME")
    d["FUND_TYPE_NAME"] = d.get("FUND_TYPE")
    return d


def month_slices(start_date: str, end_date: str) -> list[tuple[str, str]]:
    """[start_date, end_date] 切成逐月窗口(首窗口自 start_date 起, 末窗口至
    end_date 止)——公告搜索端点单窗口行数有跨度上限, 月度切片保每窗口可翻尽。"""
    d0, d1 = dt.date.fromisoformat(start_date), dt.date.fromisoformat(end_date)
    out: list[tuple[str, str]] = []
    cur = d0
    while cur <= d1:
        nxt = dt.date(cur.year + (1 if cur.month == 12 else 0),
                      1 if cur.month == 12 else cur.month + 1, 1)
        out.append((cur.isoformat(), min(nxt - dt.timedelta(days=1), d1).isoformat()))
        cur = nxt
    return out


def _index(engine, client, store, settings, fund_code: str,
           start_date: str, end_date: str) -> list[str]:
    """逐月×双码索引, 返回非致命失败台账(空=全绿)。"""
    notes: list[str] = []
    for a, b in month_slices(start_date, end_date):
        for code in GAIYAO_CODES:
            try:
                stats = BulletinIndexCollector(
                    client=client, store=store, engine=engine, settings=settings,
                    start_date=a, end_date=b, codes=[code], fund_code=fund_code).run()
            except Exception as e:  # noqa: BLE001 — 单切片失败不中止其余窗口
                log.exception("gaiyao index slice failed %s %s~%s", code, a, b)
                notes.append(f"index {code}@{a}~{b}: {str(e)[:80]}")
                continue
            if stats["status"] not in ("DONE", "SKIPPED_BACKOFF"):
                notes.append(f"index {code}@{a}~{b}: {stats['status']} "
                             f"{str(stats.get('error'))[:80]}")
    return notes


def _class_latest(engine, fund_code: str) -> dict[str, dict]:
    """eid_bulletin 概要行按标题括注分组, 每类取最新一份(UPLOAD_DATE, UDID 双键)。

    无括注的标题(主份额概要, 如 "…证券投资基金基金产品资料概要更新")归组键
    = fund_code(主份额)——份额身份由解析期的 下属基金代码/基金代码 自证, 主份额
    概要两者同为基金主代码。"""
    with engine.connect() as conn:
        rows = conn.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID udid, UPLOAD_INFO_ID uid, FUND_ID fid, "
            "REPORT_NAME rname, UPLOAD_DATE udate FROM eid_bulletin "
            "WHERE REPORT_CODE IN :codes AND FUND_CODE = :fc AND UPLOAD_INFO_ID IS NOT NULL")
            .bindparams(sa.bindparam("codes", expanding=True)),
            {"codes": list(GAIYAO_CODES), "fc": fund_code}).mappings().all()
    latest: dict[str, dict] = {}
    for r in rows:
        m = _CLASS_LABEL.search(r["rname"] or "")
        key = m.group(1) if m else fund_code  # 无类后缀 = 主份额概要
        prev = latest.get(key)
        if prev is None or (r["udate"], r["udid"]) > (prev["udate"], prev["udid"]):
            latest[key] = dict(r)
    return latest


def _pdf_text(content: bytes) -> str:
    with fitz.open(stream=content, filetype="pdf") as doc:
        return "\n".join(page.get_text() for page in doc)


def _upsert_shareclass(conn, doc: dict, fid: str | None,
                       main_code: str | None = None) -> bool:
    """单份额 ODKU: CODE=下属基金代码(缺则主代码, 主份额概要再退 fund_code),
    update_cols 逐行动态取非 None(只补不洗); INCEPTION_DATE/CLASS_CODE 恒不触碰。
    无可落代码返回 False。"""
    code = doc["CLASS_CODE"] or doc["MAIN_CODE"] or main_code
    name = doc["CLASS_NAME"] or doc["MAIN_NAME"]
    if not code:
        return False  # 空文本/扫描件/解析不出代码: 无主键可落, 不造骨架行
    row = {"CODE": code, "EID_FUND_ID": fid or f"G{code}", "CLASS_CODE": "-", "NAME": name,
           "SHARE_SEQ": doc["CLASS_SEQ"],
           "MGMT_FEE_RATE": doc["MGMT_FEE_RATE"],
           "CUSTODY_FEE_RATE": doc["CUSTODY_FEE_RATE"],
           "SALES_FEE_RATE": doc["SALES_FEE_RATE"],
           "EXCHANGE": doc.get("EXCHANGE")}
    update_cols = [c for c in ("NAME", "SHARE_SEQ", "MGMT_FEE_RATE", "EXCHANGE",
                               "CUSTODY_FEE_RATE", "SALES_FEE_RATE") if row.get(c) is not None]
    if update_cols:
        insert_rows(conn, t_shareclass, [row], update_cols)
    return True


def _upsert_fund_info(conn, fund_code: str, doc: dict, fid: str | None) -> str:
    """家族行更新: 非 None 字段(只补不洗), FOUND_DATE 仅 NULL 时以概要合同生效日
    回填(验证口径, 不覆盖既有成立日)。返回 'updated'|'inserted'|'noop'。"""
    doc = _fit_doc(doc)
    vals = {k: (v[:n] if n and isinstance(v, str) else v)
            for k, n in _FIT_INFO.items() if (v := doc.get(k)) is not None}
    exists = conn.execute(sa.select(t_fund_info.c.ID).where(
        t_fund_info.c.FUND_CODE == fund_code).limit(1)).scalar()
    if exists:
        if doc.get("INCEPT_DATE"):
            cur = conn.execute(sa.select(t_fund_info.c.FOUND_DATE).where(
                t_fund_info.c.FUND_CODE == fund_code).limit(1)).scalar()
            if cur is None:
                vals["FOUND_DATE"] = doc["INCEPT_DATE"]  # 骨架行缺成立日 → 概要补齐
        if not vals:
            return "noop"
        conn.execute(t_fund_info.update().where(
            t_fund_info.c.FUND_CODE == fund_code).values(**vals))
        return "updated"
    if not fid or not vals:
        return "noop"
    if doc.get("INCEPT_DATE"):
        vals["FOUND_DATE"] = doc["INCEPT_DATE"]  # 新建骨架行直接带成立日
    conn.execute(insert(t_fund_info).values(
        EID_FUND_ID=fid, FUND_CODE=fund_code, **vals).on_duplicate_key_update(**vals))
    return "inserted"


def _upsert_fund_fee(conn, tiers: list[dict], main_code: str | None,
                     class_code: str | None = None, ann_id=None) -> int:
    """费率阶梯行落地 eid_fund_shareclass_fee: FUND_CODE=份额代码(概要下属
    代码, 退主代码)。语义(用户 2026-12-27 指定):
    - UK(FUND_CODE,FEE_TYPE,INVESTOR_TYPE,TIER_UNIT,TIER_MIN,AMT_MIN),
      UK 组件 NOT NULL 默认 0(无期限/无下限/不按金额) ;
    - 按 fee_type 全删全加: 概要费率更新=该类型整体替换;
    - 无费率且无固定金额的档不产行(宁缺勿脏)。返回落地行数。"""
    if not tiers:
        return 0
    code = class_code or main_code
    if not code:
        return 0
    rows = []
    for x in tiers:
        ft = x.get("fee_type")
        if ft is None:
            continue
        if x.get("rate") is None and x.get("fixed_amt") is None:
            continue
        rows.append({
            "FUND_CODE": code, "FEE_TYPE": ft,
            "INVESTOR_TYPE": x.get("investor_type") or 0,
            "TIER_UNIT": x.get("tier_unit") or 0,
            "TIER_MIN": x.get("tier_min") or 0,
            "TIER_MAX": x.get("tier_max"),
            "AMT_MIN": x.get("amt_min") or 0,
            "AMT_MAX": x.get("amt_max"),
            "RATE": x.get("rate"), "FIXED_AMT": x.get("fixed_amt"),
            "CURRENCY": "CNY", "SOURCE_ANN_ID": ann_id,
        })
    if not rows:
        return 0
    # UK 组件去重(同键保首行)
    seen, dedup = set(), []
    for r in rows:
        k = (r["FUND_CODE"], r["FEE_TYPE"], r["INVESTOR_TYPE"],
             r["TIER_UNIT"], r["TIER_MIN"], r["AMT_MIN"])
        if k not in seen:
            seen.add(k)
            dedup.append(r)
    rows = dedup
    # 按 fee_type 全删全加
    for ft in sorted({r["FEE_TYPE"] for r in rows}):
        conn.execute(sa.text("DELETE FROM eid_fund_shareclass_fee "
                             "WHERE FUND_CODE=:c AND FEE_TYPE=:t"),
                     {"c": code, "t": ft})
    insert_rows(conn, t_shareclass_fee, rows,
                update_cols=["RATE", "FIXED_AMT", "SOURCE_ANN_ID"])
    return len(rows)


def apply_gaiyao_result(conn, parsed: dict, main_code: str | None = None,
                        fid: str | None = None, ann_id=None) -> dict:
    """概要解析结果 → ODKU upsert(单基金流程/市场全量 pipeline 共用的落地原语):
    shareclass 行按 CLASS_CODE(下属基金代码, 退 MAIN_CODE/main_code; 新份额自动
    建行, 缺列 None 保护只补不洗, INCEPTION_DATE/CLASS_CODE 恒不触碰) +
    fund_info 行按主份额 FUND_CODE=main_code(Manager/基准/投资文本/运作方式/
    概要日, 非 None 才写; FOUND_DATE 仅 NULL 时以概要合同生效日回填;
    无家族行且带 fid 时建骨架行)。fid=公告 FUND_ID(新份额/骨架行 EID_FUND_ID,
    缺则合成 G<码>)。返回 {'class_code': 落地键或None, 'fund_updated': bool}。"""
    ok = _upsert_shareclass(conn, parsed, fid, main_code)
    class_code = (parsed["CLASS_CODE"] or parsed["MAIN_CODE"] or main_code) if ok else None
    state = _upsert_fund_info(conn, main_code, parsed, fid) if main_code else "noop"
    fee_rows = _upsert_fund_fee(conn, parsed.get("FEE_TIERS") or [],
                                main_code, class_code, ann_id)
    # 增设份额 INCEPTION_DATE(概要增设叙述 → 该份额成立/增设日期,
    # 用户 2026-12-27 指定; 无增设叙述 → 不触碰, 用户自其他数据源补)
    for a in (parsed.get("INCEPT_ADDITIONS") or []):
        cc = parsed.get("CLASS_CODE") or class_code
        if cc:
            conn.execute(sa.text(
                "UPDATE eid_fund_shareclass_info SET INCEPTION_DATE=:d "
                "WHERE CODE=:c"), {"d": a["date"], "c": cc})
    return {"class_code": class_code, "fund_updated": state != "noop",
            "fee_rows": fee_rows}


def gaiyao_refresh(engine, client, store, settings, fund_code: str,
                   start_date: str = "2025-06-01", end_date: str | None = None) -> dict:
    """单基金概要全流程(索引→分组→下载→解析→落地), 返回 stats dict。"""
    end_date = end_date or dt.date.today().isoformat()
    notes = _index(engine, client, store, settings, fund_code, start_date, end_date)
    stats = {"status": "DONE", "funds": 1, "classes": 0, "pdfs": 0,
             "error": "; ".join(notes)[:1000] or None}
    batch_id: str | None = None
    try:
        latest = _class_latest(engine, fund_code)
        stats["classes"] = len(latest)
        with engine.begin() as conn:
            batch = get_or_create_batch(conn, "gaiyao", {"fund": fund_code,
                                                         "start": start_date, "end": end_date})
        batch_id = batch["BATCH_ID"]
        docs: list[tuple[str, dict, dict]] = []  # (group key, bulletin row, parsed doc)
        url = settings.base_url + ENDPOINTS["pdf"]
        for key, r in sorted(latest.items()):
            params = {"instanceid": r["uid"]}
            res = client.get(ENDPOINTS["pdf"], params)
            ok = validate_pdf(res.content)
            if not ok:  # 校验失败重下 1 次(仿 pdf_backlog)
                res = client.get(ENDPOINTS["pdf"], params)
                ok = validate_pdf(res.content)
            if not ok:
                log.error("bad gaiyao pdf fund=%s class=%s instanceid=%s (%dB)",
                          fund_code, key, r["uid"], len(res.content))
                notes.append(f"bad pdf {key}@{r['uid']} {len(res.content)}B")
                continue
            stored = store.save("gaiyao", f"{fund_code}/{r['uid']}.pdf", res.content, meta={
                "url": url, "params": params, "batch_id": batch_id,
                "http_status": res.status_code, "content_type": res.content_type})
            with engine.begin() as c:
                _register(c, batch_id, "gaiyao", ENDPOINTS["pdf"], params, url, res,
                          stored, r["udate"])
                c.execute(sa.text("UPDATE eid_bulletin SET PDF_PATH=:p "
                                  "WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                          {"p": stored.rel_path, "u": r["udid"]})
            docs.append((key, r, parse_gaiyao(_pdf_text(res.content))))
            stats["pdfs"] += 1
        stats["error"] = ("; ".join(notes)[:1000]) or None  # 毒 PDF 台账并入运维信号
        if docs:
            with engine.begin() as conn:
                for key, r, doc in docs:
                    # 主份额组(组键==fund_code)解析不出自身代码时回退基金主代码;
                    # 份额类组 main_code 传 None → 家族行不触碰(见下方 family 兜底)
                    apply_gaiyao_result(conn, doc,
                                        fund_code if key == fund_code else None,
                                        fid=r["fid"])
                # 家族级字段取编制日期最新一份(并列保持下载序, 同族概要字段同值)
                family = max(docs, key=lambda drd: (drd[2]["GAIYAO_DATE"] or "",))[2]
                fid = next((r["fid"] for _, r, _ in docs if r["fid"]), None)
                info_state = _upsert_fund_info(conn, fund_code, family, fid)
                log.info("gaiyao fund_info %s: %s", fund_code, info_state)
                update_batch_cursor(conn, batch_id, None,
                                    rows_done=len(docs), requests_done=stats["pdfs"])
    except Exception as e:  # noqa: BLE001 — handler 层约定: 异常折叠为 FAILED stats
        log.exception("gaiyao_refresh failed fund=%s", fund_code)
        stats.update(status="FAILED", error=str(e)[:1000])
    finally:
        if batch_id:  # 批次建行即终态写出; 建行前失败无批次可写, 不掩盖原错误
            try:
                with engine.begin() as c:
                    finish_batch(c, batch_id, stats["status"], stats["error"])
            except Exception:  # noqa: BLE001 — 终态写失败不外抛、不掩盖原结果
                log.exception("gaiyao finish failed batch %s", batch_id)
                stats["status"] = "FAILED"
    return stats
