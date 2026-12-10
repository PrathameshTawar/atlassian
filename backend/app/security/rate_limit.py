from __future__ import annotations

import threading
import time
from collections import deque

from fastapi import HTTPException, status


class SiteRateLimiter:
    """Sliding-window 60-second per-site (cloudId) rate limiter."""

    def __init__(self, max_requests_per_minute: int = 60, window_seconds: float = 60.0) -> None:
        self._max_requests = max(1, max_requests_per_minute)
        self._window_seconds = window_seconds
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def check_rate_limit(self, site_key: str) -> None:
        now = time.monotonic()
        cutoff = now - self._window_seconds
        with self._lock:
            bucket = self._buckets.setdefault(site_key or "default", deque())
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self._max_requests:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Per-site rate limit exceeded; retry in a few seconds.",
                )
            bucket.append(now)
