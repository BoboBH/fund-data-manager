import time
from funddm.coord.ratelimit import LocalRateLimiter

def test_paces_requests(monkeypatch):
    sleeps = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    limiter = LocalRateLimiter(min_interval=0.5, max_interval=0.6, _clock=lambda: 1000.0)
    limiter.acquire()          # 第一次: next_ok=1000.55, 不需 sleep（时钟未推进）
    assert sleeps == []
    limiter.acquire(_now=1000.0)  # 时钟仍在 1000.0 → 需 sleep ~0.55
    assert 0.4 <= sleeps[-1] <= 0.7

def test_jitter_bounds(monkeypatch):
    limiter = LocalRateLimiter(min_interval=0.5, max_interval=0.6, _clock=lambda: 0.0)
    limiter.acquire(_now=0.0)
    assert 0.5 <= limiter.next_ok <= 0.6
