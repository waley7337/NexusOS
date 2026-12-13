"""Redis-backed rate limiting for high-risk, unauthenticated endpoints.

Scope (P1 — infrastructure already exists: `redis` is a declared dependency
and `REDIS_URL` is already configured): login, register, forgot-password,
reset-password, and refresh. These are the endpoints an attacker can hit
without holding any credential, so IP-based limiting is the right default
axis (a per-user limit doesn't help until *after* authentication succeeds).

Client-identity resolution (Part 3.1 remediation, SEC-001): the rate-limit
key is derived from `app.core.client_ip.resolve_client_identity()`, the one
centralized trusted-proxy boundary in this codebase. This module does not
parse `X-Forwarded-For` itself — see `client_ip.py` for the full algorithm
and rationale. Practical effect: with the safe-by-default
`TRUSTED_PROXY_MODE=none`, behavior is unchanged from before this
remediation (the real TCP peer is always the key); once a deployment
verifies and configures its real edge/proxy CIDR ranges via
`TRUSTED_PROXY_NETWORKS`, distinct real clients behind that trusted proxy
resolve to distinct rate-limit buckets instead of all colliding into one.

Design notes:
  * Fixed-window counter via `INCR` + `EXPIRE` — the simplest correct
    primitive for this, and atomic enough for rate limiting (a rare
    boundary double-count is an acceptable trade for avoiding Lua scripts
    or transactions here).
  * One shared `redis.asyncio` client, created lazily and reused across
    requests (a connection pool, not one connection per request).
  * On Redis errors (connection refused, timeout, TLS failure, or a
    provider rejection such as Upstash's free-tier "ERR max requests limit
    exceeded") the request is NOT allowed unchecked: it is counted by a
    bounded in-process fallback (`LocalFallbackLimiter`) with the same limit
    and window, and a warning is logged. Owner decision (13 Dec 2026): an
    infrastructure incident must neither become an auth outage nor allow
    unrestricted authentication attempts. The fallback is per process
    (see deploy/render-free/LIMITATIONS.md); Redis stays the primary,
    shared store.
"""
import time
from collections import OrderedDict

import structlog
from fastapi import Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.client_ip import resolve_client_identity
from app.core.config import settings
from app.core.exceptions import RateLimitExceededError

logger = structlog.get_logger("app.rate_limit")

_redis_client: Redis | None = None


def get_redis_client() -> Redis:
    global _redis_client
    if _redis_client is None:
        url = str(settings.REDIS_URL)
        # rediss:// = TLS. redis-py 5 verifies the certificate chain
        # (ssl_cert_reqs=required) but NOT the hostname unless asked; full
        # verification is mandatory (owner decision, 13 Dec 2026).
        tls = {"ssl_check_hostname": True} if url.startswith("rediss://") else {}
        _redis_client = Redis.from_url(
            url,
            **tls,
            decode_responses=True,
            socket_connect_timeout=settings.REDIS_CONNECT_TIMEOUT_SECONDS,
            socket_timeout=settings.REDIS_SOCKET_TIMEOUT_SECONDS,
            # redis-py 5 sends CLIENT SETINFO (two commands) on every new
            # connection. Metered providers (Upstash free: commands/month)
            # count them; they carry no value here.
            lib_name=None,
            lib_version=None,
        )
    return _redis_client


async def close_redis_client() -> None:
    global _redis_client
    if _redis_client is not None:
        await _redis_client.aclose()
        _redis_client = None


