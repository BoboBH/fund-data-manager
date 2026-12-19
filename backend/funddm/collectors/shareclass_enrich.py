"""份额表富化(eid_fund_shareclass_info 申赎状态/大额限额/费率;本地表下游派生,无 HTTP)。

两个来源,均为已入库数据重算,CLI shareclass-enrich 触发,全量重算幂等:

① 申赎状态/大额限额: 扫描 eid_bulletin 三类申赎公告(UPLOAD_DATE >= 2026-01-01
   完整窗口,按日期升序重放 —— 后到公告覆盖先前状态,即"最新公告定状态"):
   - FC190090 开放日常申购 → OPEN;
   - FC190100 暂停大额申购 → STOP_LARGE(正文提取单日限额 MAX_PURCHASE);
   - FC190110 恢复(大额)申购 → OPEN 且清空限额。
   PDF 正文规则优先(标题/正文关键词联合判定语义 + 限额正则);无 PDF_PATH、文件
   缺失或扫描件空文本时回落标题关键词口径(标题不动限额)。

② 费率: eid_event_fee(FC140010 费率变更事件解析)按 FUND_CODE×FEE_TYPE 取
   ANNOUNCE_DETAIL_ID 最大(=最新)事件的 NEW_RATE, 只采 CONFIDENCE HIGH/MEDIUM
   (LOW 占位行不作为数据使用); 映射 管理费→MGMT_FEE_RATE, 托管费→CUSTODY_FEE_RATE,
   销售服务费→SALES_FEE_RATE(申购费/赎回费/认购费/其他不映射)。费率列与
   gaiyao-refresh(概要解析)共有 —— 仅在有事件源的代码上写费率列, 无事件源
   不清空(概要解析写入的费率得以保留)。

状态语义门禁(FC190100 内部按标题+正文关键词细分, 避免误标; EID 会在该码下混入
恢复/调整类公告, 真库实测 145 行含 10 行"恢复大额"与 18 行"调整大额"):
- 含"恢复" → OPEN(恢复申购/恢复大额申购, 限额清空; 优先于暂停判定 —— 恢复类
  公告正文常引用"此前暂停"表述);
- 含"暂停大额" → STOP_LARGE;含"暂停申购"(无大额) → STOP 全停;
- 仅"调整大额"/其他 → 不改状态(方向不明, 不冒标, 限额亦不采)。
FC190090 仅"开放"+"申购"同时出现才置 OPEN(纯"开放赎回及转换转出"公告不动申购状态)。

适用范围: bulletin FUND_CODE / event_fee FUND_CODE 与份额表 CODE 联接, 只更新
eid_fund_shareclass_info 已存在的行(母基金族级代码不误写)。每次刷新对触及行统一
置 ENRICH_DATE=当日; 全量重算口径下写入值为源表的确定函数, 重跑幂等。

限额正则(compact 文本, 万元模式优先 ×10000 折算, 元模式直取, 均支持逗号分组):
"申购(金额)?(不得超过|不超过|不高于|上限为|限额为)(人民币)?N万元/元"。

内存规模: FC190 公告 ~530 行 + 费率事件 69 行(增长缓慢), 单进程单查全量可行。
"""
from __future__ import annotations

import datetime as dt
import logging
import re
from pathlib import Path

import fitz
import sqlalchemy as sa
from sqlalchemy import bindparam, select

from funddm.db.models import t_shareclass

log = logging.getLogger("funddm.shareclass_enrich")

# 窗口下限: 申赎状态按全窗口重放(截断旧窗口会漏掉"后到恢复公告"导致状态停在暂停)
_SINCE = "2026-01-01"
_SUBS_CODES = ("FC190090", "FC190100", "FC190110")
_FEE_COL = {"管理费": "MGMT_FEE_RATE", "托管费": "CUSTODY_FEE_RATE",
            "销售服务费": "SALES_FEE_RATE"}
_FEE_CONF = ("HIGH", "MEDIUM")

