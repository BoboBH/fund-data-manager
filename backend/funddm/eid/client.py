from __future__ import annotations
import json, logging, random, time
import requests

from funddm.eid.endpoints import ENDPOINTS

HEADERS = {
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://eid.csrc.gov.cn/fund/disclose/index.html",
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "X-Requested-With": "XMLHttpRequest",
}
RETRYABLE = {429, 500, 502, 503, 504}

class EidFetchError(RuntimeError):
    pass

class EidClient:
    """全站唯一 HTTP 出口。domain 取路径第二段(/fund/xxx)用于健康簿记。"""
    def __init__(self, settings, limiter, session=None, retry_sleep=time.sleep,
                 on_health=None, base_url=None):
        from funddm.config import get_settings
        self.settings = settings or get_settings()
        self.base_url = base_url or self.settings.base_url
        self.limiter = limiter
        self.session = session or requests.Session()
        self.retry_sleep = retry_sleep
        self.on_health = on_health
        self.log = logging.getLogger("funddm.client")

    def get(self, path: str, params: dict | None = None) -> "FetchResult":
        """返回原始响应(任意状态码);调用方负责校验内容"""
        url = self.base_url + path
        domain = path.strip("/").split("/")[1] if path.count("/") >= 2 else "misc"
        last_err = None
        for attempt in range(3):
            self.limiter.acquire()
            try:
                resp = self.session.get(url, params=params, headers=HEADERS,
                                        timeout=self.settings.request_timeout)
            except requests.RequestException as e:
                last_err = f"{type(e).__name__}: {e}"
                self.log.warning("attempt %d network error %s %s", attempt + 1, path, last_err)
            else:
                if resp.status_code not in RETRYABLE:
                    self._health(domain, path, resp.status_code < 400, f"HTTP {resp.status_code}")
                    return FetchResult(resp.content, resp.status_code,
                                       resp.headers.get("Content-Type", ""), url)
                last_err = f"HTTP {resp.status_code}"
                self.log.warning("attempt %d %s %s", attempt + 1, path, last_err)
            if attempt < 2:
                self.retry_sleep(self.settings.backoff_base * (2 ** attempt))
        self._health(domain, path, False, last_err or "unknown")
        raise EidFetchError(f"{path} failed after 3 attempts: {last_err}")

    def get_json(self, path: str, params: dict | None = None) -> dict:
        """GET 并解析 JSON。缓存最近一次响应于 _last_result；
        注意辅助请求(如字典)会覆盖——fetch_page 内保持业务请求为最后一次调用。"""
        r = self.get(path, params)
        self._last_result = r
        try:
            return json.loads(r.content)
        except ValueError as e:
            raise EidFetchError(f"{path} non-JSON body ({r.content_type}): {e}") from e

    def _post(self, path: str, data: dict) -> "FetchResult":
        """单次表单 POST(不重试——validate 等非关键探测)。节流后发出, 网络
        异常带健康簿记上抛, 调用方兜底折叠。"""
        url = self.base_url + path
        domain = path.strip("/").split("/")[1] if path.count("/") >= 2 else "misc"
        self.limiter.acquire()
        try:
            resp = self.session.post(url, data=data, headers=HEADERS,
                                     timeout=self.settings.request_timeout)
        except requests.RequestException as e:
            self._health(domain, path, False, f"{type(e).__name__}: {e}")
            raise
        self._health(domain, path, resp.status_code < 400, f"HTTP {resp.status_code}")
        return FetchResult(resp.content, resp.status_code,
                           resp.headers.get("Content-Type", ""), url)

    def validate_fund(self, code: str) -> str | None:
        """validate_fund.do 在架探测: 表单 {'cFundCode': code, 't': 随机} 单次 POST。
        isSuccess=true → str(fundId); 不在架(QDII 美元份额等)/HTTP 非 200/非 JSON/
        网络异常 → None(不外抛不重试, 探测失败不阻断批量)。"""
        data = {"cFundCode": code, "t": f"{random.random():.16f}"}
        try:
            r = self._post(ENDPOINTS["validate"], data)
        except requests.RequestException as e:
            self.log.warning("validate_fund %s network error: %s", code, e)
            return None
        if r.status_code != 200:
            self.log.warning("validate_fund %s HTTP %s", code, r.status_code)
            return None
        try:
            d = json.loads(r.content)
        except ValueError:
            self.log.warning("validate_fund %s non-JSON body (%s)", code, r.content_type)
            return None
        if not d.get("isSuccess"):
            return None
        fid = d.get("fundId")
        if fid is None:
            self.log.warning("validate_fund %s isSuccess but no fundId", code)
            return None
        return str(fid)

    def _health(self, domain, endpoint, ok, note):
        if self.on_health:
            self.on_health(domain, endpoint, ok, note)

class FetchResult:
    def __init__(self, content: bytes, status_code: int, content_type: str, url: str):
        self.content, self.status_code = content, status_code
        self.content_type, self.url = content_type, url
