"""Broker authentication on the Windows VPS beside its MT5 terminal.

Only this gateway object retains the password, in process memory, for reconnect.
Nothing here writes credentials to disk or logs vendor messages. Python strings
cannot be securely zeroed; logout drops our references, even if shutdown fails.
The terminal's own credential storage policy must be configured on the VPS.
Authentication never enables live trading or bypasses the executor's risk gates.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Any, Callable, Dict, Optional

try:
    import MetaTrader5 as mt5  # type: ignore
except ImportError:
    mt5 = None
except Exception:
    # A broken Windows installation is unavailable, not a simulated terminal.
    mt5 = None

MT5_AVAILABLE = mt5 is not None
TERMINAL_UNAVAILABLE_REASON = (
    'MetaTrader5 terminal unavailable: run the gateway on the Windows VPS '
    '(网关必须运行在装有 MT5 终端的 Windows VPS 上)'
)
TRADE_MODE_NAMES = {0: 'demo', 1: 'contest', 2: 'real'}
READ_ONLY_EXPLANATION = (
    '账户没有交易权限，可能使用了投资者/观摩只读密码，也可能受到交易商限制；'
    '只能查看账户，不能开仓或平仓。请核对主密码及账户交易权限。'
)
TRADE_OK_EXPLANATION = (
    '账户交易权限与主密码登录一致，且算法交易权限已开启；'
    '权限标志无法直接证明密码种类，下单仍须通过实盘开关及风控。'
)
# The MT5 Python API owns a process-wide terminal connection.
_SESSION_LOCK = threading.RLock()


def _to_dict(value: Any) -> Optional[dict]:
    if isinstance(value, dict):
        return value.copy()
    if value is None:
        return None
    asdict = getattr(value, '_asdict', None)
    if callable(asdict):
        return dict(asdict())
    if hasattr(value, '__dict__'):
        return vars(value).copy()
    return None


def _account_number(value: Any) -> int:
    # int(True) and int(1.5) must never select a different broker account.
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError('invalid account number')
    if isinstance(value, str):
        value = value.strip()
        if not (0 < len(value) <= 20 and value.isascii() and value.isdigit()):
            raise ValueError('invalid account number')
    number = int(value)
    if not 0 < number < 2**64:
        raise ValueError('invalid account number')
    return number


class LoginManager:
    """One authenticated session; injectable MT5 module and backoff sleeper."""

    def __init__(self, terminal_path: str = '', timeout_ms: int = 60_000,
                 portable: bool = False, reconnect_max_attempts: int = 3,
                 reconnect_base_delay_s: float = 2.0,
                 reconnect_max_delay_s: float = 30.0, mt5_module: Any = None,
                 _sleep: Optional[Callable[[float], None]] = None) -> None:
        self.terminal_path = terminal_path
        self.timeout_ms = int(timeout_ms)
        self.portable = bool(portable)
        self.reconnect_max_attempts = int(reconnect_max_attempts)
        self.reconnect_base_delay_s = float(reconnect_base_delay_s)
        self.reconnect_max_delay_s = float(reconnect_max_delay_s)
        if self.timeout_ms <= 0 or self.reconnect_max_attempts <= 0:
            raise ValueError('timeout and reconnect attempts must be positive')
        for delay in (self.reconnect_base_delay_s, self.reconnect_max_delay_s):
            if not math.isfinite(delay) or delay < 0:
                raise ValueError('reconnect delays must be finite and nonnegative')
        self.mt5_module = mt5_module
        self._sleep = _sleep or time.sleep
        self._login = 0
        self._server = ''
        self._password = ''
        self.connected = False
        self.last_error = ''
        self.last_login_at: Optional[float] = None
        self.login_attempts = 0

    def __repr__(self) -> str:
        return f'LoginManager(connected={self.connected!r}, available={self.available!r})'

    @property
    def _mt5(self) -> Any:
        return self.mt5_module if self.mt5_module is not None else mt5

    @property
    def available(self) -> bool:
        return self._mt5 is not None

    @property
    def is_stub(self) -> bool:
        return not self.available

    def _public_value(self, value: Any) -> Any:
        """Only JSON scalars, with defense against a vendor echoing the password."""
        if isinstance(value, str):
            return value.replace(self._password, '[redacted]') if self._password else value
        if value is None or isinstance(value, (bool, int)):
            return value
        if isinstance(value, float) and math.isfinite(value):
            return value
        return None

    def _fail(self, reason: str, *, connected: Any = False) -> Dict[str, Any]:
        self.connected = False
        self.last_error = reason
        return dict(ok=False, reason=reason, last_error=reason,
                    connected=connected, account=None, read_only=True,
                    explanation='尚未验证交易权限，请勿下单。')

    def _vendor_failure(self, operation: str) -> str:
        # Never stringify last_error() or exceptions: either may contain secrets.
        code = None
        try:
            error = self._mt5.last_error()
            if isinstance(error, (tuple, list)) and error and type(error[0]) is int:
                code = error[0]
        except Exception:
            pass
        suffix = f' (MT5 error {code})' if code is not None else ''
        return f'{operation} failed (MT5 操作失败){suffix}'

    def _shutdown(self) -> bool:
        try:
            # Real MT5 shutdown returns None; an explicit False is a failure.
            return self._mt5.shutdown() is not False
        except Exception:
            return False

    @staticmethod
    def _assess_trade_rights(account: dict, terminal: Optional[dict] = None) -> dict:
        terminal = terminal or {}
        allowed = account.get('trade_allowed')
        expert = account.get('trade_expert')
        if allowed is False or allowed == 0:
            return dict(read_only=True, can_trade=False,
                        password_type='investor_or_restricted', explanation=READ_ONLY_EXPLANATION)
        if allowed is not True and allowed != 1:
            return dict(read_only=True, can_trade=False, password_type='unknown',
                        explanation='账户未返回明确的交易权限，无法识别主密码或投资者只读密码；为安全起见禁止交易。')
        can_trade = (expert is True or expert == 1) and (
            terminal.get('trade_allowed') is True or terminal.get('trade_allowed') == 1
        ) and terminal.get('tradeapi_disabled') is False
        return dict(read_only=not can_trade, can_trade=can_trade,
                    password_type='master_compatible',
                    explanation=TRADE_OK_EXPLANATION if can_trade else (
                        '账户允许交易，与主密码权限一致；但算法交易权限关闭或未确认。'
                        '这不能据此判定为投资者密码；请检查账户 EA 权限及终端算法交易开关。'))

    def _snapshot(self) -> tuple:
        account = _to_dict(self._mt5.account_info())
        terminal = _to_dict(self._mt5.terminal_info())
        if not account or not terminal or terminal.get('connected') is not True:
            raise ValueError('no live session')
        if _account_number(account.get('login')) != self._login or account.get('server') != self._server:
            raise ValueError('account identity changed')
        public = {key: self._public_value(account.get(key)) for key in (
            'login', 'server', 'balance', 'equity', 'currency', 'leverage',
            'trade_mode', 'margin', 'margin_free', 'credit', 'trade_allowed', 'trade_expert')}
        public['trade_mode_name'] = TRADE_MODE_NAMES.get(public['trade_mode'])
        public.update(self._assess_trade_rights(account, terminal))
        term = {key: self._public_value(terminal.get(key)) for key in (
            'connected', 'trade_allowed', 'tradeapi_disabled', 'build')}
        term.update(available=True, stub=False)
        return public, term

    def login(self, login: int, password: str, server: str) -> Dict[str, Any]:
        with _SESSION_LOCK:
            try:
                number = _account_number(login)
            except (ValueError, TypeError):
                return self._fail('login must be a positive integer (账号必须为正整数)')
            if not isinstance(server, str) or not server.strip():
                return self._fail('server is required (必须填写交易商服务器)')
            if not isinstance(password, str) or not password:
                return self._fail('password is required (必须填写密码)')
            self.connected = False
            self.last_login_at = None
            self._login, self._server, self._password = number, server.strip(), password
            if not self.available:
                return self._fail(TERMINAL_UNAVAILABLE_REASON)
            self.login_attempts += 1
            kwargs = dict(timeout=self.timeout_ms, portable=self.portable)
            if self.terminal_path:
                kwargs['path'] = self.terminal_path
            try:
                if self._mt5.initialize(**kwargs) is not True:
                    reason = self._vendor_failure('initialize()')
                    self._shutdown()
                    return self._fail(reason)
                # No credential-free fallback, and no retry after TypeError.
                if self._mt5.login(number, password=password, server=self._server,
                                   timeout=self.timeout_ms) is not True:
                    reason = self._vendor_failure('login()')
                    self._shutdown()
                    return self._fail(reason)
                account, terminal = self._snapshot()
            except Exception:
                self._shutdown()
                return self._fail('MT5 authentication or live account verification failed (登录或实时账户核验失败)')
            self.connected = True
            self.last_error = ''
            self.last_login_at = time.time()
            return dict(ok=True, connected=True, account=account, terminal=terminal,
                        read_only=account['read_only'], can_trade=account['can_trade'],
                        password_type=account['password_type'], explanation=account['explanation'],
                        reason='', last_error='')

    def logout(self) -> Dict[str, Any]:
        with _SESSION_LOCK:
            try:
                if not self.available:
                    return self._fail(TERMINAL_UNAVAILABLE_REASON)
                if not self._shutdown():
                    return self._fail('MT5 shutdown failed; disconnection unconfirmed (未能确认终端已断开)', connected=None)
                self.connected = False
                self.last_error = ''
                return dict(ok=True, connected=False, account=None, read_only=True,
                            reason='', last_error='')
            finally:
                self._login, self._server, self._password = 0, '', ''
                self.last_login_at = None
                self.connected = False

    def disconnect(self) -> Dict[str, Any]:
        return self.logout()

    def status(self) -> Dict[str, Any]:
        with _SESSION_LOCK:
            if not self.available:
                return self._fail(TERMINAL_UNAVAILABLE_REASON)
            if not self.connected:
                return dict(ok=True, connected=False, account=None, terminal=None,
                            last_error=self.last_error, read_only=True,
                            login_attempts=self.login_attempts, last_login_at=self.last_login_at)
            try:
                account, terminal = self._snapshot()
            except Exception:
                return self._fail('Live MT5 connection or account identity could not be verified (实时连接或账号核验失败)')
            return dict(ok=True, connected=True, account=account, terminal=terminal,
                        read_only=account['read_only'], can_trade=account['can_trade'],
                        password_type=account['password_type'], explanation=account['explanation'],
                        last_error='', login_attempts=self.login_attempts,
                        last_login_at=self.last_login_at)

    def get_tick(self, symbol: str = 'XAUUSD') -> Optional[Dict[str, Any]]:
        """Return a current bid/ask only from the verified logged-in terminal."""
        with _SESSION_LOCK:
            if not self.available or not self.connected or not isinstance(symbol, str) or not symbol:
                return None
            try:
                self._snapshot()
                select = getattr(self._mt5, 'symbol_select', None)
                if callable(select):
                    select(symbol, True)
                raw_tick = self._mt5.symbol_info_tick(symbol)
                tick = _to_dict(raw_tick)
                if not tick:
                    return None
                bid, ask = float(tick.get('bid')), float(tick.get('ask'))
                if not math.isfinite(bid) or not math.isfinite(ask) or bid <= 0 or ask < bid:
                    return None
                result = {'bid': bid, 'ask': ask, 'broker_label': self._server}
                for key in ('time_msc', 'time'):
                    value = tick.get(key)
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        result[key] = value
                return result
            except Exception:
                return None

    def reconnect(self, max_attempts: Optional[int] = None,
                  base_delay_s: Optional[float] = None) -> Dict[str, Any]:
        with _SESSION_LOCK:
            if not self._login or not self._server or not self._password:
                return dict(self._fail('No in-memory credentials; login first (没有内存登录凭据，请先登录)'), attempts=0)
            attempts = self.reconnect_max_attempts if max_attempts is None else max_attempts
            delay = self.reconnect_base_delay_s if base_delay_s is None else base_delay_s
            if type(attempts) is not int or attempts <= 0 or isinstance(delay, bool) or not isinstance(delay, (int, float)) or not math.isfinite(delay) or delay < 0:
                return dict(self._fail('Invalid reconnect policy (重连参数无效)'), attempts=0)
            if not self.available:
                return dict(self._fail(TERMINAL_UNAVAILABLE_REASON), attempts=0)
            if not self._shutdown():
                return dict(self._fail('MT5 shutdown before reconnect failed (重连前未能断开终端)'), attempts=0)
            delay = min(delay, self.reconnect_max_delay_s)
            for attempt in range(1, attempts + 1):
                result = self.login(self._login, self._password, self._server)
                if result['ok']:
                    return dict(result, attempts=attempt)
                if attempt < attempts:
                    self._sleep(delay)
                    delay = min(delay * 2, self.reconnect_max_delay_s)
            return dict(result, attempts=attempts)


MT5LoginManager = LoginManager
BrokerLoginManager = LoginManager


def create_login_manager(**overrides: Any) -> LoginManager:
    return LoginManager(**overrides)


__all__ = ['MT5_AVAILABLE', 'TERMINAL_UNAVAILABLE_REASON', 'TRADE_MODE_NAMES',
           'READ_ONLY_EXPLANATION', 'LoginManager', 'MT5LoginManager',
           'BrokerLoginManager', 'create_login_manager', 'mt5']