# 限额模式(万元优先; "万元"尾缀不会被元模式误吃 —— 元模式要求数字后紧跟"元")
_NUM = r"([\d,，]+(?:\.[\d,，]+)?)"
_MAX_WAN = re.compile(r"申购(?:金额)?(?:不得超过|不超过|不高于|上限为|限额为)(?:人民币)?" + _NUM + r"万元")
_MAX_YUAN = re.compile(r"申购(?:金额)?(?:不得超过|不超过|不高于|上限为|限额为)(?:人民币)?" + _NUM + r"元")


def _compact(text: str | None) -> str:
    """去全部空白(含全角空格/换行): 同 extractors 口径, PDF 表格换行不再切断模式。"""
    return re.sub(r"\s+", "", text or "")


def _extract_max_purchase(t: str) -> float | None:
    """compact 正文 → 单日限额(元); 两模式均未命中返回 None。"""
    m = _MAX_WAN.search(t)
    if m:
        return round(float(re.sub(r"[,，]", "", m.group(1))) * 10000.0, 2)
    m = _MAX_YUAN.search(t)
    if m:
        return round(float(re.sub(r"[,，]", "", m.group(1))), 2)
    return None


def _subs_state(report_code: str, title: str, text: str | None):
    """单公告 → (status, max_purchase) 或 None(语义不明, 不改状态)。

    text 为 compact 正文(可为 None); 关键词判定在 标题+正文 上, 限额仅取正文。
    """
    hay = (title or "") + (text or "")
    if report_code == "FC190110":  # 恢复公告(真库标题 44/44 含"恢复")
        return ("OPEN", None)
    if report_code == "FC190090":  # 开放申购; 纯开放赎回/转换公告不动申购状态
        return ("OPEN", None) if ("开放" in hay and "申购" in hay) else None
    if report_code == "FC190100":
        if "恢复" in hay:  # 优先于暂停: 恢复类公告正文常引用此前暂停表述
            return ("OPEN", None)
        if "暂停大额" in hay:
            return ("STOP_LARGE", _extract_max_purchase(text) if text else None)
        if "暂停申购" in hay:  # 全停(无大额限定), 不涉限额
            return ("STOP", None)
    return None  # 调整大额/其他: 方向不明不冒标


def _pdf_compact(data_root: str, udid, pdf_path: str | None) -> str | None:
    """本地已归档 PDF → compact 全文; 无路径/缺文件/解析失败/空文本(扫描件)→ None。"""
    if not pdf_path:
        return None
    p = Path(data_root) / pdf_path
    if not p.exists():
        log.warning("pdf missing for bulletin %s: %s", udid, pdf_path)
        return None
    try:
        with fitz.open(str(p)) as doc:
            return _compact("\n".join(pg.get_text() for pg in doc)) or None
    except Exception:  # noqa: BLE001 — 单公告 PDF 损坏不中止富化
        log.exception("pdf text extract fail %s", pdf_path)
        return None


