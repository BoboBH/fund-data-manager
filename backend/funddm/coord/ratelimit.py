from __future__ import annotations
import random, threading, time

class BaseRateLimiter:
    """接口固定：acquire() 阻塞到本请求获准发出。Plan 2 提供 RedisRateLimiter 同接口实现。"""
    def acquire(self, _now: float | None = None) -> float:
        raise NotImplementedError

class LocalRateLimiter(BaseRateLimiter):
    """进程内全局限速：任何时刻只放行一个请求，间隔 uniform(min,max) 秒抖动。"""
    def __init__(self, min_interval: float, max_interval: float,
                 _clock=time.monotonic):
        assert 0 < min_interval <= max_interval
        self.min_interval, self.max_interval = min_interval, max_interval
        self._clock = _clock
        self.next_ok = 0.0
        self._lock = threading.Lock()

    def acquire(self, _now: float | None = None) -> float:
        now = self._clock() if _now is None else _now
        with self._lock:
            wait = self.next_ok - now
            self.next_ok = max(self.next_ok, now) + random.uniform(
                self.min_interval, self.max_interval)
        if wait > 0:
            time.sleep(wait)
        return max(wait, 0.0)
