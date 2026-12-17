"""字典域留档刷新(Task 16)。公告搜索字典(publicAfficheSearchData, 84 叶子类型码)
原样 JSON 落盘 RawStore dictionary/ 目录, 不入库 — 公告采集运行时也会现取一次,
此处为审计留档(码表结构变更可 diff 历史文件追溯)。

说明:
- engine 参数按 CLI 统一签名保留, 本函数不使用(不查库);
- dictionary/ 落盘不写 eid_raw_fetch_catalog(纯审计留档, 非采集域),
  README 核对点的 RAW_PATH 抽查口径不覆盖 dictionary/。"""
from __future__ import annotations

import datetime as dt
import json

from funddm.eid.endpoints import ENDPOINTS
from funddm.raw_store import RawStore


def weekly_dict(engine, client, data_root: str) -> dict:
    """字典域刷新:分类码/基金类型/年份列表原样留档(公告采集运行时也会现取一次,此处为审计)。"""
    d = client.get_json(ENDPOINTS["dict"], {})
    today = dt.date.today().isoformat()
    stored = RawStore(data_root).save("dictionary", f"search_dict_{today}.json",
                                      json.dumps(d, ensure_ascii=False).encode("utf-8"),
                                      meta={"url": ENDPOINTS["dict"], "params": {}})
    return {"status": "DONE", "date": today, "path": stored.rel_path}