def shareclass_enrich(engine, client, data_root: str = "./data/raw") -> dict:
    """份额表富化: ①申赎状态/大额限额(FC190090/100/110公告PDF规则提取)
    ②费率(FC140010最新事件派生)。

    client 按基线签名保留(只读本地已归档 PDF, 不发起下载)。
    返回 {"status", "subs_updated", "fee_updated", "error"}; subs_updated/
    fee_updated 为写入申赎状态 / 任一费率列的份额行数。
    """
    try:
        today = dt.date.today()
        with engine.connect() as conn:
            codes = {c for (c,) in conn.execute(select(t_shareclass.c.CODE))}

        # ① 申赎状态: 时间升序重放, 后到公告覆盖先前状态
        with engine.connect() as conn:
            rows = conn.execute(sa.text(
                "SELECT UPLOAD_INFO_DETAIL_ID udid, FUND_CODE, REPORT_CODE, REPORT_NAME, "
                "PDF_PATH, UPLOAD_DATE FROM eid_bulletin "
                "WHERE REPORT_CODE IN :codes AND FUND_CODE IS NOT NULL AND UPLOAD_DATE >= :since "
                "ORDER BY UPLOAD_DATE, UPLOAD_INFO_DETAIL_ID")
                .bindparams(bindparam("codes", expanding=True)),
                {"codes": list(_SUBS_CODES), "since": _SINCE}).mappings().all()
        subs: dict[str, dict] = {}
        for b in rows:
            text = _pdf_compact(data_root, b["udid"], b["PDF_PATH"])
            hit = _subs_state(b["REPORT_CODE"], b["REPORT_NAME"], text)
            if hit:
                subs[b["FUND_CODE"]] = {"SUBS_STATUS": hit[0], "SUBS_STATUS_DATE": b["UPLOAD_DATE"],
                                        "MAX_PURCHASE": hit[1]}

        # ② 费率: 每码×费型取最新(HIGH/MEDIUM)事件 NEW_RATE, 升序遍历后者覆盖
        with engine.connect() as conn:
            frows = conn.execute(sa.text(
                "SELECT FUND_CODE, FEE_TYPE, NEW_RATE FROM eid_event_fee "
                "WHERE CONFIDENCE IN :conf AND FEE_TYPE IN :types AND NEW_RATE IS NOT NULL "
                "  AND FUND_CODE IS NOT NULL ORDER BY ANNOUNCE_DETAIL_ID")
                .bindparams(bindparam("conf", expanding=True),
                            bindparam("types", expanding=True)),
                {"conf": list(_FEE_CONF), "types": list(_FEE_COL)}).all()
        fees: dict[str, dict] = {}
        for code, ftype, rate in frows:
            if code in codes:
                fees.setdefault(code, {})[_FEE_COL[ftype]] = float(rate)

        # 应用: 仅份额表已有 CODE, 按来源域分两组 executemany —— 申赎列只在有申赎
        # 公告源的代码上重放(本流程自有域, 全量重算可清陈旧状态); 费率列只在有
        # 费率事件源的代码上写(费率列与 gaiyao-refresh 概要解析共有 —— 无事件源
        # 的代码不写费率列, 避免全量重放把概要解析写入的费率洗成 NULL)。
        # executemany UPDATE: WHERE 参数须避开列名(bindparam('CODE') 保留名 1052/CompileError),
        # SET 列由首行参数键自动生成(各组 dict 键集一致), b_CODE 不进 SET。
        touched_subs = sorted(c for c in subs if c in codes)
        touched_fees = sorted(c for c in fees if c in codes)
        stmt = t_shareclass.update().where(t_shareclass.c.CODE == bindparam("b_CODE"))
        with engine.begin() as conn:
            if touched_subs:
                conn.execute(stmt, [{
                    "b_CODE": c,
                    "SUBS_STATUS": subs[c]["SUBS_STATUS"],
                    "SUBS_STATUS_DATE": subs[c]["SUBS_STATUS_DATE"],
                    "MAX_PURCHASE": subs[c]["MAX_PURCHASE"],
                    "ENRICH_DATE": today,
                } for c in touched_subs])
            if touched_fees:
                # 只写有事件源的费率列(缺事件的类型不写, 保留概要解析等其他来源值);
                # executemany SET 列集须一致 → 按非空费率列键签名分组
                fee_groups: dict[tuple, list[dict]] = {}
                for c in touched_fees:
                    f = fees[c]
                    row = {"b_CODE": c, "ENRICH_DATE": today}
                    for k in ("MGMT_FEE_RATE", "CUSTODY_FEE_RATE", "SALES_FEE_RATE"):
                        if f.get(k) is not None:
                            row[k] = f[k]
                    sig = tuple(sorted(k for k in row if k not in ("b_CODE", "ENRICH_DATE")))
                    if sig:
                        fee_groups.setdefault(sig, []).append(row)
                for rows_ in fee_groups.values():
                    conn.execute(stmt, rows_)
        subs_updated = len(touched_subs)
        fee_updated = len(touched_fees)
        log.info("shareclass_enrich: %d bulletins replayed, %d codes touched "
                 "(subs=%d fee=%d)", len(rows), len(touched_subs) + len(touched_fees),
                 subs_updated, fee_updated)
        return {"status": "DONE", "subs_updated": subs_updated,
                "fee_updated": fee_updated, "error": None}
    except Exception as e:  # noqa: BLE001 — handler 层约定: 异常折叠为 FAILED stats
        log.exception("shareclass_enrich failed")
        return {"status": "FAILED", "subs_updated": 0, "fee_updated": 0, "error": str(e)}
