"""公募管理公司名单落地(eid_fund_mgmt_company;公告公司端点单次调用, 无分页)。

GET /fund/disclose/fund_compay_affiche.do(无参数) →
{"iTotalRecords":150, "aaData":[{number, code, name}, ...]}——2026-12-18 实证
一次调用即返回全部 150 家公募管理人, 默认响应无分页截断。

写入口径 ODKU 幂等 upsert(UK COMPANY_CODE), update 仅 FULLNAME:
- COMPANY_CODE: 端点 row.code(如 71510000), 原样字符串;缺码行跳过;
- FULLNAME: 端点 row.name 原样;
- FIRST_SEEN_DATE: 当日, 仅首次 INSERT 落值(不在 update_cols) → 重跑保留原值;
- INCEPT_DATE/REG_CAPITAL/LEGAL_REP/WEBSITE/ADDRESS: EID 公司页无属性数据源
  (detail 页实测 0 命中), 恒 NULL, 由用户 ETL 从其他数据源补齐, 本流程绝不触碰。
只增不删: 公司退出名录行保留。
"""
from __future__ import annotations

import datetime as dt
import logging

from funddm.db.dao import insert_rows
from funddm.db.models import t_mgmt_company
from funddm.eid.endpoints import ENDPOINTS

log = logging.getLogger("funddm.mgmt_company")


def company_refresh(engine, client) -> dict:
    """拉取 EID 公司名单端点(单次调用,150家公募管理人) → ODKU 落地 eid_fund_mgmt_company。
    返回 {"status", "companies", "error"};aaData 为空 → DONE, companies=0。"""
    try:
        body = client.get_json(ENDPOINTS["company_affiche"])
        rows = []
        for r in body.get("aaData") or []:
            code = str(r.get("code") or "").strip()
            if not code:  # 缺码行不构成公司主档(端点实证恒有 code, 防御性跳过)
                continue
            rows.append({"COMPANY_CODE": code, "FULLNAME": r.get("name"),
                         "FIRST_SEEN_DATE": dt.date.today()})
        with engine.begin() as conn:
            insert_rows(conn, t_mgmt_company, rows, ["FULLNAME"])
        log.info("company_refresh: %d companies from %s",
                 len(rows), ENDPOINTS["company_affiche"])
        return {"status": "DONE", "companies": len(rows), "error": None}
    except Exception as e:  # noqa: BLE001 — handler 层约定: 异常折叠为 FAILED stats
        log.exception("company_refresh failed")
        return {"status": "FAILED", "companies": 0, "error": str(e)}
