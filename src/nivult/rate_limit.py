"""Token bucket in-process per le rotte servite da un solo worker."""
from __future__ import annotations

import math
import threading
import time
from collections.abc import Sequence


class RateLimiter:
    def __init__(self, clock=time.monotonic, max_keys: int = 10_000) -> None:
        self._clock = clock
        self._max_keys = max_keys
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, rate: float, burst: int) -> tuple[bool, int]:
        if rate <= 0 or burst <= 0:
            raise ValueError("rate and burst must be positive")
        now = self._clock()
        with self._lock:
            tokens, updated = self._buckets.get(key, (float(burst), now))
            tokens = min(float(burst), tokens + max(0.0, now - updated) * rate)
            if tokens >= 1.0:
                tokens -= 1.0
                allowed, retry_after = True, 0
            else:
                allowed = False
                retry_after = max(1, math.ceil((1.0 - tokens) / rate))
            self._buckets[key] = (tokens, now)
            self._prune(now)
            return allowed, retry_after

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()

    def _prune(self, now: float) -> None:
        if len(self._buckets) <= self._max_keys:
            return
        stale = [key for key, (_, updated) in self._buckets.items()
                 if now - updated >= 300]
        for key in stale:
            del self._buckets[key]
        while len(self._buckets) > self._max_keys:
            oldest = min(self._buckets, key=lambda key: self._buckets[key][1])
            del self._buckets[oldest]


class SlidingWindowRateLimiter:
    def __init__(self, clock=time.monotonic, max_keys: int = 10_000) -> None:
        self._clock = clock
        self._max_keys = max_keys
        self._buckets: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, windows: Sequence[tuple[int, int]]) -> tuple[bool, dict[str, str]]:
        if not windows or any(limit <= 0 or period <= 0 for limit, period in windows):
            raise ValueError("windows must contain positive limits and periods")
        now = self._clock()
        longest = max(period for _, period in windows)
        with self._lock:
            events = [t for t in self._buckets.get(key, []) if now - t < longest]
            status = []
            blocked = None
            for limit, period in windows:
                current = [t for t in events if now - t < period]
                remaining = max(0, limit - len(current))
                reset = max(0, math.ceil(period - (now - current[0]))) if current else period
                status.append((limit, remaining, reset, current))
                if len(current) >= limit:
                    candidate = (reset, limit, period)
                    if blocked is None or candidate[0] > blocked[0]:
                        blocked = candidate
            if blocked is not None:
                retry, limit, period = blocked
                self._buckets[key] = events
                self._prune(now, longest)
                return False, {
                    "Retry-After": str(max(1, retry)),
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(max(1, retry)),
                    "X-RateLimit-Window": str(period),
                    "Cache-Control": "no-store",
                }
            events.append(now)
            self._buckets[key] = events
            status = [(limit, max(0, remaining - 1), reset, current)
                      for limit, remaining, reset, current in status]
            tightest = min(status, key=lambda item: item[1] / item[0])
            limit, remaining, _, current = tightest
            period = next(period for (lim, period), entry in zip(windows, status)
                          if entry is tightest)
            reset = max(1, math.ceil(period - (now - current[0]))) if current else period
            self._prune(now, longest)
            return True, {
                "X-RateLimit-Limit": str(limit),
                "X-RateLimit-Remaining": str(remaining),
                "X-RateLimit-Reset": str(reset),
                "X-RateLimit-Window": str(period),
            }

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()

    def _prune(self, now: float, longest: int) -> None:
        if len(self._buckets) <= self._max_keys:
            return
        stale = [key for key, events in self._buckets.items()
                 if not events or now - events[-1] >= longest]
        for key in stale:
            del self._buckets[key]
        while len(self._buckets) > self._max_keys:
            oldest = min(self._buckets, key=lambda key: self._buckets[key][-1])
            del self._buckets[oldest]
