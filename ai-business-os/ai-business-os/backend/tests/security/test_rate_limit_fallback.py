"""Bounded local fallback for the rate limiter (no Redis needed).

Owner decision, 13 Dec 2026: when Redis/Upstash is unreachable or rejects
commands (Upstash free tier: "ERR max requests limit exceeded"), auth must
stay available but attempts must stay limited, and memory must stay bounded.
"""
import os

os.environ.setdefault("SECRET_KEY", "test-secret-key-must-be-32-chars-long!!")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://nexus:nexus@127.0.0.1:5432/nexus")

import pytest  # noqa: E402
from redis.exceptions import ConnectionError as RedisConnectionError  # noqa: E402
from redis.exceptions import ResponseError, TimeoutError as RedisTimeoutError  # noqa: E402

from app.core.exceptions import RateLimitExceededError  # noqa: E402
from app.core.rate_limit import LocalFallbackLimiter, RateLimiter  # noqa: E402


class _FailingRedis:
    """Stands in for a Redis client whose every command fails."""

    def __init__(self, exc: Exception):
        self.exc = exc
        self.calls = 0

    async def incr(self, key):
        self.calls += 1
        raise self.exc

    async def expire(self, key, seconds):  # pragma: no cover - never reached
        raise self.exc


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [
        RedisConnectionError("Connection refused"),
        RedisTimeoutError("Timeout reading from socket"),
        ResponseError("ERR max requests limit exceeded. Limit: 500000, Usage: 500000"),
    ],
    ids=["unreachable", "timeout", "upstash-quota-exhausted"],
)
async def test_limit_still_applies_when_redis_fails(exc):
    redis = _FailingRedis(exc)
    limiter = RateLimiter(redis, limit=10, window_seconds=60, fallback=LocalFallbackLimiter(1000))
    for _ in range(10):
        await limiter.check("auth.login:203.0.113.7")  # 10 allowed: no auth outage
    with pytest.raises(RateLimitExceededError):
        await limiter.check("auth.login:203.0.113.7")  # 11th rejected
    assert redis.calls == 11  # Redis is still tried first on every request


@pytest.mark.asyncio
async def test_fallback_budgets_are_per_identity():
    limiter = RateLimiter(
        _FailingRedis(RedisConnectionError("down")), limit=1, window_seconds=60,
        fallback=LocalFallbackLimiter(1000),
    )
    await limiter.check("auth.login:198.51.100.1")
    await limiter.check("auth.login:198.51.100.2")  # different client: own budget
    with pytest.raises(RateLimitExceededError):
        await limiter.check("auth.login:198.51.100.1")


def test_window_rolls_over():
    fb = LocalFallbackLimiter(1000)
    assert fb.hit("k", window_seconds=60, now=1_000_000.0) == 1
    assert fb.hit("k", window_seconds=60, now=1_000_010.0) == 2
    assert fb.hit("k", window_seconds=60, now=1_000_000.0 + 60) == 1  # next window


def test_memory_is_bounded_and_overflow_is_still_limited():
    fb = LocalFallbackLimiter(max_keys=100)
    now = 2_000_000.0
    counts = [fb.hit(f"auth.login:10.0.{i // 256}.{i % 256}", window_seconds=60, now=now) for i in range(5000)]
    assert len(fb) <= 100  # bounded no matter how many identities
    # Identities beyond capacity share ONE overflow counter for the prefix,
    # so rotating identities cannot buy unlimited attempts.
    assert max(counts) > 10
    assert counts[-1] == 5000 - 100  # identities 101..5000 share one counter


def test_expired_windows_are_pruned_before_overflow():
    fb = LocalFallbackLimiter(max_keys=100)
    for i in range(100):
        fb.hit(f"auth.login:old{i}", window_seconds=60, now=3_000_000.0)
    # A later window: stale counters are dropped, new identity gets its own counter.
    assert fb.hit("auth.login:new", window_seconds=60, now=3_000_000.0 + 120) == 1
    assert len(fb) == 1


def test_redis_client_verifies_tls_hostname(monkeypatch):
    from app.core import rate_limit

    captured = {}

    def fake_from_url(url, **kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(rate_limit.Redis, "from_url", staticmethod(fake_from_url))
    monkeypatch.setattr(rate_limit, "_redis_client", None)
    monkeypatch.setattr(rate_limit.settings, "REDIS_URL", "rediss://default:pw@cache.example.com:6379/0")
    rate_limit.get_redis_client()
    assert captured.get("ssl_check_hostname") is True
    monkeypatch.setattr(rate_limit, "_redis_client", None)
