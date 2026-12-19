"""BulletinIndexCollector 测试: fake client 注入, 无 HTTP。

隔离纪律(2026-12-20 事故后收紧): fixture 为真站响应, 加载后即哨兵化
(真实类型码 → ZZ 哨兵码, 真实公告主键 → 9902xx 段, 真实基金码 → ZZ 段);
测试产生的行全部带哨兵码, _clean 只按哨兵码删除 — 永不触碰真站历史行。
(历史 bug: _clean 按 REPORT_CODE IN 真实码删除, 每跑一次 pytest 清空真站
FC100050/FB030030/FB030020 全部行, 酿成 12-17/12-20 两次数据消失事故。)

请求计数推演(显式 codes=[ZZFB0030, ZZFC0050, ZZFB0020];start 按 len(rows) 前进,
fake 首页只回 20 行 → 下页 start=20 而非 page_size):
  iter1 i0/start0 → Q3(20行, total=12999) → nxt{i0,start20}       (client 1 次)
  iter2 i0/start20 → 空页但 total 仍 12999 → 异常告警, 前进下一码   (client 2 次)
  iter3 i1 ZZFC0050 → 空 → nxt{i2,start0}                         (client 3 次)
  iter4 i2 ZZFB0020 → 空 → i+1==len → nxt=None, 循环结束           (client 4 次)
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

# ── fixture 哨兵化(2026-12-20 事故修复)──────────────────────────────────────
# search_dict/affiche_q3 均为真站响应快照, 含真实类型码与真实公告主键
# (uploadInfoDetailId=1428975 等)。历史 bug: _clean 按 REPORT_CODE IN 真实码删除,
# 每跑一次 pytest 即清空真站 FC100050/FB030030/FB030020 全部行(12-17 与 12-20
# 两次事故, 最大一次 4,862 行)。现改为: fixture 加载后立即把真实码重映射为哨兵码,
# Q3 行公告主键改入 9902xx 哨兵段、基金码改 ZZ 段 — 测试全程不再产生/删除任何
# 真实码行, 清理条件只可能命中哨兵。
_REAL_TO_ZZ = {"FB030030": "ZZFB0030", "FC100050": "ZZFC0050", "FB030020": "ZZFB0020"}


def _sanitize_fixtures() -> None:
    for item in (DICT.get("reportTypeList") or []):
        for code in list(item):
            if code in _REAL_TO_ZZ:
                item[_REAL_TO_ZZ[code]] = item.pop(code)
    for i, row in enumerate(Q3.get("aaData") or []):
        if row.get("reportCode") in _REAL_TO_ZZ:
            row["reportCode"] = _REAL_TO_ZZ[row["reportCode"]]
        row["uploadInfoDetailId"] = 990201 + i  # 真站公告主键 → 哨兵段
        row["uploadInfoId"] = 880201 + i
        if row.get("fundCode"):
            row["fundCode"] = "ZZF863"  # 真站基金码 863001 → 哨兵码


_sanitize_fixtures()


class S:
    page_size_bulletin = 200
    base_url = BASE


class FakeClient:
    """模拟 EidClient.get_json 契约(_last_result 缓存原始字节):
    字典端点 → dict_payload;ZZFB0030 首页 → affiche_q3(20行), 翻页(start>0) →
    服务端异常形状(total 仍 12999 但 aaData 空);fb_exact_total=True 时首页
    total=20(与行数一致 → 干净单页即止);其余类型码 → 空数据。
    fund_filter 非空(哨兵码如 'ZZTF01')模拟服务端按 fundCode 定向: 仅 aoData
    fundCode==该值的 ZZFB0030 请求回数据 — 回的是全合成哨兵行(FUND_CODE=该哨兵,
    REPORT_CODE=ZZTEST06, 主键 990101+, 名称带 ZZTF, idStr=None), 不改写真站行
    主键/名称 → ODKU 不触碰真站既有行;fundCode 不符一律空页 — 过滤值未随请求
    发出即 0 行, 反向证明参数确实携带。calls 记完整 URL, reports 逐次记
    reportType(字典调用记 None), fundcodes 逐次记 aoData fundCode(字典不记)。"""

    def __init__(self, fb_exact_total=False, dict_payload=DICT, fund_filter=None):
        self.calls = []
        self.reports = []
        self.fundcodes = []
        self._last_result = None
        self._fb_exact = fb_exact_total
        self._dict = dict_payload
        self._fund = fund_filter

    def get_json(self, path, params=None):
        self.calls.append(BASE + path)  # 记完整 URL, 对齐 EidClient(base_url + path) 契约
        if path.endswith("publicAfficheSearchData.json"):
            body, rt = self._dict, None
        else:
            ao = json.loads(params["aoData"])
            start = next(int(x["value"]) for x in ao if x["name"] == "iDisplayStart")
            rt = next(x["value"] for x in ao if x["name"] == "reportType")
            fcv = next(x["value"] for x in ao if x["name"] == "fundCode")
            self.fundcodes.append(fcv)
            if ('"ZZFB0030"' in params["aoData"]
                    and (self._fund is None or fcv == self._fund)):
                if start == 0:
                    if self._fund is not None:  # 定向命中: 全合成哨兵行, 干净单页
                        rows = [{"uploadInfoDetailId": 990101 + i, "uploadInfoId": 880101 + i,
                                 "idStr": None, "fundId": None, "fundCode": self._fund,
                                 "fundShortName": "ZZTF测试基金", "organName": "ZZTF测试机构",
                                 "reportCode": "ZZTEST06", "reportName": "ZZTF01定向测试公告",
                                 "reportDespNew": "定向测试", "reportDesp": "定向测试",
                                 "reportYear": "2025", "uploadDate": "2025-10-30",
                                 "reportSendDate": "2025-10-30", "tableName": "PDF",
                                 "correctionsNum": 0}
                                for i, _ in enumerate(Q3["aaData"])]
                        body = {"iTotalDisplayRecords": len(rows), "aaData": rows}
                    else:
                        body = ({"iTotalDisplayRecords": len(Q3["aaData"]), "aaData": Q3["aaData"]}
                                if self._fb_exact else Q3)
                else:
                    body = {"iTotalDisplayRecords": Q3["iTotalDisplayRecords"], "aaData": []}
            else:
                body = EMPTY
        self.reports.append(rt)
        self._last_result = FetchResult(
            json.dumps(body, ensure_ascii=False).encode("utf-8"), 200,
            "application/json;charset=UTF-8", BASE + path)
        return body


def _clean(engine):
    with engine.begin() as c:
        c.execute(t_bulletin.delete().where(
            t_bulletin.c.REPORT_CODE.in_(["ZZFB0030", "ZZFC0050", "ZZFB0020"])))
        c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.DOMAIN == "bulletin_index"))
        c.execute(t_raw_fetch.delete().where(t_raw_fetch.c.DOMAIN == "bulletin_index"))


def _mk(tmp_path, engine, codes, fb_exact_total=False):
    fc = FakeClient(fb_exact_total=fb_exact_total)
    kw = {} if codes is None else {"codes": codes}
    col = BulletinIndexCollector(client=fc, store=RawStore(str(tmp_path)), engine=engine,
                                 settings=S, start_date="2025-10-01",
                                 end_date="2025-10-31", **kw)
    return col, fc


def test_bulletin_daily_explicit_codes(tmp_path, caplog):
    """显式 codes → 不请求字典;ZZFB0030 20行落库;异常空页告警并推进下一码;
    请求计数: 4 次(2页ZZFB0030 + ZZFC0050 + ZZFB0020), 无终止探测迭代。"""
    engine = get_engine()
    _clean(engine)
    col, fc = _mk(tmp_path, engine, ["ZZFB0030", "ZZFC0050", "ZZFB0020"])
    with caplog.at_level(logging.WARNING, logger="funddm.bulletin"):
        logging.getLogger("funddm.bulletin").disabled = False  # alembic fileConfig 残留兜底
        stats = col.run()
    assert stats["status"] == "DONE"
    assert stats["requests"] == 4 and stats["rows"] == 20
    assert len(fc.calls) == 4
    assert fc.calls.count(DICT_PATH) == 0  # 显式 codes → 不请求字典
    with engine.begin() as c:
        n = c.execute(sa.text(
            "SELECT COUNT(*) FROM eid_bulletin WHERE REPORT_CODE='ZZFB0030'")).scalar()
        cat = c.execute(sa.text(
            "SELECT ID, DATA_DATE, RAW_PATH, ENDPOINT FROM eid_raw_fetch_catalog "
            "WHERE DOMAIN='bulletin_index' ORDER BY ID LIMIT 1")).mappings().first()
        n_cat = c.execute(sa.text(
            "SELECT COUNT(*) FROM eid_raw_fetch_catalog "
            "WHERE DOMAIN='bulletin_index'")).scalar()
        batch = c.execute(sa.text(
            "SELECT STATUS, ERROR_MSG FROM eid_crawl_batch "
            "WHERE DOMAIN='bulletin_index'")).mappings().first()
    assert n == 20
    assert n_cat == 4  # 4 页全部登记(含异常空页)
    assert cat["DATA_DATE"].isoformat() == "2025-10-31"  # 窗口末日
    assert "bulletin_index/ZZFB0030/2025-10-31/p000000.json" in cat["RAW_PATH"]
    assert cat["ENDPOINT"] == "/fund/disclose/advanced_search_report.do"
    # 异常空页: total=12999 但 0 行 → 告警且游标推进(下一码), 不死循环
    assert "ZZFB0030" in caplog.text and "but returned 0 rows" in caplog.text
    # 异常页持久化: stats 计数 + 批次 ERROR_MSG(DONE 且非空 ERROR_MSG = 运维信号)
    assert stats["anomaly_pages"] == 1
    assert batch["STATUS"] == "DONE"
    assert "anomaly_pages" in batch["ERROR_MSG"] and "ZZFB0030@20 total=12999" in batch["ERROR_MSG"]


def test_dict_fetch_when_codes_omitted(tmp_path):
    """codes 缺省 → 首个 fetch_page 触发 prepare 拉字典, 整批仅 1 次(后续页走缓存);
    字典 84 码全走 fake 空数据, ZZFB0030(index 18) 命中 Q3 → 2 次请求。
    请求计数: 1 字典 + 85 次搜索(18 前置码 + ZZFB0030 两页 + 65 后置码);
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
            "SELECT COUNT(*) FROM eid_bulletin WHERE REPORT_CODE='ZZFB0030'")).scalar()
    assert n == 20


