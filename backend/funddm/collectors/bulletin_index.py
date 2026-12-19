"""公告索引采集。domain=bulletin_index。

逐叶子类型码(84 个, 如 FB030030 季报/FC100050 经理变动) × uploadDate 窗口翻页,
索引全部公告入 eid_bulletin(唯一键 UPLOAD_INFO_DETAIL_ID, ODKU 幂等重放)。

- 叶子码来源: 显式传入 codes 时不再请求字典接口; 缺省时首个 fetch_page 经
  prepare() 拉一次字典(publicAfficheSearchData), 整批缓存于 self._codes。
- fund_code 单基金定向(缺省不过滤): aoData 携带 fundCode=该码; relkey/scope
  带基金码使定向页与全量页互不覆盖。多基金由调用方逐基金各建一个采集器
  (每次查询单码, 端点标准用法)。
- relkey 只读缓存的 self._codes(带越界保护), 绝不触发 HTTP — prepare 必然
  已在 relkey 之前执行(基类先 fetch_page 后 relkey)。
- 空页语义: rows 空但 total>0 是服务端异常形状 → 告警并前进到下一类型码
  (游标恒变化, 不会触发基类无进展守卫); 异常页持久化入批次 ERROR_MSG 且
  stats["anomaly_pages"] 计数(DONE 且 ERROR_MSG 非空 = 运维信号)。
  DATA_DATE 窗口语义 + 滚动窗口不自愈: 异常页丢弃的该类型剩余行需人工按
  警告中的 code@start/total 重跑同窗口。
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
                 codes: list[str] | None = None, fund_code: str | None = None, **kw):
        super().__init__(*a, **kw)
        self.start_date, self.end_date = start_date, end_date
        # codes=[] 与 codes=None 语义不同: 前者显式空集(不请求字典, 立即终止),
        # 后者缺省(经字典接口取全集) — 故用 is not None 判定
        self._codes = list(codes) if codes is not None else None
        self._codes_fetched = codes is not None
        # fund_code 单基金定向(按基金处理): None/'' = 不过滤; 非空时 aoData 携带
        # fundCode=该码(端点标准用法), relkey/scope 前缀基金码保证与全量采集互不覆盖
        self.fund_code = fund_code or None
        self._anomalies: list[tuple[str, int, int]] = []  # (code, start, total) 异常页台账

    def scope(self):
        return {"start": self.start_date, "end": self.end_date,
                "n_codes": len(self._codes) if self._codes is not None else "all",
                "fund": self.fund_code or "all"}

    def data_date(self, payload, cursor):
        return self.end_date

    def prepare(self) -> None:
        """叶子类型码; 显式传入 codes 时不再请求字典接口。一次批次只取一次。
        字典产出 0 叶子码 = 站点结构变更 → 熔断(显式 codes=[] 不走此路径,
        是合法空集)。"""
        if not self._codes_fetched:
            d = self.client.get_json(ENDPOINTS["dict"], {})
            self._codes = extract_report_codes(d)
            if not self._codes:
                raise RuntimeError("dictionary produced 0 leaf codes — site structure changed?")
            self._codes_fetched = True
            self.log.info("report codes: %d", len(self._codes))

    def fetch_page(self, cursor: dict | None):
        self.prepare()  # 字典(若需要)先于业务请求 → _last_result 保持为业务响应
        cur = dict(cursor or {"i": 0, "start": 0})
        if cur["i"] >= len(self._codes):  # 越界(含 codes=[] / 重采时字典缩减) → 终止
            return {"iTotalDisplayRecords": 0, "aaData": []}, None
        code = self._codes[cur["i"]]
        params = build_ao({"fundType": "", "reportType": code, "reportYear": "",
                           "fundCompanyShortName": "", "fundCode": self.fund_code or "",
                           "fundShortName": "",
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
            # 死循环; 该码缺失行数 = total − 已索引行数, 依据台账对账补采。
            self._anomalies.append((code, cur["start"], total))
            log.warning("bulletin %s start=%s claims total=%s but returned 0 rows "
                        "— advancing to next code", code, cur["start"], total)
        return payload, nxt

    def handle_page(self, payload: dict, page_meta: dict):
        total, rows = parse_bulletin_page(payload)
        rows_db = [bulletin_row_to_db(r, fetch_id=page_meta["fetch_id"]) for r in rows]
        with self.engine.begin() as c:
            insert_rows(c, t_bulletin, rows_db,
                        ["REPORT_NAME", "REPORT_DESC", "CORRECTIONS_NUM", "FETCH_ID"])

    def run(self) -> dict:
        """基类全流程 + 异常页持久化: stats["anomaly_pages"] 计数, 批次 ERROR_MSG
        追加 code@start/total 台账(前 5 条)——DONE 且 ERROR_MSG 非空 = 运维信号,
        提示该窗口不自愈, 缺失行需人工按台账重跑。状态取 stats["status"] 原值,
        不因异常页改写采集结果。"""
        stats = super().run()
        if self._anomalies and self.batch_id:
            stats["anomaly_pages"] = len(self._anomalies)
            note = ("anomaly_pages: "
                    + "; ".join(f"{c}@{s} total={t}" for c, s, t in self._anomalies[:5]))
            stats["error"] = ((stats.get("error") + "; " if stats.get("error") else "")
                              + note)[:1000]
            try:
                with self.engine.begin() as conn:
                    from funddm.db.dao import finish_batch
                    finish_batch(conn, self.batch_id, stats["status"], stats["error"])
            except Exception:  # 二次落 ERROR_MSG 失败不得掩盖既有结果(stats 已带台账)
                log.exception("anomaly finish failed for batch %s", self.batch_id)
        return stats

    def relkey(self, payload: dict, cursor: dict) -> str:
        # 只读缓存的 _codes, 不触发 HTTP; 越界(重采时字典缩减)回退 "end";
        # fund_code 定向时前缀基金码(RAW_PATH 与全量页互不覆盖), 缺省路径不变
        cur = cursor or {"i": 0, "start": 0}
        code = self._codes[cur["i"]] if self._codes and cur["i"] < len(self._codes) else "end"
        prefix = f"{self.fund_code}/" if self.fund_code else ""
        return f"{prefix}{code}/{self.end_date}/p{cur['start']:06d}.json"
