"""天天基金网 HTTP 客户端(该源全站唯一出口)。

项目规则(2026-12-20): HTML 爬虫必须限流——每次请求前 limiter.acquire()
(生产注入 LocalRateLimiter(s.min_interval, s.max_interval)=4.5~7.5s 抖动)。
重试/退避/健康簿记契约与 EidClient 同构: 3 次尝试, 429/5xx 与网络错退避重试,
健康回调落 eid_endpoint_health(DOMAIN='eastmoney')。
"""
from __future__ import annotations

import logging
import time

import requests

BASE_URL = "https://fund.eastmoney.com"
NAV_PATH = "/Data/Fund_JJJZ_Data.aspx"
DIV_PATH = "/Data/funddataIndex_Interface.aspx"

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "text/javascript, */*; q=0.01",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://fund.eastmoney.com/fund.html",
}
RETRYABLE = {429, 500, 502, 503, 504}


class EmFetchError(RuntimeError):
    pass


class EmFetchResult:
    def __init__(self, content: bytes, status_code: int, content_type: str, url: str):
        self.content, self.status_code = content, status_code
        self.content_type, self.url = content_type, url


def build_nav_params(page_no: int, width: int) -> dict:
    """净值列表参数。dt=固定值"0"(2026-12-20 实证服务端忽略, 仅浏览器缓存击穿用)
    → 同页参数跨次运行稳定, eid_raw_fetch_catalog 的 PARAM_SHA256 幂等不增殖。"""
    return {"t": "1", "lx": "0", "dt": "0", "atfc": "",
            "page": f"{page_no},{width}", "onlySale": "0", "isLatest": "false"}


def build_div_params(page_no: int, year: int | None = None) -> dict:
    """分红列表参数(dt=8 基金分红; rank=FSRQ 除息日降序=增量水位线扫描序)。"""
    return {"dt": "8", "page": str(page_no), "rank": "FSRQ", "sort": "desc",
            "gs": "", "ftype": "", "year": str(year) if year else ""}


class EmClient:
    def __init__(self, settings, limiter, session=None, retry_sleep=time.sleep,
                 on_health=None, base_url: str = BASE_URL):
        self.settings = settings
        self.base_url = base_url
        self.limiter = limiter
        self.session = session or requests.Session()
        self.retry_sleep = retry_sleep
        self.on_health = on_health
        self.log = logging.getLogger("funddm.em.client")

    def get(self, path: str, params: dict | None = None, headers: dict | None = None,
            health_endpoint: str | None = None) -> EmFetchResult:
        """GET 原始响应(任意状态码); 调用方负责结构校验。3 次尝试后 EmFetchError。
        headers: 调用方逐请求覆盖/追加头(如 lsjz 端点按基金 Referer), 与默认
        HEADERS 合并(调用方优先), 不改变默认头行为。
        health_endpoint: 健康簿记端点名(缺省 path)——同一端点多路径变体
        (如 fhsp_<码>.html 逐基金路径)归一到常量键, 退避护栏 is_backed_off
        按 ENDPOINT 精确匹配才能命中。"""
        url = self.base_url + path
        endpoint = health_endpoint or path
        last_err = None
        req_headers = dict(HEADERS)
        req_headers.update(headers or {})
        for attempt in range(3):
            self.limiter.acquire()
            try:
                resp = self.session.get(url, params=params, headers=req_headers,
                                        timeout=self.settings.request_timeout)
            except requests.RequestException as e:
                last_err = f"{type(e).__name__}: {e}"
                self.log.warning("attempt %d network error %s %s", attempt + 1, path, last_err)
            else:
                if resp.status_code not in RETRYABLE:
                    self._health(endpoint, resp.status_code < 400, f"HTTP {resp.status_code}")
                    return EmFetchResult(resp.content, resp.status_code,
                                         resp.headers.get("Content-Type", ""), url)
                last_err = f"HTTP {resp.status_code}"
                self.log.warning("attempt %d %s %s", attempt + 1, path, last_err)
            if attempt < 2:
                self.retry_sleep(self.settings.backoff_base * (2 ** attempt))
        self._health(endpoint, False, last_err or "unknown")
        raise EmFetchError(f"{path} failed after 3 attempts: {last_err}")

    def _health(self, endpoint: str, ok: bool, note: str):
        if self.on_health:
            self.on_health("eastmoney", endpoint, ok, note)


def build_split_params(page_no: int, year: int | None = None) -> dict:
    """拆分列表参数(dt=9 拆分/份额折算; rank=FSRQ 拆分日降序=增量水位线扫描序)。"""
    return {"dt": "9", "page": str(page_no), "rank": "FSRQ", "sort": "desc",
            "gs": "", "ftype": "", "year": str(year) if year else ""}
