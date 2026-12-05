"""Process-local heartbeat aggregation; standard library only, no worker threads.

Use ``register('feed', stale_after_s=10)`` to monitor a component before
its first beat, then call ``heartbeat('feed', detail='bars flowing')``.
Beating an unknown name registers it automatically. Gateway, feed,
auto-loop and individual AI providers can all use arbitrary unique names.
``status()`` returns a name-keyed JSON-compatible snapshot.

Age >= stale_after_s is stale; age >= down_after_s is down. The default
down threshold is three times the stale threshold. Unbeaten registrations
are down with age None. Detail describes the latest beat (or gateway
condition); state is the worse of that condition and heartbeat freshness.

Missed-beat transitions are detected on status reads and before new beats,
not by a background timer. A late beat therefore records an outage even
without polling; intermediate states between observations are not invented.
Events have monotonic observation timestamps, not wall-clock timestamps.
Instances are independent and thread-safe. The module functions share one
default instance. Nothing connects to MT5 or performs trading operations.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
import math
from threading import RLock
import time
from typing import Callable

__all__ = [
    'HeartbeatMonitor', 'gateway_status', 'register', 'heartbeat',
    'heartbeat_gateway', 'status', 'events',
]

_SEVERITY = {'ok': 0, 'stale': 1, 'down': 2}


def _positive_seconds(value: float) -> float:
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError('Heartbeat thresholds must be finite positive seconds')
    return value


def gateway_status(snapshot: Mapping) -> dict:
    """Interpret a caller-supplied ``LoginManager.status()`` snapshot.

    Returns ``{state, detail}`` without copying account identifiers, terminal
    paths or error messages. Disconnection/stub mode is down; missing account
    data, disabled trading, read-only access or a reported error is stale.
    ``last_login_at`` is a login timestamp, never treated as a heartbeat.
    """
    if not isinstance(snapshot, Mapping):
        raise TypeError('Gateway status must be a mapping')
    terminal = snapshot.get('terminal')
    terminal = terminal if isinstance(terminal, Mapping) else {}
    account = snapshot.get('account')
    if terminal.get('available') is False or terminal.get('stub'):
        return {'state': 'down', 'detail': 'MT5 terminal unavailable'}
    if not snapshot.get('connected') or terminal.get('connected') is False:
        return {'state': 'down', 'detail': 'Gateway disconnected'}
    if not isinstance(account, Mapping) or not account:
        return {'state': 'stale', 'detail': 'Account snapshot unavailable'}
    if (account.get('read_only') or account.get('trade_allowed') is False
            or account.get('trade_expert') is False):
        return {'state': 'stale', 'detail': 'Account trading unavailable or read-only'}
    if terminal.get('trade_allowed') is False or terminal.get('tradeapi_disabled'):
        return {'state': 'stale', 'detail': 'Terminal trading disabled'}
    if snapshot.get('last_error'):
        return {'state': 'stale', 'detail': 'Gateway reports an error'}
    return {'state': 'ok', 'detail': 'Gateway connected'}


class HeartbeatMonitor:
    """Configurable heartbeat registry with an injectable monotonic clock."""

    def __init__(self, stale_after_s: float = 30.0,
                 down_after_s: float | None = None, *,
                 clock: Callable[[], float] = time.monotonic,
                 max_events: int = 100):
        self._stale = _positive_seconds(stale_after_s)
        self._down = _positive_seconds(
            down_after_s if down_after_s is not None else 3 * self._stale)
        if self._down <= self._stale:
            raise ValueError('down_after_s must exceed stale_after_s')
        if isinstance(max_events, bool) or not isinstance(max_events, int) or max_events < 1:
            raise ValueError('max_events must be a positive integer')
        self._clock = clock
        self._components: dict[str, dict] = {}
        self._events: deque[dict] = deque(maxlen=max_events)
        self._lock = RLock()

    def register(self, name: str, *, stale_after_s: float | None = None,
                 down_after_s: float | None = None) -> None:
        """Register once; duplicate registration preserves history and config.

        A custom stale threshold defaults down to three times that threshold.
        With neither override, the monitor's defaults apply.
        """
        if not isinstance(name, str) or not name.strip():
            raise ValueError('Component name must be a nonempty string')
        stale = self._stale if stale_after_s is None else _positive_seconds(stale_after_s)
        down = _positive_seconds(down_after_s) if down_after_s is not None else (
            self._down if stale_after_s is None else _positive_seconds(3 * stale))
        if down <= stale:
            raise ValueError('down_after_s must exceed stale_after_s')
        with self._lock:
            self._components.setdefault(name, {
                'stale': stale, 'down': down, 'last': None,
                'state': 'ok', 'detail': 'No heartbeat received',
                'observed': 'ok',
            })

    def _observe(self, name: str, entry: dict, now: float) -> dict:
        age = None if entry['last'] is None else max(0.0, now - entry['last'])
        freshness = 'down' if age is None or age >= entry['down'] else (
            'stale' if age >= entry['stale'] else 'ok')
        if freshness != entry['observed']:
            if freshness != 'ok':
                self._events.append({
                    'event': 'missed_beat', 'name': name, 'state': freshness,
                    'last_beat_age_s': age, 'observed_at_s': now,
                    'detail': 'No heartbeat received' if age is None else 'Heartbeat overdue',
                })
            entry['observed'] = freshness
        state = max((freshness, entry['state']), key=_SEVERITY.__getitem__)
        return {'last_beat_age_s': age, 'state': state, 'detail': entry['detail']}

    def heartbeat(self, name: str, detail: str = '', *, state: str = 'ok') -> None:
        """Record a beat; state may report a degraded component condition.

        A normal beat clears the previous condition and detail. Caller details
        must be public diagnostics, as they are returned verbatim by status().
        """
        if state not in _SEVERITY:
            raise ValueError('State must be ok, stale or down')
        if not isinstance(detail, str):
            raise TypeError('Detail must be a string')
        with self._lock:
            self.register(name)
            entry = self._components[name]
            now = self._clock()
            # A first beat is not a missed beat; late subsequent beats are.
            if entry['last'] is not None:
                self._observe(name, entry, now)
            entry.update(last=now, state=state, detail=detail, observed='ok')

    def heartbeat_gateway(self, snapshot: Mapping, name: str = 'gateway') -> None:
        """Record a freshly fetched LoginManager.status() snapshot as a beat."""
        condition = gateway_status(snapshot)
        self.heartbeat(name, **condition)

    def status(self) -> dict[str, dict]:
        """Return detached component snapshots, observing missed transitions."""
        with self._lock:
            now = self._clock()
            return {name: self._observe(name, entry, now)
                    for name, entry in self._components.items()}

    def events(self) -> list[dict]:
        """Copy the bounded missed-beat log, oldest first; does not poll."""
        with self._lock:
            return [dict(event) for event in self._events]


_default = HeartbeatMonitor()
register = _default.register
heartbeat = _default.heartbeat
heartbeat_gateway = _default.heartbeat_gateway
status = _default.status
events = _default.events