class LocalFallbackLimiter:
    """Bounded in-process fixed-window counters, used ONLY while Redis is
    unreachable or rejects commands (e.g. Upstash "ERR max requests limit
    exceeded"). Owner decision (13 Dec): an infrastructure incident must not
    turn into unrestricted authentication attempts.

    Guarantees:
      * Same `limit` / `window_seconds` as the Redis path, so a client gets
        at most `limit` attempts per window from each app process.
      * Memory is bounded: at most `max_keys` counters. Counters from past
        windows are pruned first; if the table is still full, new identities
        share one overflow counter per (prefix, window), which is itself
        limited, so rotating identities cannot buy unlimited attempts or
        unbounded memory.
      * No awaits inside `hit`, so it is atomic on the event loop.

    Limits (documented): counters are per process. With N instances a
    client gets at most N x limit attempts per window while Redis is down
    (Render free runs one instance), and counters reset on restart.
    """

    def __init__(self, max_keys: int) -> None:
        self.max_keys = max_keys
        # key -> (count, window_end_epoch); insertion order ~ creation time.
        self._counts: OrderedDict[str, tuple[int, int]] = OrderedDict()

    def _prune(self, now: float) -> None:
        expired = [k for k, (_, end) in self._counts.items() if end <= now]
        for k in expired:
            del self._counts[k]

    def hit(self, key: str, *, window_seconds: int, now: float | None = None) -> int:
        now = time.time() if now is None else now
        window = int(now) // window_seconds
        window_end = (window + 1) * window_seconds
        bucket = f"{key}:{window}"
        if bucket not in self._counts and len(self._counts) >= self.max_keys:
            self._prune(now)
            if len(self._counts) >= self.max_keys:
                prefix = key.split(":", 1)[0]
                bucket = f"__overflow__:{prefix}:{window}"
                if bucket not in self._counts:
                    # Make room for the shared overflow counter itself.
                    self._counts.popitem(last=False)
        count, _ = self._counts.get(bucket, (0, window_end))
        count += 1
        self._counts[bucket] = (count, window_end)
        return count

    def __len__(self) -> int:
        return len(self._counts)

_fallback: LocalFallbackLimiter | None = None


def get_fallback_limiter() -> LocalFallbackLimiter:
    global _fallback
    if _fallback is None:
        _fallback = LocalFallbackLimiter(settings.RATE_LIMIT_FALLBACK_MAX_KEYS)
    return _fallback


class RateLimiter:
    """Fixed-window limiter: `limit` requests per `window_seconds`, keyed by
    an arbitrary caller-supplied identity string (IP, email, etc.)."""

    def __init__(
        self,
        redis: Redis,
        *,
        limit: int,
        window_seconds: int,
        fallback: LocalFallbackLimiter | None = None,
    ):
        self.redis = redis
        self.limit = limit
        self.window_seconds = window_seconds
        self.fallback = fallback if fallback is not None else get_fallback_limiter()

    async def check(self, key: str) -> None:
        """Raises `RateLimitExceededError` if `key` has exceeded its budget
        for the current window. On any Redis-level error the bounded local
        fallback counts the request instead, so the limit still applies."""
        window = int(time.time()) // self.window_seconds
        redis_key = f"ratelimit:{key}:{window}"
        try:
            count = await self.redis.incr(redis_key)
            if count == 1:
                # Only the request that created the counter sets its TTL —
                # avoids resetting the window's expiry on every hit.
                await self.redis.expire(redis_key, self.window_seconds)
        except RedisError as exc:
            logger.warning(
                "rate_limit.backend_unavailable",
                key_prefix=key.split(":")[0],
                error=type(exc).__name__,
                fallback="local",
            )
            count = self.fallback.hit(key, window_seconds=self.window_seconds)

        if count > self.limit:
            raise RateLimitExceededError(
                details={"retry_after_seconds": self.window_seconds}
            )


def rate_limit(key_prefix: str, *, limit: int | None = None, window_seconds: int = 60):
    """FastAPI dependency factory: `Depends(rate_limit("login", limit=10))`.

    Keys by resolved client IP — the only identity available before
    authentication succeeds — via the centralized trusted-proxy boundary in
    `app.core.client_ip`. See that module for exactly when/how a forwarded
    header can influence the resolved IP; this dependency never parses one
    itself.
    """
    effective_limit = limit if limit is not None else settings.RATE_LIMIT_PER_MINUTE

    async def dependency(request: Request) -> None:
        if not settings.RATE_LIMIT_ENABLED:
            return
        identity = resolve_client_identity(request)
        client_key = identity.resolved_ip or "unknown"
        redis = get_redis_client()
        limiter = RateLimiter(redis, limit=effective_limit, window_seconds=window_seconds)
        await limiter.check(f"{key_prefix}:{client_key}")

    return dependency
