"""份额宇宙主档刷新(eid_fund_shareclass_info;raw nav_snapshot 下游聚合,无 HTTP)。

扫描 data_root/nav_snapshot/**/*.json 的 aaData 净值披露行,按份额代码(CODE)
聚合重建 eid_fund_shareclass_info。写入口径为 ODKU 幂等 upsert(UK CODE),不删旧行
——份额下架/清盘行保留,由后续精化流程处理:

- EID_FUND_ID/CLASS_CODE: 该 CODE 下净值估值日(distinct valuationDate)天数最多的
  (fund.idStr, classification.code) 组合;
- NAME: 胜出组合内出现次数最多的 shortName(简称变体取众数);
- SHARE_SEQ: NAME 尾部连续大写字母([A-Z]{1,3}$,纯名称尾部非字母 → NULL);
- EXCHANGE: NAME 含 ETF/LOF 时按代码前缀推断(5/6 开头→SSE,1 开头→SZSE,其余 NULL);
- INCEPTION_DATE: 族成立日(eid_fund_info.FOUND_DATE),族缺 → NULL(后续按
  新增份额公告精化为份额真实成立日)。

内存规模: rows 约 39k 披露行 → 按 CODE 去重后 ~28k 组合,计数器结构可行。
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter
from pathlib import Path

from sqlalchemy import select

from funddm.db.dao import insert_rows
from funddm.db.models import t_fund_info, t_shareclass

log = logging.getLogger("funddm.shareclass")

_SHARE_SEQ = re.compile(r"[A-Z]{1,3}$")


def _s(v) -> str:
    """平台字段归一(数字 idStr/空串/None → 紧凑字符串)。"""
    return "" if v is None else str(v).strip()


def _infer_exchange(name: str, code: str) -> str | None:
    """ETF/LOF 交易场所推断: 代码前缀 5/6→SSE,1→SZSE;其余(含场外)NULL。"""
    if "ETF" in name or "LOF" in name:
        if code.startswith(("5", "6")):
            return "SSE"
        if code.startswith("1"):
            return "SZSE"
    return None


def _scan_raw(data_root: str) -> tuple[dict, dict]:
    """扫描 raw JSON → (按 CODE 聚合的组合计数, 扫描簿记)。

    groups: {code: {(fid, cls): {"dates": set[估值日], "names": Counter}}}
    """
    root = Path(data_root) / "nav_snapshot"
    groups: dict[str, dict] = {}
    book = {"files": 0, "rows": 0, "bad_files": 0, "skipped": 0}
    if not root.is_dir():
        log.warning("nav_snapshot raw dir missing: %s", root)
        return groups, book
    for p in sorted(root.rglob("*.json")):
        if p.name.endswith(".meta.json"):  # sidecar 不属披露数据
            continue
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            book["bad_files"] += 1
            log.warning("skip unreadable raw file %s: %s", p, e)
            continue
        if not isinstance(payload, dict):
            book["bad_files"] += 1
            continue
        book["files"] += 1
        for r in payload.get("aaData") or []:
            code = _s(r.get("code"))
            fid = _s((r.get("fund") or {}).get("idStr"))
            if not code or not fid:  # 缺码/缺族行不构成份额主档
                book["skipped"] += 1
                continue
            cls = _s((r.get("classification") or {}).get("code")) or "-"
            vdate = _s(r.get("valuationDate"))
            name = _s(r.get("shortName"))
            combo = groups.setdefault(code, {}).setdefault((fid, cls),
                                                           {"dates": set(), "names": Counter()})
            if vdate:
                combo["dates"].add(vdate)
            if name:
                combo["names"][name] += 1
            book["rows"] += 1
    return groups, book


def shareclass_refresh(engine, data_root: str) -> dict:
    """重建 eid_fund_shareclass_info(ODKU 幂等)。返回 {"status", "codes", ...}。"""
    try:
        groups, book = _scan_raw(data_root)
        # 族成立日播种: 全量载入 eid_fund_info 的 FOUND_DATE(dev 库 ~14k 行, 单查可行)
        with engine.connect() as conn:
            found = dict(conn.execute(
                select(t_fund_info.c.EID_FUND_ID, t_fund_info.c.FOUND_DATE)).all())
        rows = []
        for code, combos in groups.items():
            # 胜出组合: 估值日天数最多;平手取披露行数多者,再按 (fid, cls) 字典序定确定性
            (fid, cls), stats = sorted(
                combos.items(), key=lambda kv: (-len(kv[1]["dates"]),
                                                -sum(kv[1]["names"].values()), kv[0]))[0]
            name = stats["names"].most_common(1)[0][0] if stats["names"] else None
            rows.append({
                "CODE": code, "EID_FUND_ID": fid, "CLASS_CODE": cls,
                "NAME": name,
                "SHARE_SEQ": m.group(0) if name and (m := _SHARE_SEQ.search(name)) else None,
                "EXCHANGE": _infer_exchange(name, code),
                "INCEPTION_DATE": found.get(fid),
            })
        with engine.begin() as conn:
            insert_rows(conn, t_shareclass, rows,
                        ["EID_FUND_ID", "CLASS_CODE", "NAME", "SHARE_SEQ",
                         "EXCHANGE", "INCEPTION_DATE"])
        log.info("shareclass_refresh: %d codes (files=%d rows=%d skipped=%d bad_files=%d)",
                 len(rows), book["files"], book["rows"], book["skipped"], book["bad_files"])
        return {"status": "DONE", "codes": len(rows), "files": book["files"],
                "rows": book["rows"], "error": None}
    except Exception as e:  # noqa: BLE001 — handler 层约定: 异常折叠为 FAILED stats
        log.exception("shareclass_refresh failed")
        return {"status": "FAILED", "codes": 0, "error": str(e)}
