"""基金经理人员落地派生(eid_fund_manager_info;事件表下游聚合,无 HTTP)。

从 eid_event_manager(FC100050 经理变更公告解析结果)按 MANAGER_NAME 聚合派生
人员行,写入口径 ODKU 幂等 upsert(UK NAME)。只增不删: 人员行永不清理,人员属性
(GENDER/BIRTH_YEAR/EDUCATION/BIO/CAREER_START_DATE)为 EID 无源占位 NULL,由
用户 ETL 从其他数据源补齐,本流程绝不触碰。列口径:

- NAME: DISTINCT MANAGER_NAME(每人员一行);
- FIRST_SEEN_SOURCE: 固定 'FC100050'(EID 当前唯一可用来源公告类型码);
- FIRST_SEEN_DATE: MIN(COALESCE(CHANGE_DATE, DATE(TIME_ADD))) — 事件变动日缺失
  时回落该行入库时间日期,避免 NULL 首见日。

重跑语义: 全量重算(聚合源为整张事件表),同名行 ODKU 值不变 → 幂等,且
MySQL 对"各列均未变"的 ODKU 命中不刷新 TIME_UPDATE,重跑不扰动时间戳。
"""
from __future__ import annotations

import logging

from sqlalchemy import func, select

from funddm.db.dao import insert_rows
from funddm.db.models import t_event_manager, t_manager_info

log = logging.getLogger("funddm.manager_info")

_SOURCE = "FC100050"


def manager_info_refresh(engine) -> dict:
    """从 eid_event_manager 派生经理人员落地行(DISTINCT MANAGER_NAME, ODKU 幂等)。
    无 HTTP 请求,纯本地 SQL。返回 {"status", "managers", "error"};事件表为空时
    managers=0(INSERT 空列表由 insert_rows 直接返回)。"""
    try:
        with engine.connect() as conn:
            pairs = conn.execute(
                select(
                    t_event_manager.c.MANAGER_NAME,
                    func.min(func.coalesce(
                        t_event_manager.c.CHANGE_DATE,
                        func.date(t_event_manager.c.TIME_ADD))).label("FIRST_SEEN_DATE"),
                ).group_by(t_event_manager.c.MANAGER_NAME)
                .order_by(t_event_manager.c.MANAGER_NAME)  # 确定性插入序
            ).all()
        rows = [{"NAME": name, "FIRST_SEEN_SOURCE": _SOURCE, "FIRST_SEEN_DATE": seen}
                for name, seen in pairs]
        with engine.begin() as conn:
            insert_rows(conn, t_manager_info, rows,
                        ["FIRST_SEEN_SOURCE", "FIRST_SEEN_DATE"])
        log.info("manager_info_refresh: %d managers derived from eid_event_manager", len(rows))
        return {"status": "DONE", "managers": len(rows), "error": None}
    except Exception as e:  # noqa: BLE001 — handler 层约定: 异常折叠为 FAILED stats
        log.exception("manager_info_refresh failed")
        return {"status": "FAILED", "managers": 0, "error": str(e)}
