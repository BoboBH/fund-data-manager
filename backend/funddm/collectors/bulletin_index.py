"""公告索引采集。domain=bulletin_index。

逐叶子类型码(84 个, 如 FB030030 季报/FC100050 经理变动) × uploadDate 窗口翻页,
索引全部公告入 eid_bulletin(唯一键 UPLOAD_INFO_DETAIL_ID, ODKU 幂等重放)。

- 叶子码来源: 显式传入 codes 时不再请求字典接口; 缺省时首个 fetch_page 经
  prepare() 拉一次字典(publicAfficheSearchData), 整批缓存于 self._codes。
- relkey 只读缓存的 self._codes(带越界保护), 绝不触发 HTTP — prepare 必然
  已在 relkey 之前执行(基类先 fetch_page 后 relkey)。
- 空页语义: rows 空但 total>0 是服务端异常形状 → 告警并前进到下一类型码
  (游标恒变化, 不会触发基类无进展守卫); 缺行数 = total − 已索引行数, 可据此
  对账补采。
"""
from __future__ import annotations
import logging
from funddm.collectors.base import PagedCollector
from funddm.db.dao import insert_rows
from funddm.db.models import t_bulletin
from funddm.eid.endpoints import ENDPOINTS, build_ao
from funddm.eid.parsers import bulletin_row_to_db, extract_report_codes, parse_bulletin_page

log = logging.getLogger("funddm.bulletin")


class BulletinIndexCollector(PagedCollector):
    """domain=bulletin_index。逐叶子类型码 × uploadDate 窗口翻页, 索引全部公告。"""
    domain = "bulletin_index"
    endpoint = ENDPOINTS["bulletin_search"]

    def __init__(self, *a, start_date: str, end_date: str,
                 codes: list[str] | None = None, **kw):
        super().__init__(*a, **kw)
        self.start_date, self.end_date = start_date, end_date
        # codes=[] 与 codes=None 语义不同: 前者显式空集(不请求字典, 立即终止),
        # 后者缺省(经字典接口取全集) — 故用 is not None 判定
        self._codes = list(codes) if codes is not None else None
        self._codes_fetched = codes is not None

    def scope(self):
        return {"start": self.start_date, "end": self.end_date,
                "n_codes": len(self._codes) if self._codes is not None else "all"}

    def data_date(self, payload, cursor):
        return self.end_date

    def prepare(self) -> None:
        """叶子类型码; 显式传入 codes 时不再请求字典接口。一次批次只取一次。"""
        if not self._codes_fetched:
            d = self.client.get_json(ENDPOINTS["dict"], {})
            self._codes = extract_report_codes(d)
            self._codes_fetched = True
            self.log.info("report codes: %d", len(self._codes))

    def fetch_page(self, cursor: dict | None):
        self.prepare()  # 字典(若需要)先于业务请求 → _last_result 保持为业务响应
        cur = dict(cursor or {"i": 0, "start": 0})
        if cur["i"] >= len(self._codes):  # 越界(含 codes=[] / 重采时字典缩减) → 终止
            return {"iTotalDisplayRecords": 0, "aaData": []}, None
        code = self._codes[cur["i"]]
        params = build_ao({"fundType": "", "reportType": code, "reportYear": "",
                           "fundCompanyShortName": "", "fundCode": "", "fundShortName": "",
                           "startUploadDate": self.start_date, "endUploadDate": self.end_date},
                          start=cur["start"], length=self.settings.page_size_bulletin)
        self._last_params = params  # 契约: 供基类登记 PARAM_JSON/PARAM_SHA256
        payload = self.client.get_json(ENDPOINTS["bulletin_search"], params)
        total, rows = parse_bulletin_page(payload)
        nxt_start = cur["start"] + len(rows)
        if rows and nxt_start < total:
            nxt = {"i": cur["i"], "start": nxt_start}          # 同类型下一页
        else:
            nxt = ({"i": cur["i"] + 1, "start": 0}              # 下一类型(空页/末页都前进)
                   if cur["i"] + 1 < len(self._codes) else None)
        if not rows and total > 0:
            # 服务端异常形状: 声称 total 行却返回空页。游标已前进到下一码, 不会
            # 死循环; 该码缺失行数 = total − 已索引行数, 依据告警对账补采。
            log.warning("bulletin %s start=%s claims total=%s but returned 0 rows "
                        "— advancing to next code", code, cur["start"], total)
        return payload, nxt

    def handle_page(self, payload: dict, page_meta: dict):
        total, rows = parse_bulletin_page(payload)
        rows_db = [bulletin_row_to_db(r, fetch_id=page_meta["fetch_id"]) for r in rows]
        with self.engine.begin() as c:
            insert_rows(c, t_bulletin, rows_db,
                        ["REPORT_NAME", "REPORT_DESC", "CORRECTIONS_NUM", "FETCH_ID"])

    def relkey(self, payload: dict, cursor: dict) -> str:
        # 只读缓存的 _codes, 不触发 HTTP; 越界(重采时字典缩减)回退 "end"
        cur = cursor or {"i": 0, "start": 0}
        code = self._codes[cur["i"]] if self._codes and cur["i"] < len(self._codes) else "end"
        return f"{code}/{self.end_date}/p{cur['start']:06d}.json"
