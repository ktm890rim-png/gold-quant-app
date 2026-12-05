"""Thread-safe, process-local request and login guards (stdlib only).

Keep one shared instance per worker, not one per request. State is in memory,
is retained for the instance's lifetime, and is neither persisted nor shared
between workers. Use trusted client IDs and canonical route paths, never
passwords or raw URLs containing secrets. No routes are automatically guarded.

Example for a handler or a future FastAPI dependency::

    guard = RateGuard()
    allowed, retry_after_s = guard.check(("/manual/order", client_id))

On denial the caller can return HTTP 429 with Retry-After rounded UP to whole
seconds. LoginAttemptGuard.check() does not record outcomes: call it before
attempting authentication, then record_failure() or record_success() afterward.
Neither guard sleeps, performs authentication, nor raises HTTP exceptions.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from threading import Lock
from time import monotonic
from types import MappingProxyType
from typing import Callable, Dict, Hashable, Mapping, Optional, Tuple

__all__ = ["RateLimit", "DEFAULT_ENDPOINT_RATES", "RateGuard", "LoginAttemptGuard"]


@dataclass(frozen=True)
class RateLimit:
    """Refill rate in tokens/second and maximum burst (one token/request)."""

    rate_per_s: float = 10.0
    burst: float = 20.0

    def __post_init__(self) -> None:
        if not isfinite(self.rate_per_s) or self.rate_per_s <= 0:
            raise ValueError("rate_per_s must be finite and positive")
        if not isfinite(self.burst) or self.burst < 1:
            raise ValueError("burst must be finite and at least one")


# Conservative starter policies, overridable per instance. Rates are per client.
DEFAULT_ENDPOINT_RATES: Mapping[str, RateLimit] = MappingProxyType({
    "/manual/order": RateLimit(1.0, 3),
    "/gateway/login": RateLimit(1.0 / 10, 3),
    "/ai/analyze": RateLimit(1.0 / 10, 2),
    "/ai/test": RateLimit(1.0 / 30, 1),
    "/agents/discuss": RateLimit(1.0 / 30, 1),
})


class RateGuard:
    """Token buckets indexed by ``(canonical_endpoint, client_id)``.

    ``endpoint_rates`` overrides selected built-in policies; other endpoints
    use ``default``. Configuration is copied at construction. ``clock`` must
    return monotonic seconds; inject a fake clock for deterministic checks.
    Successful checks consume one token, denials consume none. Retry times
    are advisory: concurrent requests may consume the next available token.
    """

    def __init__(
        self,
        *,
        default: RateLimit = RateLimit(),
        endpoint_rates: Optional[Mapping[str, RateLimit]] = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        rates = dict(DEFAULT_ENDPOINT_RATES)
        if endpoint_rates is not None:
            rates.update(endpoint_rates)
        if not isinstance(default, RateLimit) or any(
            not isinstance(policy, RateLimit) for policy in rates.values()
        ):
            raise TypeError("policies must be RateLimit instances")
        self._default = default
        self._rates = rates
        self._clock = clock
        self._lock = Lock()
        self._buckets: Dict[Tuple[str, Hashable], Tuple[float, float]] = {}

    def check(self, key: Tuple[str, Hashable]) -> Tuple[bool, float]:
        """Consume one token if available; return ``(allowed, retry_after_s)``."""
        if not isinstance(key, tuple) or len(key) != 2 or not isinstance(key[0], str):
            raise TypeError("key must be an (endpoint, client_id) tuple")
        policy = self._rates.get(key[0], self._default)
        with self._lock:
            now = self._clock()
            tokens, previous = self._buckets.get(key, (policy.burst, now))
            # Also tolerate a test clock moving backward without minting tokens.
            now = max(now, previous)
            tokens = min(policy.burst, tokens + (now - previous) * policy.rate_per_s)
            allowed = tokens >= 1.0
            if allowed:
                tokens -= 1.0
            self._buckets[key] = (tokens, now)
            return allowed, 0.0 if allowed else (1.0 - tokens) / policy.rate_per_s


class LoginAttemptGuard:
    """Generic failure backoff keyed by any hashable, non-secret identifier.

    The threshold-th failure starts ``base_delay_s`` seconds of backoff.
    Each subsequent failure doubles it, up to ``max_delay_s``. Expiry allows
    another attempt but retains failure history until record_success().
    check() is a read-only eligibility check, not a reservation: callers must
    record each completed attempt, and concurrent attempts may be in flight.
    """

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        base_delay_s: float = 1.0,
        max_delay_s: float = 300.0,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if (isinstance(failure_threshold, bool)
                or not isinstance(failure_threshold, int) or failure_threshold < 1):
            raise ValueError("failure_threshold must be a positive integer")
        if not isfinite(base_delay_s) or base_delay_s <= 0:
            raise ValueError("base_delay_s must be finite and positive")
        if not isfinite(max_delay_s) or max_delay_s < base_delay_s:
            raise ValueError("max_delay_s must be finite and >= base_delay_s")
        self._threshold = failure_threshold
        self._base = base_delay_s
        self._maximum = max_delay_s
        self._clock = clock
        self._lock = Lock()
        # failure count, current delay, blocked-until monotonic timestamp
        self._attempts: Dict[Hashable, Tuple[int, float, float]] = {}

    def check(self, key: Hashable) -> Tuple[bool, float]:
        """Return eligibility without adding failures or extending a lockout."""
        with self._lock:
            state = self._attempts.get(key)
            if state is None:
                return True, 0.0
            remaining = max(0.0, state[2] - self._clock())
            return remaining == 0.0, remaining

    def record_failure(self, key: Hashable) -> None:
        """Record a failed attempt and start or extend its capped backoff."""
        with self._lock:
            failures, delay, until = self._attempts.get(key, (0, 0.0, 0.0))
            # Saturate the count and double only a bounded delay, avoiding
            # enormous exponents even under prolonged failure floods.
            failures = min(failures + 1, self._threshold)
            if failures >= self._threshold:
                delay = self._base if delay == 0.0 else min(self._maximum, delay * 2)
                until = max(until, self._clock() + delay)
            self._attempts[key] = (failures, delay, until)

    def record_success(self, key: Hashable) -> None:
        """Clear failure history after the caller authenticates successfully."""
        with self._lock:
            self._attempts.pop(key, None)
