import pytest, responses
from funddm.coord.ratelimit import LocalRateLimiter
from funddm.eid.client import EidClient, EidFetchError

S = "https://eid.csrc.gov.cn"
URL = S + "/fund/disclose/publicAfficheSearchData.json"

class NoSleepLimiter(LocalRateLimiter):
    def __init__(self):
        # acquire 已被覆写,间隔值不生效;父类断言要求 min>0,故用极小合法值
        super().__init__(0.001, 0.001)
    def acquire(self, _now=None): return 0.0

def make(client_kwargs=None):
    return EidClient(settings=None, limiter=NoSleepLimiter(),
                     retry_sleep=lambda s: None, **(client_kwargs or {}))

@responses.activate
def test_get_json_ok():
    responses.add(responses.GET, URL, json={"ok": 1}, status=200)
    r = make().get_json("/fund/disclose/publicAfficheSearchData.json", {})
    assert r == {"ok": 1}

@responses.activate
def test_retry_on_5xx_then_success():
    responses.add(responses.GET, URL, status=502)
    responses.add(responses.GET, URL, status=502)
    responses.add(responses.GET, URL, json={"ok": 2}, status=200)
    assert make().get_json("/fund/disclose/publicAfficheSearchData.json", {}) == {"ok": 2}

@responses.activate
def test_gives_up_after_3_failures():
    for _ in range(3):
        responses.add(responses.GET, URL, status=503)
    health = []
    with pytest.raises(EidFetchError):
        make(client_kwargs={"on_health": lambda d, e, ok, note: health.append((ok, note))}).get_json(
            "/fund/disclose/publicAfficheSearchData.json", {})
    assert health[-1][0] is False

@responses.activate
def test_headers_sent():
    responses.add(responses.GET, URL, json={}, status=200)
    make().get_json("/fund/disclose/publicAfficheSearchData.json", {})
    req = responses.calls[0].request
    assert "eid.csrc.gov.cn" in req.headers["Referer"]
    assert req.headers["X-Requested-With"] == "XMLHttpRequest"
    assert "Mozilla/5.0" in req.headers["User-Agent"]