def test_bulletin_clean_single_page_advance(tmp_path, caplog):
    """ZZFB0030 total==行数 → 干净单页推进(最热分支): 该码仅 1 次请求, 直接下一码,
    无异常告警、无异常页计数。
    (`rows and` 守卫的意义: 若退化为单一 `nxt_start < total` 条件, 空页
    (rows=0, total>0)会命中 start+0<total → 原游标原样重抓 → 基类无进展守卫
    熔断整批, 后续类型码全部丢失——由上一测试的异常形状覆盖。)"""
    engine = get_engine()
    _clean(engine)
    col, fc = _mk(tmp_path, engine, ["ZZFB0030", "ZZFC0050", "ZZFB0020"],
                  fb_exact_total=True)
    with caplog.at_level(logging.WARNING, logger="funddm.bulletin"):
        logging.getLogger("funddm.bulletin").disabled = False  # alembic fileConfig 残留兜底
        stats = col.run()
    assert stats["status"] == "DONE"
    assert stats["requests"] == 3 and stats["rows"] == 20  # 单页即止: 3 码 3 请求
    assert len(fc.calls) == 3
    assert fc.reports == ["ZZFB0030", "ZZFC0050", "ZZFB0020"]  # 推进顺序;ZZFB0030 仅 1 请求
    assert "but returned 0 rows" not in caplog.text  # 干净推进, 无异常告警
    assert "anomaly_pages" not in stats
    with engine.begin() as c:
        n = c.execute(sa.text(
            "SELECT COUNT(*) FROM eid_bulletin WHERE REPORT_CODE='ZZFB0030'")).scalar()
    assert n == 20


