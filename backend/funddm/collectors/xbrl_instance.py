"""XBRL 实例视图归档采集(backlog 型)。domain=xbrl_instance。

扫描 eid_bulletin 待下载行(XBRL_INSTANCE_ID 非空且 XBRL_PATH 为空), 下载
instance_html_view → 有效性校验(HTTP 200 且 ≥1024 字节)→ RawStore 归档
→ eid_raw_fetch_catalog 登记(每下载文件一行, ODKU 幂等)→ 回填
eid_bulletin.XBRL_PATH。批次/登记/回填契约与 document_pdf 相同(_register
复用), 仅校验规则/存储域/端点不同。校验失败重下 1 次后放弃并 log.error。
"""
from __future__ import annotations

import logging

import sqlalchemy as sa

from funddm.collectors.document_pdf import _register
from funddm.db.dao import get_or_create_batch, finish_batch
from funddm.eid.endpoints import ENDPOINTS
from funddm.raw_store import RawStore

log = logging.getLogger("funddm.xbrl")

# XBRL 视图为服务端渲染 HTML: 无魔数可验, 以 HTTP 200 + 最小体积近似校验
_MIN_BYTES = 1024


def _valid(res) -> bool:
    return res.status_code == 200 and len(res.content) >= _MIN_BYTES


def xbrl_backlog(engine, client, data_root: str, settings, limit: int = 200) -> int:
    """扫描待归档 XBRL 实例(XBRL_INSTANCE_ID 非空且 XBRL_PATH 空),
    下载→校验→归档→登记→回填。返回成功归档数。"""
    store = RawStore(data_root)
    with engine.begin() as c:
        rows = c.execute(sa.text(
            "SELECT UPLOAD_INFO_DETAIL_ID udid, XBRL_INSTANCE_ID iid, UPLOAD_DATE udate "
            "FROM eid_bulletin WHERE XBRL_INSTANCE_ID IS NOT NULL AND XBRL_PATH IS NULL "
            "ORDER BY ID LIMIT :l"), {"l": limit}).mappings().all()
    if not rows:
        return 0
    with engine.begin() as c:
        batch = get_or_create_batch(c, "xbrl_instance", {"mode": "pending", "n": len(rows)})
    done = 0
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
    with engine.begin() as c:
        finish_batch(c, batch["BATCH_ID"], "DONE")
    return done
