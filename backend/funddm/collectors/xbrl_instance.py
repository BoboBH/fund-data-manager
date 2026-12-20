"""XBRL 实例视图归档采集(backlog 型)。domain=xbrl_instance。

扫描 eid_bulletin 待下载行(XBRL_INSTANCE_ID 非空且 XBRL_PATH 为空), 下载
instance_html_view → 有效性校验(HTTP 200 且 ≥1024 字节)→ RawStore 归档
→ eid_raw_fetch_catalog 登记(每下载文件一行, ODKU 幂等)→ 回填
eid_bulletin.XBRL_PATH。批次/登记/回填契约与 document_pdf 相同(_register
复用), 仅校验规则/存储域/端点不同。

异常边界与毒行台账同 document_pdf: 循环异常→批次 FAILED + 摘要, 终态在
finally 写出(finish 失败不外抛); 毒行(重下 1 次后仍校验失败)入 ERROR_MSG
("invalid docs skipped: ...") 供运维补查, 不中止批次。收尾写计数:
ROWS_DONE=成功归档数, REQUESTS_DONE=本批扫描行数。
"""
from __future__ import annotations

import logging

import sqlalchemy as sa

from funddm.collectors.document_pdf import _register
from funddm.db.dao import get_or_create_batch, update_batch_cursor, finish_batch, is_backed_off
from funddm.eid.endpoints import ENDPOINTS
from funddm.raw_store import RawStore

log = logging.getLogger("funddm.xbrl")

# XBRL 视图为服务端渲染 HTML: 无魔数可验, 以 HTTP 200 + 最小体积近似校验
_MIN_BYTES = 1024
# 有自有 XBRL 管线的公告码(各 Pipeline XBRL 优先: 抓取+解析+归档一体) → 此处排除防双抓;
# 与 xbrl_ids.LEDGER_BY_CODE 同源(单一事实源)
from funddm.collectors.xbrl_ids import LEDGER_BY_CODE  # noqa: E402
EXCLUDED_CODES = tuple(LEDGER_BY_CODE)


def _valid(res) -> bool:
    return res.status_code == 200 and len(res.content) >= _MIN_BYTES


def xbrl_backlog(engine, client, data_root: str, settings, limit: int = 200) -> dict:
    """扫描待归档 XBRL 实例(XBRL_INSTANCE_ID 非空且 XBRL_PATH 空),
    下载→校验→归档→登记→回填。返回 stats dict:
    {"status": DONE|FAILED, "done": 归档数, "error": 摘要} — 中途异常批次
    FAILED 时 CLI 据此退出码非 0, 不再以 done 计数掩盖。

    排除 EXCLUDED_CODES(2026-12-20): 分红管线(FC130050/FC130060)的实例由
    DividendPipeline 自抓自解析自归档(XBRL 优先双源), 此处重复归档会双倍
    请求且无解析产出。"""
    if is_backed_off(engine, "xbrl_instance", ENDPOINTS["xbrl_view"]):  # 批次级退避让路
        return {"status": "SKIPPED_BACKOFF", "done": 0, "error": None}
    store = RawStore(data_root)
    with engine.begin() as c:
        stmt = sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID udid, XBRL_INSTANCE_ID iid, UPLOAD_DATE udate "
            "FROM eid_bulletin WHERE XBRL_INSTANCE_ID IS NOT NULL AND XBRL_PATH IS NULL "
            "AND REPORT_CODE NOT IN :excluded "
            "ORDER BY ID LIMIT :l").bindparams(sa.bindparam("excluded", expanding=True))
        rows = c.execute(stmt, {"excluded": list(EXCLUDED_CODES), "l": limit}).mappings().all()
    if not rows:
        return {"status": "DONE", "done": 0, "error": None}
    with engine.begin() as c:
        batch = get_or_create_batch(c, "xbrl_instance", {"mode": "pending", "n": len(rows)})
    done = 0
    failures: list[tuple[int, int]] = []  # 毒行台账 (instanceid, bytes)
    status, error = "DONE", None
    try:
        for r in rows:
            params = {"instanceid": r["iid"], "uploadInfoDetailId": r["udid"]}
            res = client.get(ENDPOINTS["xbrl_view"], params)
            ok = _valid(res)
            if not ok:  # 校验失败重下 1 次
                res = client.get(ENDPOINTS["xbrl_view"], params)
                ok = _valid(res)
            if not ok:
                log.error("bad xbrl instanceid=%s (%d bytes, http %s) after retry",
                          r["iid"], len(res.content), res.status_code)
                failures.append((r["iid"], len(res.content)))
                continue
            url = settings.base_url + ENDPOINTS["xbrl_view"]
            stored = store.save("xbrl_instance", f"{r['iid']}.html", res.content, meta={
                "url": url, "params": params, "batch_id": batch["BATCH_ID"],
                "http_status": res.status_code, "content_type": res.content_type})
            with engine.begin() as c:
                _register(c, batch["BATCH_ID"], "xbrl_instance", ENDPOINTS["xbrl_view"], params,
                          url, res, stored, r["udate"])
                c.execute(sa.text("UPDATE eid_bulletin SET XBRL_PATH=:p WHERE UPLOAD_INFO_DETAIL_ID=:u"),
                          {"p": stored.rel_path, "u": r["udid"]})
            done += 1
    except Exception as e:  # noqa: BLE001 — EidFetchError 等, 网络层已重试过, 中止本批
        status, error = "FAILED", str(e)[:1000]
        log.exception("xbrl_backlog aborted, batch %s", batch["BATCH_ID"])
    finally:
        if failures and status == "DONE":  # 毒行信号; FAILED 时异常摘要优先
            note = "; ".join(f"instanceid={u} {n}B" for u, n in failures)
            error = f"invalid docs skipped: {note[:900]}"
        try:  # 终态写出: 计数 + 状态; 失败不外抛、不掩盖原结果
            with engine.begin() as c:
                update_batch_cursor(c, batch["BATCH_ID"], None, rows_done=done,
                                    requests_done=len(rows))
                finish_batch(c, batch["BATCH_ID"], status, error)
        except Exception:  # noqa: BLE001
            log.exception("finish failed for batch %s", batch["BATCH_ID"])
    return {"status": status, "done": done, "error": error}
