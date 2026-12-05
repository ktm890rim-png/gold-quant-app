"""Backend MT5 account registry and synchronous gateway session manager.

Configs live in memory and contain only a password environment-variable NAME.
The value is resolved for each login and never cached, logged or exported here.
Use an authenticated TLS gateway transport that does not log request bodies.
The gateway may retain credentials in its own memory for terminal reconnects.

By default the client is discovered from ``gateway_routes.get_gateway_client``;
pass ``gateway_client=client`` to inject one, or ``None`` to stay unwired.
Clients follow gateway_routes' login/logout/status dictionary protocol. No MT5
terminal is imported, no connection happens at import time, and authentication
never enables orders or changes paper/live gates. One manager owns one session;
callers must share it rather than manage the same gateway independently.
"""
from __future__ import annotations

import inspect
import math
import os
import re
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Optional

try:
    from .gateway_routes import get_gateway_client as _get_gateway_client
except Exception:
    # Optional HTTP dependencies or package context may be absent in tools/CI.
    _get_gateway_client = None

_DISCOVER = object()
NOT_WIRED_REASON = 'Gateway not connected to this backend yet (网关尚未接入后端)'


@dataclass(frozen=True)
class AccountConfig:
    """Non-secret, immutable account metadata; never accepts a password value."""

    id: str
    login: int
    server: str
    broker_label: str = ''
    password_env: str = 'GOLDQUANT_MT5_PASSWORD'

    def __post_init__(self) -> None:
        for value in (self.id, self.server):
            if not isinstance(value, str) or not value.strip():
                raise ValueError('Account id and server must be nonempty strings')
        number = self.login
        if isinstance(number, str):
            text = number.strip()
            if not (0 < len(text) <= 20 and text.isascii() and text.isdigit()):
                raise ValueError('Account login must be a positive integer')
            number = int(text)
        if type(number) is not int or not 0 < number < 2**64:
            raise ValueError('Account login must be a positive integer')
        if not isinstance(self.broker_label, str):
            raise ValueError('Broker label must be a string')
        if (not isinstance(self.password_env, str)
                or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', self.password_env)):
            raise ValueError('password_env must be an environment-variable name')
        object.__setattr__(self, 'id', self.id.strip())
        object.__setattr__(self, 'login', number)
        object.__setattr__(self, 'server', self.server.strip())

    def to_dict(self) -> dict:
        return asdict(self)


def _call(client: Any, verbs: tuple, **kwargs: Any) -> Any:
    """Bind once before invoking; never retry a failed side effect."""
    for attr in ('login_manager', 'login_mgr', 'manager'):
        inner = getattr(client, attr, None)
        if inner is not None and callable(getattr(inner, 'login', None)):
            client = inner
            break
    for verb in verbs:
        fn = getattr(client, verb, None)
        if not callable(fn):
            continue
        if inspect.iscoroutinefunction(fn):
            raise TypeError('Synchronous gateway client required')
        args = ()
        if kwargs:
            try:
                signature = inspect.signature(fn)
            except (TypeError, ValueError):
                pass
            else:
                try:
                    signature.bind(**kwargs)
                except TypeError:
                    args = tuple(kwargs.values())
                    signature.bind(*args)
                    kwargs = {}
        result = fn(*args, **kwargs)
        if inspect.isawaitable(result):
            if inspect.iscoroutine(result):
                result.close()
            raise TypeError('Synchronous gateway client required')
        return result
    raise TypeError('Gateway operation unavailable')


class LoginManager:
    """Multiple configs, one active account, fresh health observations.

    ``active_account_id`` is selected only after a confirmed login. It remains
    selected after disconnect so ``connect()`` can reconnect, but is never proof
    of connectivity. Failed switches do not select the requested account; check
    status because the gateway may have changed sessions before reporting failure.
    No background reconnects, persistence, router registration or live sends.
    """

    def __init__(self, gateway_client: Any = _DISCOVER) -> None:
        self._client = gateway_client
        self._accounts: dict[str, AccountConfig] = {}
        self._active_account_id: Optional[str] = None
        self._lock = threading.RLock()

    @property
    def active_account_id(self) -> Optional[str]:
        with self._lock:
            return self._active_account_id

    def add_account(self, account_id: str, login: int, server: str,
                    broker_label: str = '',
                    password_env: str = 'GOLDQUANT_MT5_PASSWORD') -> dict:
        config = AccountConfig(account_id, login, server, broker_label, password_env)
        with self._lock:
            if config.id in self._accounts:
                raise ValueError('Duplicate account id')
            self._accounts[config.id] = config
            return config.to_dict()

    def list_accounts(self) -> list[dict]:
        with self._lock:
            return [dict(config.to_dict(), active=key == self._active_account_id)
                    for key, config in self._accounts.items()]

    def _gateway(self) -> Any:
        if self._client is not _DISCOVER:
            return self._client
        return _get_gateway_client() if _get_gateway_client is not None else None

    def _result(self, *, ok: bool = False, connected: Optional[bool] = None,
                wired: bool = True, reason: str = '', account: Any = None,
                read_only: bool = True, can_trade: bool = False) -> dict:
        return dict(ok=ok, wired=wired, connected=connected, account=account,
                    active_account_id=self._active_account_id,
                    read_only=read_only, can_trade=can_trade,
                    healthy=bool(ok and connected and account is not None),
                    reason=reason, error=reason, last_error=reason)

    def _project(self, raw: Any, operation: str,
                 config: Optional[AccountConfig]) -> dict:
        # Vendor strings, arbitrary response keys and exception text may contain
        # credentials. Export only verified config identity and numeric metrics.
        if not isinstance(raw, dict) or type(raw.get('connected')) is not bool:
            return self._result(reason='Invalid or unconfirmed gateway response')
        connected = raw['connected']
        if raw.get('ok', operation == 'status') is not True:
            return self._result(connected=connected, reason='Gateway operation failed')
        if operation == 'logout':
            if connected or raw.get('account') is not None:
                return self._result(connected=connected, reason='Disconnect not confirmed')
            return self._result(ok=True, connected=False)
        if not connected:
            return self._result(ok=operation == 'status', connected=False,
                                reason='Gateway disconnected')
        account = raw.get('account')
        if (config is None or not isinstance(account, dict)
                or type(account.get('login')) is not int
                or account['login'] != config.login
                or account.get('server') != config.server):
            return self._result(connected=True, reason='Gateway account identity not confirmed')
        public = dict(login=config.login, server=config.server)
        for key in ('balance', 'equity', 'leverage', 'trade_mode', 'margin',
                    'margin_free', 'credit'):
            value = account.get(key)
            if type(value) is int or (type(value) is float and math.isfinite(value)):
                public[key] = value
        read_only = raw.get('read_only', account.get('read_only')) is not False
        can_trade = not read_only and raw.get('can_trade', account.get('can_trade')) is True
        public.update(read_only=read_only, can_trade=can_trade)
        return self._result(ok=True, connected=True, account=public,
                            read_only=read_only, can_trade=can_trade)

    def connect(self, account_id: Optional[str] = None) -> dict:
        """Authenticate with a transient env lookup; never cache the password."""
        with self._lock:
            client = self._gateway()
            if client is None:
                return self._result(wired=False, connected=False, reason=NOT_WIRED_REASON)
            selected = account_id if account_id is not None else self._active_account_id
            if selected is None and len(self._accounts) == 1:
                selected = next(iter(self._accounts))
            config = self._accounts.get(selected) if isinstance(selected, str) else None
            if config is None:
                return self._result(reason='Unknown account or no account selected')
            password = os.environ.get(config.password_env)
            if not password:
                return self._result(reason='Password environment variable is unset or empty')
            try:
                raw = _call(client, ('login', 'mt5_login', 'broker_login', 'login_account'),
                            login=config.login, password=password, server=config.server)
                result = self._project(raw, 'login', config)
                if result['ok']:
                    self._active_account_id = config.id
                    result['active_account_id'] = config.id
                return result
            except Exception:
                # Never propagate exception/vendor diagnostics or retain tracebacks.
                return self._result(reason='Gateway login failed; state unconfirmed')
            finally:
                password = None

    def switch_account(self, account_id: str) -> dict:
        """Switch by authenticating; changing a UI selection alone is insufficient."""
        return self.connect(account_id)

    def reconnect(self) -> dict:
        """Re-read the selected config's env variable, including rotated secrets."""
        return self.connect()

    def _operation(self, operation: str, verbs: tuple) -> dict:
        with self._lock:
            started = time.monotonic()
            client = self._gateway()
            if client is None:
                result = self._result(wired=False, connected=False, reason=NOT_WIRED_REASON)
            else:
                try:
                    raw = _call(client, verbs)
                    result = self._project(raw, operation,
                                           self._accounts.get(self._active_account_id))
                except Exception:
                    result = self._result(reason='Gateway operation failed; state unconfirmed')
            result['checked_at'] = time.time()
            result['latency_ms'] = round((time.monotonic() - started) * 1000, 3)
            return result

    def disconnect(self) -> dict:
        return self._operation('logout', ('logout', 'disconnect', 'mt5_logout'))

    def status(self) -> dict:
        return self._operation('status', ('status', 'gateway_status', 'get_status'))

    def health(self) -> dict:
        """Probe now: healthy means connected to the verified selected account.

        Read-only sessions can be healthy; health never authorizes live trading.
        ``connected=None`` means the gateway's state could not be confirmed.
        """
        return self.status()


MT5LoginManager = LoginManager

__all__ = ['AccountConfig', 'LoginManager', 'MT5LoginManager', 'NOT_WIRED_REASON']
