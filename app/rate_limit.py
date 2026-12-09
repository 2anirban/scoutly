"""Thread-safe per-candidate sliding-window rate limiter (returns HTTP 429 + Retry-After)."""
import math
import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, status


class SlidingWindowRateLimiter:
    def __init__(self, max_requests: int = 10, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[int, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()

    def enforce(self, key: int) -> None:
        with self._lock:
            now = time.monotonic()
            cutoff = now - self.window_seconds
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                retry_after = max(1, math.ceil(self.window_seconds - (now - bucket[0])))
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Rate limit exceeded. Please retry later.",
                    headers={"Retry-After": str(retry_after)},
                )

            bucket.append(now)


scout_rate_limiter = SlidingWindowRateLimiter(max_requests=10, window_seconds=60)
delete_approval_rate_limiter = SlidingWindowRateLimiter(max_requests=5, window_seconds=60)
