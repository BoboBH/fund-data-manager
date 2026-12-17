"""BulletinIndexCollector 测试: fake client 注入, 无 HTTP。

fixture 作用域清理——dev 库只动 fixture 涉及的 3 个类型码行
(按 REPORT_CODE IN 条件删除, 遵守条件删除纪律), 簿记表按 DOMAIN='bulletin_index'。

请求计数推演(显式 codes=[FB030030, FC100050, FB030020];start 按 len(rows) 前进,
fake 首页只回 20 行 → 下页 start=20 而非 page_size):
  iter1 i0/start0 → Q3(20行, total=12999) → nxt{i0,start20}       (client 1 次)
  iter2 i0/start20 → 空页但 total 仍 12999 → 异常告警, 前进下一码   (client 2 次)
  iter3 i1 FC100050 → 空 → nxt{i2,start0}                         (client 3 次)
  iter4 i2 FB030020 → 空 → i+1==len → nxt=None, 循环结束           (client 4 次)
末码之后直接 nxt=None, 不存在 i>=len 的终止探测迭代 → fetch_page 4 次,
client 4 次, stats["requests"]=4, rows=20。
"""
import json
import logging
import pathlib

import sqlalchemy as sa

from funddm.collectors.bulletin_index import BulletinIndexCollector
from funddm.db.engine import get_engine
from funddm.db.models import t_bulletin, t_crawl_batch, t_raw_fetch
from funddm.eid.client import FetchResult
from funddm.raw_store import RawStore

FIX = pathlib.Path(__file__).parent / "fixtures"
DICT = json.loads((FIX / "search_dict.json").read_text(encoding="utf-8"))
Q3 = json.loads((FIX / "affiche_q3.json").read_text(encoding="utf-8"))
EMPTY = {"iTotalDisplayRecords": 0, "aaData": []}
BASE = "https://eid.csrc.gov.cn"
DICT_PATH = BASE + "/fund/disclose/publicAfficheSearchData.json"


class S:
    page_size_bulletin = 200
    base_url = BASE


class FakeClient:
    """模拟 EidClient.get_json 契约(_last_result 缓存原始字节):
    字典端点 → search_dict;FB030030 首页 → affiche_q3(20行,total=12999);
    FB030030 翻页(start>0) → 服务端异常形状: total 仍 12999 但 aaData 空;
    其余类型码 → 空数据。记录调用路径。"""

    def __init__(self):
        self.calls = []
        self._last_result = None

    def get_json(self, path, params=None):
        self.calls.append(BASE + path)  # 记完整 URL, 对齐 EidClient(base_url + path) 契约
        if path.endswith("publicAfficheSearchData.json"):
            body = DICT
        else:
            ao = json.loads(params["aoData"])
            start = next(int(x["value"]) for x in ao if x["name"] == "iDisplayStart")
            if '"FB030030"' in params["aoData"]:
                body = Q3 if start == 0 else {
                    "iTotalDisplayRecords": Q3["iTotalDisplayRecords"], "aaData": []}
            else:
                body = EMPTY
        self._last_result = FetchResult(
            json.dumps(body, ensure_ascii=False).encode("utf-8"), 200,
            "application/json;charset=UTF-8", BASE + path)
        return body


def _clean(engine):
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(
            t_bulletin.c.REPORT_CODE.in_(["FB030030", "FC100050", "FB030020"])))
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "bulletin_index"))
        c.execute(t_raw_fetch.delete().where(t_raw_fetch.c.DOMAIN == "bulletin_index"))


def _mk(tmp_path, engine, codes):
    fc = FakeClient()
    kw = {} if codes is None else {"codes": codes}
    col = BulletinIndexCollector(client=fc, store=RawStore(str(tmp_path)), engine=engine,
                                 settings=S, start_date="2025-10-01",
                                 end_date="2025-10-31", **kw)
    return col, fc


def test_bulletin_daily_explicit_codes(tmp_path, caplog):
    """显式 codes → 不请求字典;FB030030 20行落库;异常空页告警并推进下一码;
    请求计数: 4 次(2页FB030030 + FC100050 + FB030020), 无终止探测迭代。"""
    engine = get_engine()
    _clean(engine)
    col, fc = _mk(tmp_path, engine, ["FB030030", "FC100050", "FB030020"])
    with caplog.at_level(logging.WARNING, logger="funddm.bulletin"):
        logging.getLogger("funddm.bulletin").disabled = False  # alembic fileConfig 残留兜底
        stats = col.run()
    assert stats["status"] == "DONE"
    assert stats["requests"] == 4 and stats["rows"] == 20
    assert len(fc.calls) == 4
    assert fc.calls.count(DICT_PATH) == 0  # 显式 codes → 不请求字典
    with engine.begin() as c:
        n = c.execute(sa.text(
            "SELECT COUNT(*) FROM eid_bulletin WHERE REPORT_CODE='FB030030'")).scalar()
        cat = c.execute(sa.text(
            "SELECT ID, DATA_DATE, RAW_PATH, ENDPOINT FROM eid_raw_fetch_catalog "
            "WHERE DOMAIN='bulletin_index' ORDER BY ID LIMIT 1")).mappings().first()
        n_cat = c.execute(sa.text(
            "SELECT COUNT(*) FROM eid_raw_fetch_catalog "
            "WHERE DOMAIN='bulletin_index'")).scalar()
    assert n == 20
    assert n_cat == 4  # 4 页全部登记(含异常空页)
    assert cat["DATA_DATE"].isoformat() == "2025-10-31"  # 窗口末日
    assert "bulletin_index/FB030030/2025-10-31/p000000.json" in cat["RAW_PATH"]
    assert cat["ENDPOINT"] == "/fund/disclose/advanced_search_report.do"
    # 异常空页: total=12999 但 0 行 → 告警且游标推进(下一码), 不死循环
    assert "FB030030" in caplog.text and "but returned 0 rows" in caplog.text


def test_dict_fetch_when_codes_omitted(tmp_path):
    """codes 缺省 → 首个 fetch_page 触发 prepare 拉字典, 整批仅 1 次(后续页走缓存);
    字典 84 码全走 fake 空数据, FB030030(index 18) 命中 Q3 → 2 次请求。
    请求计数: 1 字典 + 85 次搜索(18 前置码 + FB030030 两页 + 65 后置码);
    stats["requests"]=85(字典在首个迭代内部, 不单计)。
    末码后 nxt=None 直接结束, 无 i>=len 终止探测迭代。"""
    engine = get_engine()
    _clean(engine)
    col, fc = _mk(tmp_path, engine, None)
    stats = col.run()
    assert stats["status"] == "DONE"
    assert fc.calls[0] == DICT_PATH  # 首个调用即字典
    assert fc.calls.count(DICT_PATH) == 1  # 整批仅一次, 后续走 _codes 缓存
    assert len(fc.calls) == 86  # 1 字典 + 85 次公告搜索
    assert stats["requests"] == 85
    assert stats["rows"] == 20
    with engine.begin() as c:
        n = c.execute(sa.text(
            "SELECT COUNT(*) FROM eid_bulletin WHERE REPORT_CODE='FB030030'")).scalar()
    assert n == 20
