"""EmClient 测试: fake session + fake limiter, 无网络无限流等待。"""
import pytest
import requests

from funddm.em.client import EmClient, EmFetchError, build_div_params, build_nav_params


class FakeResp:
    def __init__(self, status=200, content=b"ok", ctype="text/javascript"):
        self.status_code, self.content = status, content
        self.headers = {"Content-Type": ctype}


class FakeSession:
    """按脚本逐次返回 FakeResp 或抛 requests 异常; 记录调用。"""
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers})
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeLimiter:
    def __init__(self):
        self.n = 0

    def acquire(self):
        self.n += 1
        return 0.0


class S:
    request_timeout = 30
    backoff_base = 0.0


def test_build_nav_params_stable_dt():
    p = build_nav_params(2, 500)
    assert p["page"] == "2,500"
    assert p["t"] == "1" and p["lx"] == "0"
    assert p["dt"] == "0"  # 固定值(实证服务端忽略): PARAM_SHA256 幂等稳定
    assert build_nav_params(2, 500) == p


def test_build_div_params():
    p = build_div_params(3, 2026)
    assert p == {"dt": "8", "page": "3", "rank": "FSRQ", "sort": "desc",
                 "gs": "", "ftype": "", "year": "2026"}
    assert build_div_params(1, None)["year"] == ""


def test_get_success_acquires_limiter_once():
    lim, sess = FakeLimiter(), FakeSession([FakeResp(content=b"var db={}")])
    c = EmClient(S, lim, session=sess, retry_sleep=lambda s: None)
    res = c.get("/Data/Fund_JJJZ_Data.aspx", {"page": "1,500"})
    assert res.content == b"var db={}"
    assert res.status_code == 200 and res.content_type == "text/javascript"
    assert lim.n == 1  # 限流项目规则: 每请求必过 limiter
    assert sess.calls[0]["headers"]["Referer"].startswith("https://fund.eastmoney.com")
    assert sess.calls[0]["url"].endswith("/Data/Fund_JJJZ_Data.aspx")


def test_get_retries_on_503_then_success():
    lim, sess = FakeLimiter(), FakeSession([FakeResp(status=503), FakeResp(status=200, content=b"x")])
    c = EmClient(S, lim, session=sess, retry_sleep=lambda s: None)
    assert c.get("/Data/Fund_JJJZ_Data.aspx", {}).content == b"x"
    assert len(sess.calls) == 2
    assert lim.n == 2  # 限流项目规则: 每次尝试必过 limiter


def test_get_exhausts_retries_raises():
    sess = FakeSession([FakeResp(status=502)] * 3)
    c = EmClient(S, FakeLimiter(), session=sess, retry_sleep=lambda s: None)
    with pytest.raises(EmFetchError):
        c.get("/Data/x.aspx", {})
    assert len(sess.calls) == 3


def test_get_non_retryable_404_returned_as_result():
    sess = FakeSession([FakeResp(status=404, content=b"gone")])
    c = EmClient(S, FakeLimiter(), session=sess, retry_sleep=lambda s: None)
    res = c.get("/Data/x.aspx", {})
    assert res.status_code == 404 and res.content == b"gone"
    assert len(sess.calls) == 1  # 404 不重试, 由调用方结构校验兜底


def test_get_network_error_retries_then_raises():
    sess = FakeSession([requests.ConnectionError("boom")] * 3)
    c = EmClient(S, FakeLimiter(), session=sess, retry_sleep=lambda s: None)
    with pytest.raises(EmFetchError):
        c.get("/Data/x.aspx", {})
    assert len(sess.calls) == 3


def test_health_reported_on_final_failure():
    events = []
    sess = FakeSession([FakeResp(status=500)] * 3)
    c = EmClient(S, FakeLimiter(), session=sess, retry_sleep=lambda s: None,
                 on_health=lambda d, e, ok, note: events.append((d, e, ok)))
    with pytest.raises(EmFetchError):
        c.get("/Data/x.aspx", {})
    assert len(events) == 1  # 终态健康簿记一次, 非逐尝试上报
    assert events[-1] == ("eastmoney", "/Data/x.aspx", False)


def test_health_reported_on_success():
    events = []
    sess = FakeSession([FakeResp(status=200)])
    c = EmClient(S, FakeLimiter(), session=sess, retry_sleep=lambda s: None,
                 on_health=lambda d, e, ok, note: events.append((d, e, ok)))
    c.get("/Data/Fund_JJJZ_Data.aspx", {})
    assert events == [("eastmoney", "/Data/Fund_JJJZ_Data.aspx", True)]


def test_get_headers_override_merged():
    sess = FakeSession([FakeResp(status=200)])
    c = EmClient(S, FakeLimiter(), session=sess, retry_sleep=lambda s: None)
    c.get("/f10/lsjz", {}, headers={"Referer": "http://fundf10.eastmoney.com/jjjz_270042.html"})
    sent = sess.calls[0]["headers"]
    assert sent["Referer"] == "http://fundf10.eastmoney.com/jjjz_270042.html"
    assert sent["Accept-Language"].startswith("zh-CN")  # 其余默认头保留
