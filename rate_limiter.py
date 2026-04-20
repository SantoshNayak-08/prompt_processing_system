"""
Global rate limiter using Redis to enforce a maximum number of provider calls
within a sliding time window.

The token‑bucket algorithm allows short bursts while ensuring a consistent
average rate over time【549830084260922†L20-L33】.  Each call records its
timestamp in a Redis sorted set; expired entries (older than the window)
are removed on each check.  If the number of requests in the window
exceeds the configured limit, the caller waits until a token becomes
available.

Note: This implementation depends on a running Redis server.  Ensure
``redis-py`` is installed and that the ``REDIS_URL`` environment
variable points to a reachable Redis instance.
"""

import os
import time
from dataclasses import dataclass
from typing import Optional

import redis


@dataclass
class RateLimiter:
    """A sliding‑window rate limiter backed by Redis sorted sets."""

    limit: int = 300  # maximum number of calls allowed in the window
    window_seconds: int = 60  # sliding window size in seconds
    redis_url: str = "redis://localhost:6379/2"  # separate DB for limiter
    set_name: str = "rate_limiter:calls"  # key for sorted set

    def __post_init__(self) -> None:
        self.redis = redis.Redis.from_url(self.redis_url)

    def _acquire(self) -> bool:
        """Attempt to record a call.  Returns True if allowed, False if limit hit."""
        now_ms = int(time.time() * 1000)
        window_start_ms = now_ms - (self.window_seconds * 1000)
        pipe = self.redis.pipeline()
        # Remove entries older than the window
        pipe.zremrangebyscore(self.set_name, 0, window_start_ms)
        # Add the current timestamp
        pipe.zadd(self.set_name, {str(now_ms): now_ms})
        # Count the number of calls in the window
        pipe.zcard(self.set_name)
        # Set a TTL on the set so it expires if unused
        pipe.expire(self.set_name, self.window_seconds)
        _, _, count, _ = pipe.execute()
        return count <= self.limit

    def wait_for_token(self, sleep_interval: float = 0.1) -> None:
        """Block until a call can be made without exceeding the rate limit.

        Args:
            sleep_interval: Duration (in seconds) to wait between retries.
        """
        while True:
            if self._acquire():
                return
            # Wait briefly before retrying; backoff could be introduced here
            time.sleep(sleep_interval)


def _load_rate_limit() -> int:
    value = os.getenv("RATE_LIMIT")
    try:
        return int(value) if value else 300
    except ValueError:
        return 300


# Instantiate global rate limiter using environment configuration
rate_limiter = RateLimiter(
    limit=_load_rate_limit(),
    window_seconds=60,
    redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/2"),
)