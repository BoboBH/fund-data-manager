"""fund_rpt 全市场窗口扫描测试——fund_codes 空时按【公告码×日期窗】分页枚举实例。

【场景】2025 年报全市场补齐(FB010010 窗 2026-03-26..03-31, 13,219 实例深度无
上限可翻尽, 2026-12-30 实证)。哨兵行合成 XBRL 搜索响应, 无真站请求。
"""
import json

from funddm.eid.client import FetchResult
from funddm.pipelines.fund_rpt import EidFundRptPipeline


class FakeSearchClient:
    """XBRL 搜索假客户端: pages[start] → aaData 行(无真站)。"""

    def __init__(self, pages: dict[int, list[dict]]):
        self.pages = pages
        self.starts: list[int] = []

    def get(self, path, params=None):
        ao = json.loads((params or {}).get("aoData", "[]"))
        d = {p["name"]: p["value"] for p in ao}
        start = int(d.get("iDisplayStart", 0))
        length = int(d.get("iDisplayLength", 100))
        self.starts.append(start)
        rows = self.pages.get(start, [])
        body = json.dumps({"aaData": rows,
                           "iTotalDisplayRecords": sum(len(v) for v in self.pages.values())
                           }).encode("utf-8")
        return FetchResult(status_code=200, content=body,
                           content_type="application/json", url=path)


def _row(uid, fcode):
    return {"uploadInfoId": uid, "fundCode": fcode, "fundId": None,
            "reportDesp": "年度报告", "uploadDate": "2026-03-27"}


def test_window_scan_maps_and_dedupes():
    """【场景】全市场年报窗口扫描(fund_codes 空): 分页枚举+uploadInfoId 去重+
    行映射(实例 id 即源锚)。【哨兵码: ZZWIN01/ZZWIN02(合成行)】"""
    pages = {0: [_row(900001, "ZZWIN01"), _row(900002, "ZZWIN02")],
             2: [_row(900002, "ZZWIN02"), _row(900003, "ZZWIN01")]}  # 跨页重复(游标=行数)
    pipe = EidFundRptPipeline(None, FakeSearchClient(pages), None, None,
                              codes=["FB010010"], fund_codes=None)
    rows = pipe._scan_window("2026-03-26", "2026-03-31", None)
    uids = [x["ANNOUNCE_DETAIL_ID"] for x in rows]
    assert uids == [900001, 900002, 900003]                # 去重+保序
    assert rows[0]["XBRL_INSTANCE_ID"] == 900001           # 实例 id 即源锚
    assert rows[0]["FUND_CODE"] == "ZZWIN01"
    assert rows[0]["REPORT_CODE"] == "FB010010"
    assert rows[0]["DONE_SEEN"] is False
    assert pipe.client.starts == [0, 2]                  # 翻页游标正确


def test_window_scan_limit_truncates():
    """【场景】limit 截断(分夜跑): 满 limit 即停, 不再翻页。【合成】"""
    pages = {0: [_row(900001, "ZZWIN01"), _row(900002, "ZZWIN02")]}
    pipe = EidFundRptPipeline(None, FakeSearchClient(pages), None, None,
                              codes=["FB010010"], fund_codes=None)
    rows = pipe._scan_window("2026-03-26", "2026-03-31", 1)
    assert len(rows) == 1 and rows[0]["ANNOUNCE_DETAIL_ID"] == 900001
    assert pipe.client.starts == [0]                       # 满 limit 不再翻页


def test_fund_mode_still_used_when_codes_given(monkeypatch):
    """【场景】fund_codes 非空仍走定向模式(9 基金用法): 逐基金×码搜索,
    引擎回查锚点缺命中 → 源锚=实例 id。【基金: 110022 哨兵(合成行)】"""
    class _FakeEng:
        class _C:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def execute(self, *a, **k):
                class R:
                    def scalar(self): return None      # 无已入档公告 → 源锚=实例 id
                return R()
        def begin(self): return self._C()
    pipe = EidFundRptPipeline(_FakeEng(), FakeSearchClient({0: [_row(900010, "110022")]}),
                              None, None, codes=["FB010010"], fund_codes=["110022"])
    monkeypatch.setattr(pipe, "_fid", lambda code: 470)
    rows = pipe.scan_rows("2026-03-26", "2026-03-31", None)
    assert len(rows) == 1 and rows[0]["ANNOUNCE_DETAIL_ID"] == 900010
    assert rows[0]["FUND_ID"] == 470