def test_empty_dict_codes_fails_fast(tmp_path):
    """字典产出 0 叶子码(站点结构变更信号) → prepare 熔断 FAILED,
    不空转逐码空请求。显式 codes=[] 不走此路径(合法空集, 立即终止)。"""
    engine = get_engine()
    _clean(engine)
    fc = FakeClient(dict_payload={"reportTypeList": []})
    col = BulletinIndexCollector(client=fc, store=RawStore(str(tmp_path)), engine=engine,
                                 settings=S, start_date="2025-10-01", end_date="2025-10-31")
    stats = col.run()
    assert stats["status"] == "FAILED"
    assert "0 leaf codes" in (stats["error"] or "")
    assert fc.calls == [DICT_PATH]  # 只打了字典, 未空转搜索
    assert stats["requests"] == 0  # fetch_page 抛出早于首次登记


def test_bulletin_fund_code_filter(tmp_path):
    """fund_code 定向(按基金处理): build_ao 携带 fundCode=ZZTF01(fake 仅在
    fundCode 相符时回数据 → stats["rows"]==20 反向证明参数确实随请求发出);
    全合成哨兵行(FUND_CODE=ZZTF01, REPORT_CODE=ZZTEST06, 主键 990101+)落
    eid_bulletin; SCOPE_JSON 带 "fund": "ZZTF01"(与全量批次簿记互不复用);
    relkey 前缀基金码 → RAW_PATH unique 不覆盖全量页。
    单码单页 exact total → 1 次请求干净终止, 无异常页。
    隔离纪律: 哨兵码 ZZTF01/ZZTEST06 + 9901xx 主键均非真站值, 测毕按哨兵条件
    自清(bulletin 按 REPORT_CODE, batch/catalog 按采集器 batch_id)并断言 0 残留
    — 真站库不留定向批次簿记或伪归属行(110022 之类真码一律不用)。"""
    engine = get_engine()
    _clean(engine)
    fc = FakeClient(fund_filter="ZZTF01")
    col = BulletinIndexCollector(client=fc, store=RawStore(str(tmp_path)), engine=engine,
                                 settings=S, start_date="2025-10-01", end_date="2025-10-31",
                                 codes=["ZZFB0030"], fund_code="ZZTF01")
    stats = col.run()
    batch_id = col.batch_id  # 本测批次: 清理与断言都锚定它, 不按 DOMAIN 扫真站簿记
    try:
        assert stats["status"] == "DONE"
        assert stats["requests"] == 1 and stats["rows"] == 20  # 单页即止: fundCode 不符回空页
        assert fc.fundcodes == ["ZZTF01"]  # aoData 参数携带 fundCode=ZZTF01
        assert batch_id  # 批次已建(端点退避早退时才为 None, 此处必建)
        with engine.begin() as c:
            n = c.execute(sa.text(
                "SELECT COUNT(*) FROM eid_bulletin WHERE REPORT_CODE='ZZTEST06' "
                "AND FUND_CODE='ZZTF01'")).scalar()
            scope = c.execute(sa.text(
                "SELECT SCOPE_JSON FROM eid_crawl_batch WHERE BATCH_ID=:b"),
                {"b": batch_id}).scalar()
            cat = c.execute(sa.text(
                "SELECT RAW_PATH FROM eid_raw_fetch_catalog WHERE BATCH_ID=:b "
                "ORDER BY ID LIMIT 1"), {"b": batch_id}).scalar()
        assert n == 20  # 合成哨兵行落库, FUND_CODE 随行保留
        assert json.loads(scope)["fund"] == "ZZTF01"  # scope 带基金 → 批次不与全量互撞
        assert "bulletin_index/ZZTF01/ZZFB0030/2025-10-31/p000000.json" in cat  # relkey 带基金
    finally:
        # 条件自清(仅哨兵行, 不触碰真站历史簿记) + 0 残留断言
        with engine.begin() as c:
            c.execute(t_bulletin.delete().where(t_bulletin.c.REPORT_CODE == "ZZTEST06"))
            if batch_id:
                c.execute(t_raw_fetch.delete().where(t_raw_fetch.c.BATCH_ID == batch_id))
                c.execute(t_crawl_batch.delete().where(t_crawl_batch.c.BATCH_ID == batch_id))
        with engine.begin() as c:
            assert c.execute(sa.text("SELECT COUNT(*) FROM eid_bulletin "
                                     "WHERE REPORT_CODE='ZZTEST06'")).scalar() == 0
            assert c.execute(sa.text("SELECT COUNT(*) FROM eid_bulletin "
                                     "WHERE FUND_CODE='ZZTF01'")).scalar() == 0
            if batch_id:
                assert c.execute(sa.text("SELECT COUNT(*) FROM eid_raw_fetch_catalog "
                                         "WHERE BATCH_ID=:b"), {"b": batch_id}).scalar() == 0
                assert c.execute(sa.text("SELECT COUNT(*) FROM eid_crawl_batch "
                                         "WHERE BATCH_ID=:b"), {"b": batch_id}).scalar() == 0
