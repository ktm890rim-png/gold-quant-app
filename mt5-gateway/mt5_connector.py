"""MT5 connector for gold-quant-app (package #19).

Connection layer between the app and a MetaTrader 5 terminal:

* guarded ``MetaTrader5`` import -- this module imports and works
  (in clean stub mode) on machines without the package, without a
  terminal, and without any broker account (e.g. Linux CI);
* ``initialize`` / login using credentials read from the environment
  ONLY -- no credentials are ever hardcoded, logged, or repr'd here;
* reconnect with exponential backoff;
* heartbeat / liveness checks against the terminal;
* ``get_account()``, ``get_positions()`` and
  ``get_bars(symbol, timeframe, count)`` returning plain dicts /
  lists / a pandas DataFrame with columns
  ``time, open, high, low, close, volume``.

Safety (see CODEX_TASK.md / shared contract):

* This module never places orders -- execution lives in
  ``order_executor.py`` (``GoldOrderExecutor``).
* It never imports or starts anything from ``~/workspace/mt5-trader``.
* Default behaviour is read / connect only. Live trading is gated in
  the executor by ``GOLDQUANT_LIVE=1`` plus the app master switch;
  connecting to a terminal here does not by itself enable live sends.

Environment variables (values never stored in code):

    GOLDQUANT_MT5_SERVER           broker server name
    GOLDQUANT_MT5_LOGIN            account login (integer)
    GOLDQUANT_MT5_PASSWORD         account password (secret)
    GOLDQUANT_MT5_TERMINAL_PATH    path to terminal64.exe (optional)
    GOLDQUANT_MT5_TIMEOUT_MS       connection timeout, ms (default 60000)
    GOLDQUANT_MT5_PORTABLE         1 = portable terminal mode

    Short aliases are also accepted as fallbacks:
    MT5_SERVER, MT5_LOGIN, MT5_PASSWORD, MT5_TERMINAL_PATH,
    MT5_PATH, MT5_TIMEOUT_MS.

The gateway folder name (``mt5-gateway``) contains a hyphen, so it is
not a package: load this file with ``importlib.util.spec_from_file_location``
in tests / gateway entrypoints, not with a package import.

Only pandas / numpy / stdlib are used.
"""

from __future__ import annotations

import logging
import math
import os
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Union

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Guarded imports: MetaTrader5 + pandas
# ---------------------------------------------------------------------------

try:  # Real terminal environments (normally Windows) have this package.
    import MetaTrader5 as _mt5_imported  # type: ignore
except Exception:  # ImportError on Linux / CI, or a broken install.
    _mt5_imported = None  # type: ignore

#: The module-level MetaTrader5 handle (None in stub mode).
mt5 = _mt5_imported

#: True when the MetaTrader5 package was importable at import time.
MT5_AVAILABLE: bool = _mt5_imported is not None

try:
    import pandas as pd
except Exception:  # pragma: no cover - pandas is a hard project dep
    pd = None  # type: ignore

# Bar columns required everywhere in the project (shared contract).
BAR_COLUMNS: List[str] = ["time", "open", "high", "low", "close", "volume"]


def _resolve_mt5(explicit: Any = None) -> Any:
    """Return the MetaTrader5 module to use, or None (stub mode).

    Resolution order: an explicitly injected module (tests pass a fake
    this way), a module already present in ``sys.modules`` (tests that
    inject ``sys.modules['MetaTrader5']`` before/after import), then the
    module imported at load time.
    """
    if explicit is not None:
        return explicit
    injected = sys.modules.get("MetaTrader5")
    if injected is not None:
        return injected
    return mt5


# ---------------------------------------------------------------------------
# Timeframes
# ---------------------------------------------------------------------------

# String name -> MetaTrader5 attribute name. The numeric fallbacks follow
# the documented MT5 timeframe enum values, used only when a fake / real
# module does not expose the constant.
_TIMEFRAME_ATTRS: Dict[str, str] = {
    "M1": "TIMEFRAME_M1",
    "M2": "TIMEFRAME_M2",
    "M3": "TIMEFRAME_M3",
    "M4": "TIMEFRAME_M4",
    "M5": "TIMEFRAME_M5",
    "M6": "TIMEFRAME_M6",
    "M10": "TIMEFRAME_M10",
    "M12": "TIMEFRAME_M12",
    "M15": "TIMEFRAME_M15",
    "M20": "TIMEFRAME_M20",
    "M30": "TIMEFRAME_M30",
    "H1": "TIMEFRAME_H1",
    "H2": "TIMEFRAME_H2",
    "H3": "TIMEFRAME_H3",
    "H4": "TIMEFRAME_H4",
    "H6": "TIMEFRAME_H6",
    "H8": "TIMEFRAME_H8",
    "H12": "TIMEFRAME_H12",
    "D1": "TIMEFRAME_D1",
    "W1": "TIMEFRAME_W1",
    "MN1": "TIMEFRAME_MN1",
}

_TIMEFRAME_FALLBACK: Dict[str, int] = {
    "M1": 1, "M2": 2, "M3": 3, "M4": 4, "M5": 5, "M6": 6, "M10": 10,
    "M12": 12, "M15": 15, "M20": 20, "M30": 30,
    "H1": 16385, "H2": 16386, "H3": 16387, "H4": 16388, "H6": 16390,
    "H8": 16392, "H12": 16396, "D1": 16408, "W1": 32769, "MN1": 49153,
}

#: Public name -> fallback enum value map (handy for tests / callers).
TIMEFRAME_MAP: Dict[str, int] = dict(_TIMEFRAME_FALLBACK)


def resolve_timeframe(timeframe: Union[str, int, Any], mt5_module: Any = None) -> Any:
    """Resolve ``timeframe`` to the value ``copy_rates_*`` expects.

    Accepts a name (``"M5"``, ``"H1"``, case-insensitive, optionally
    prefixed with ``TIMEFRAME_`` / ``PERIOD_``), an int (passed through),
    or a value that already is an MT5 timeframe constant.
    Raises ``ValueError`` for an unknown name.
    """
    if isinstance(timeframe, int):
        return timeframe
    if timeframe is None:
        timeframe = "M5"
    if not isinstance(timeframe, str):
        return timeframe  # already an MT5 enum-like value
    name = timeframe.strip().upper()
    for prefix in ("TIMEFRAME_", "PERIOD_"):
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    if name not in _TIMEFRAME_ATTRS:
        raise ValueError(f"unknown timeframe: {timeframe!r}")
    module = _resolve_mt5(mt5_module)
    if module is not None:
        value = getattr(module, _TIMEFRAME_ATTRS[name], None)
        if value is not None:
            return value
    return _TIMEFRAME_FALLBACK[name]


# ---------------------------------------------------------------------------
# Env helpers (stdlib only, values never logged)
# ---------------------------------------------------------------------------

def _env_str(*names: str, default: str = "") -> str:
    for name in names:
        value = os.environ.get(name)
        if value is not None and value.strip() != "":
            return value.strip()
    return default


def _env_int(*names: str, default: int = 0) -> int:
    for name in names:
        raw = os.environ.get(name)
        if raw is not None and raw.strip() != "":
            try:
                return int(raw.strip())
            except ValueError:
                continue
    return default


def _env_bool(*names: str, default: bool = False) -> bool:
    for name in names:
        raw = os.environ.get(name)
        if raw is not None and raw.strip() != "":
            return raw.strip().lower() in ("1", "true", "yes", "on")
    return default


# ---------------------------------------------------------------------------
# Conversion helpers
# ---------------------------------------------------------------------------

def _to_dict(obj: Any) -> Optional[Dict[str, Any]]:
    """Convert an MT5 namedtuple / object / dict to a plain dict."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return dict(obj)
    asdict = getattr(obj, "_asdict", None)
    if callable(asdict):
        try:
            return dict(asdict())
        except Exception:
            pass
    if hasattr(obj, "__dict__"):
        return {k: v for k, v in vars(obj).items() if not k.startswith("_")}
    # Last resort: copy public attributes.
    out: Dict[str, Any] = {}
    for name in dir(obj):
        if name.startswith("_"):
            continue
        try:
            value = getattr(obj, name)
        except Exception:
            continue
        if not callable(value):
            out[name] = value
    return out or None


def _empty_bars() -> Any:
    """Empty bars DataFrame with the contract columns (stub result)."""
    if pd is None:  # pragma: no cover
        raise RuntimeError("pandas is required for get_bars()")
    return pd.DataFrame(columns=BAR_COLUMNS)


def _rates_to_dataframe(rates: Any) -> Any:
    """Convert MT5 ``copy_rates_*`` output to the contract DataFrame.

    Handles numpy structured arrays (real MT5), lists of dicts, lists
    of tuples/lists, and objects with ``_asdict`` (fakes in tests).
    Column ``tick_volume`` / ``real_volume`` is normalised to
    ``volume`` and epoch-second ``time`` to pandas datetimes.
    """
    if pd is None:  # pragma: no cover
        raise RuntimeError("pandas is required for get_bars()")
    if rates is None or len(rates) == 0:
        return _empty_bars()
    try:
        df = pd.DataFrame(rates)
    except Exception:
        rows = [_to_dict(r) or {} for r in rates]
        df = pd.DataFrame(rows)
    if df.empty:
        return _empty_bars()

    # Normalise volume column.
    if "volume" not in df.columns:
        if "tick_volume" in df.columns:
            df = df.rename(columns={"tick_volume": "volume"})
        elif "real_volume" in df.columns:
            df = df.rename(columns={"real_volume": "volume"})
        else:
            df["volume"] = 0
    # Positional fallback when a fake returned bare tuples without names.
    if not set(BAR_COLUMNS).issubset(df.columns) and df.shape[1] >= 6:
        df.columns = BAR_COLUMNS + list(df.columns[6:])
    for col in BAR_COLUMNS:
        if col not in df.columns:
            df[col] = 0 if col != "time" else None
    df = df[BAR_COLUMNS].copy()

    # time: epoch seconds -> datetime; leave datetimes / strings alone.
    try:
        if pd.api.types.is_numeric_dtype(df["time"]):
            df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
    except Exception:
        pass
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df.reset_index(drop=True)


# ---------------------------------------------------------------------------
# Connector
# ---------------------------------------------------------------------------

class MT5Connector:
    """Stateful MT5 terminal connector with stub mode.

    Parameters mirror the env config; any argument left at its default
    is filled from the environment by :meth:`from_env` / on first
    :meth:`connect` when the explicit fields are empty.

    ``mt5_module`` is an injection point for tests (a fake MetaTrader5
    module); production code leaves it as ``None``.

    Implemented as a plain class (not a dataclass) so the module loads
    cleanly via ``importlib`` file loading from the hyphenated
    ``mt5-gateway`` folder, without needing sys.modules registration.
    """

    def __init__(
        self,
        symbol: str = "XAUUSD",
        server: str = "",
        login: int = 0,
        password: str = "",  # env only, never repr'd / logged
        terminal_path: str = "",
        timeout_ms: int = 60_000,
        portable: bool = False,
        reconnect_max_attempts: int = 3,
        reconnect_base_delay_s: float = 1.0,
        reconnect_max_delay_s: float = 30.0,
        heartbeat_interval_s: float = 30.0,
        mt5_module: Any = None,
        _sleep: Optional[Callable[[float], None]] = None,
        **_ignored: Any,
    ) -> None:
        # Tolerate alternative kwarg spellings from other packages.
        if _ignored:
            if "path" in _ignored and not terminal_path:
                terminal_path = _ignored["path"]
            if "timeout" in _ignored and _ignored["timeout"]:
                timeout_ms = int(_ignored["timeout"])
        self.symbol = symbol or "XAUUSD"
        self.server = server or ""
        try:
            self.login = int(login) if login else 0
        except (TypeError, ValueError):
            self.login = 0
        self.password = password or ""
        self.terminal_path = terminal_path or ""
        self.timeout_ms = int(timeout_ms) if timeout_ms else 60_000
        self.portable = bool(portable)
        self.reconnect_max_attempts = int(reconnect_max_attempts)
        self.reconnect_base_delay_s = float(reconnect_base_delay_s)
        self.reconnect_max_delay_s = float(reconnect_max_delay_s)
        self.heartbeat_interval_s = float(heartbeat_interval_s)
        self.mt5_module = mt5_module
        self._sleep = _sleep if _sleep is not None else time.sleep
        # Runtime state.
        self.connected: bool = False
        self.last_error: str = ""
        self.last_error_code: Any = None
        self.last_heartbeat_at: Optional[float] = None
        self.last_connect_at: Optional[float] = None
        self.connect_attempts: int = 0

    # -- construction ---------------------------------------------------

    def __repr__(self) -> str:  # never leak the password
        return (
            f"MT5Connector(symbol={self.symbol!r}, server={self.server!r}, "
            f"login={self.login!r}, password='***' if self.password else "
            f"'<unset>', terminal_path={self.terminal_path!r}, "
            f"connected={self.connected!r}, available={self.available!r})"
        )

    @classmethod
    def from_env(cls, symbol: str = "XAUUSD", **overrides: Any) -> "MT5Connector":
        """Build a connector from environment variables (+ overrides)."""
        kwargs: Dict[str, Any] = dict(
            symbol=_env_str("GOLDQUANT_SYMBOL", default=symbol) or symbol,
            server=_env_str("GOLDQUANT_MT5_SERVER", "MT5_SERVER"),
            login=_env_int("GOLDQUANT_MT5_LOGIN", "MT5_LOGIN", default=0),
            password=_env_str("GOLDQUANT_MT5_PASSWORD", "MT5_PASSWORD"),
            terminal_path=_env_str(
                "GOLDQUANT_MT5_TERMINAL_PATH", "MT5_TERMINAL_PATH", "MT5_PATH"),
            timeout_ms=_env_int(
                "GOLDQUANT_MT5_TIMEOUT_MS", "MT5_TIMEOUT_MS", default=60_000),
            portable=_env_bool("GOLDQUANT_MT5_PORTABLE", "MT5_PORTABLE"),
        )
        kwargs.update(overrides)
        return cls(**kwargs)

    def _fill_from_env(self) -> None:
        """Fill still-empty connection fields from the environment."""
        if not self.server:
            self.server = _env_str("GOLDQUANT_MT5_SERVER", "MT5_SERVER")
        if not self.login:
            self.login = _env_int("GOLDQUANT_MT5_LOGIN", "MT5_LOGIN", default=0)
        if not self.password:
            self.password = _env_str("GOLDQUANT_MT5_PASSWORD", "MT5_PASSWORD")
        if not self.terminal_path:
            self.terminal_path = _env_str(
                "GOLDQUANT_MT5_TERMINAL_PATH", "MT5_TERMINAL_PATH", "MT5_PATH")

    # -- availability / state --------------------------------------------

    @property
    def _mt5(self) -> Any:
        return _resolve_mt5(self.mt5_module)

    @property
    def available(self) -> bool:
        """True when a MetaTrader5 module is usable (real or injected)."""
        return self._mt5 is not None

    @property
    def is_stub(self) -> bool:
        """True in stub mode (no MetaTrader5 package / terminal)."""
        return not self.available

    @property
    def is_connected(self) -> bool:
        return bool(self.connected)

    @property
    def is_configured(self) -> bool:
        self._fill_from_env()
        return bool(self.server and self.login)

    def _record_error(self, context: str) -> str:
        module = self._mt5
        detail = ""
        if module is not None:
            last_error = getattr(module, "last_error", None)
            if callable(last_error):
                try:
                    err = last_error()
                except Exception:
                    err = None
                if err is not None:
                    self.last_error_code = err[0] if isinstance(
                        err, (tuple, list)) and err else None
                    detail = f": {err}"
                    if self.password:
                        detail = detail.replace(self.password, "***")
        self.last_error = f"{context}{detail}"
        logger.warning("MT5 connector: %s", self.last_error)
        return self.last_error

    def status(self) -> Dict[str, Any]:
        """JSON-friendly snapshot of connector state (no secrets)."""
        return {
            "available": self.available,
            "stub": self.is_stub,
            "connected": self.connected,
            "symbol": self.symbol,
            "server": self.server,
            "login": self.login,
            "terminal_path": self.terminal_path,
            "last_error": self.last_error,
            "last_heartbeat_at": self.last_heartbeat_at,
            "last_connect_at": self.last_connect_at,
            "connect_attempts": self.connect_attempts,
        }

    # -- connect / disconnect / reconnect ---------------------------------

    def connect(self) -> bool:
        """Initialize the terminal and log in (env credentials).

        Returns True on success. In stub mode, or when the terminal /
        login fails, returns False, records ``last_error`` and leaves
        the connector disconnected -- it never raises for a missing
        package or terminal.
        """
        module = self._mt5
        if module is None:
            self.connected = False
            self.last_error = (
                "MetaTrader5 package not available (stub mode); "
                "no terminal connection attempted")
            logger.info("MT5 connector in stub mode: %s", self.last_error)
            return False
        self._fill_from_env()
        self.connect_attempts += 1

        init_kwargs: Dict[str, Any] = {}
        if self.terminal_path:
            init_kwargs["path"] = self.terminal_path
        if self.login:
            init_kwargs["login"] = int(self.login)
        if self.password:
            init_kwargs["password"] = self.password
        if self.server:
            init_kwargs["server"] = self.server
        if self.timeout_ms:
            init_kwargs["timeout"] = int(self.timeout_ms)
        if self.portable:
            init_kwargs["portable"] = True

        try:
            initialize = getattr(module, "initialize", None)
            if not callable(initialize):
                self.connected = False
                self.last_error = "MetaTrader5 module has no initialize()"
                return False
            ok = initialize(**init_kwargs) if init_kwargs else initialize()
        except Exception:
            # Never retry initialization without the requested credentials or
            # expose an exception that might echo the password.
            self.connected = False
            self.last_error = "initialize() raised; connection refused"
            return False
        if not ok:
            self.connected = False
            self._record_error("initialize() failed")
            return False

        # Explicit login when initialize() did not already authenticate
        # (credentials were passed above) -- harmless when it did: MT5
        # returns True for an already-authorised account.
        if self.login and callable(getattr(module, "login", None)):
            try:
                logged_in = module.login(
                    int(self.login), password=self.password,
                    server=self.server)
            except Exception:
                logged_in = False
            if not logged_in:
                self.last_error = "login() failed; connection refused"
                self.connected = False
                shutdown = getattr(module, "shutdown", None)
                if callable(shutdown):
                    try:
                        shutdown()
                    except Exception:
                        pass
                return False

        # initialize() can reuse a terminal's previous account. Explicitly
        # requested credentials must resolve to that exact account/server.
        if self.login:
            try:
                account = _to_dict(module.account_info()) or {}
                matches = int(account.get("login", 0)) == self.login
                if self.server:
                    matches = matches and account.get("server") == self.server
            except Exception:
                matches = False
            if not matches:
                self.last_error = "authenticated account does not match requested account"
                self.connected = False
                shutdown = getattr(module, "shutdown", None)
                if callable(shutdown):
                    try:
                        shutdown()
                    except Exception:
                        pass
                return False

        self.connected = True
        self.last_error = ""
        self.last_connect_at = time.time()
        self.last_heartbeat_at = self.last_connect_at
        logger.info(
            "MT5 connected (server=%s, login=%s)", self.server, self.login)
        return True

    # Alias matching the MT5 API verb, used by some callers.
    def initialize(self) -> bool:
        return self.connect()

    def disconnect(self) -> None:
        """Shut the terminal session down (safe in stub mode)."""
        module = self._mt5
        if module is not None:
            shutdown = getattr(module, "shutdown", None)
            if callable(shutdown):
                try:
                    shutdown()
                except Exception as exc:  # pragma: no cover
                    logger.warning("MT5 shutdown() raised: %s", exc)
        self.connected = False

    # Alias matching the MT5 API verb.
    def shutdown(self) -> None:
        self.disconnect()

    def reconnect(self, max_attempts: Optional[int] = None,
                  base_delay_s: Optional[float] = None) -> bool:
        """Disconnect, then retry ``connect()`` with exponential backoff.

        Delay sequence: base, base*2, base*4, ... capped at
        ``reconnect_max_delay_s``. Returns True as soon as one attempt
        succeeds; in stub mode returns False without sleeping forever
        (attempts still run, they just fail fast).
        """
        attempts = int(max_attempts) if max_attempts is not None \
            else int(self.reconnect_max_attempts)
        base = float(base_delay_s) if base_delay_s is not None \
            else float(self.reconnect_base_delay_s)
        self.disconnect()
        if not self.available:
            return self.connect()  # no backoff waits for a missing package
        delay = base
        for attempt in range(1, max(1, attempts) + 1):
            if self.connect():
                return True
            if attempt < attempts:
                wait = min(delay, float(self.reconnect_max_delay_s))
                if wait > 0:
                    self._sleep(wait)
                delay *= 2
        return False

    def ensure_connected(self) -> bool:
        """Return True when connected, (re)connecting if needed."""
        if self.connected and self.heartbeat():
            return True
        return self.reconnect()

    # -- heartbeat ----------------------------------------------------------

    def heartbeat(self) -> bool:
        """Liveness check: terminal info / account info must respond.

        Updates ``last_heartbeat_at`` on success and flips
        ``connected`` to False when the terminal stops responding.
        Returns False (never raises) in stub mode.
        """
        module = self._mt5
        if module is None or not self.connected:
            return False
        alive = False
        terminal_info = getattr(module, "terminal_info", None)
        if callable(terminal_info):
            try:
                info = terminal_info()
            except Exception:
                info = None
            if info is not None:
                data = _to_dict(info) or {}
                # A terminal can report connected=False explicitly.
                alive = bool(data.get("connected", True))
        # A present terminal_info() is authoritative: cached account_info()
        # cannot override connected=False or a failed terminal heartbeat.
        if not callable(terminal_info):
            account_info = getattr(module, "account_info", None)
            if callable(account_info):
                try:
                    alive = account_info() is not None
                except Exception:
                    alive = False
        if alive:
            self.last_heartbeat_at = time.time()
        else:
            self.connected = False
            self._record_error("heartbeat failed")
        return alive

    # Alias.
    def is_alive(self) -> bool:
        return self.heartbeat()

    def heartbeat_due(self) -> bool:
        """True when the next heartbeat is due per the interval."""
        if self.last_heartbeat_at is None:
            return True
        return (time.time() - self.last_heartbeat_at) >= self.heartbeat_interval_s

    # -- account / positions -------------------------------------------------

    def get_account(self) -> Optional[Dict[str, Any]]:
        """Account snapshot as a plain dict, or None when unavailable.

        Normalised keys (originals preserved too): ``login``,
        ``balance``, ``equity``, ``margin``, ``free_margin`` (from
        ``margin_free``), ``currency``, ``server``, ``name``,
        ``leverage``, ``company``.
        """
        module = self._mt5
        if module is None or not self.connected:
            return None
        account_info = getattr(module, "account_info", None)
        if not callable(account_info):
            return None
        try:
            info = account_info()
        except Exception as exc:
            self.last_error = "account_info() raised"
            return None
        data = _to_dict(info)
        if data is None:
            return None
        out = dict(data)
        if "margin_free" in out and "free_margin" not in out:
            out["free_margin"] = out["margin_free"]
        if "free_margin" in out and "margin_free" not in out:
            out["margin_free"] = out["free_margin"]
        out.setdefault("stub", False)
        return out

    # Aliases used by other packages / API routes.
    def get_account_info(self) -> Optional[Dict[str, Any]]:
        return self.get_account()

    def fetch_account(self) -> Optional[Dict[str, Any]]:
        return self.get_account()

    def get_terminal_info(self) -> Optional[Dict[str, Any]]:
        module = self._mt5
        if module is None or not self.connected:
            return None
        fn = getattr(module, "terminal_info", None)
        if not callable(fn):
            return None
        try:
            return _to_dict(fn())
        except Exception:
            return None

    @staticmethod
    def _normalise_position(raw: Any) -> Optional[Dict[str, Any]]:
        data = _to_dict(raw)
        if data is None:
            return None
        out = dict(data)
        # MT5 field names -> project-wide names (originals preserved).
        if "volume" in out and "lot" not in out:
            out["lot"] = out["volume"]
        if "lot" in out and "volume" not in out:
            out["volume"] = out["lot"]
        if "price_open" in out and "entry_price" not in out:
            out["entry_price"] = out["price_open"]
        if "price_open" in out and "open_price" not in out:
            out["open_price"] = out["price_open"]
        if "sl" in out and "sl_price" not in out:
            out["sl_price"] = out["sl"]
        if "tp" in out and "tp_price" not in out:
            out["tp_price"] = out["tp"]
        # Direction: MT5 type 0 = buy, 1 = sell.
        if "action" not in out:
            ptype = out.get("type")
            if ptype in (0, "0"):
                out["action"] = "buy"
            elif ptype in (1, "1"):
                out["action"] = "sell"
        return out

    def get_positions(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        """Open positions as plain dicts ([] in stub / on failure).

        Each dict carries at least: ``ticket``, ``symbol``, ``magic``,
        ``type`` / ``action`` (``buy``/``sell``), ``lot`` / ``volume``,
        ``price_open`` / ``entry_price``, ``price_current``, ``sl`` /
        ``sl_price``, ``tp`` / ``tp_price``, ``profit``, ``swap``,
        ``comment``, ``time`` (whichever the terminal supplied).
        """
        module = self._mt5
        if module is None or not self.connected:
            return []
        positions_get = getattr(module, "positions_get", None)
        if not callable(positions_get):
            return []
        try:
            if symbol:
                raw_positions = positions_get(symbol=symbol)
            else:
                raw_positions = positions_get()
        except TypeError:
            try:
                raw_positions = positions_get(symbol) if symbol \
                    else positions_get()
            except Exception:
                return []
        except Exception as exc:
            self.last_error = f"positions_get() raised: {exc}"
            return []
        if not raw_positions:
            return []
        out: List[Dict[str, Any]] = []
        for raw in raw_positions:
            pos = self._normalise_position(raw)
            if pos is not None:
                if symbol is None or pos.get("symbol", symbol) == symbol:
                    out.append(pos)
        return out

    # Aliases.
    def fetch_positions(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        return self.get_positions(symbol)

    def get_open_positions(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        return self.get_positions(symbol)

    # -- market data ----------------------------------------------------------

    def get_tick(self, symbol: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Latest tick ``{bid, ask, last, time, spread, spread_points}``."""
        module = self._mt5
        sym = symbol or self.symbol
        if module is None or not self.connected:
            return None
        fn = getattr(module, "symbol_info_tick", None)
        if not callable(fn):
            return None
        # Make sure the symbol is visible in Market Watch when possible.
        select = getattr(module, "symbol_select", None)
        if callable(select):
            try:
                select(sym, True)
            except Exception:
                pass
        try:
            tick = fn(sym)
        except Exception as exc:
            self.last_error = f"symbol_info_tick() raised: {exc}"
            return None
        data = _to_dict(tick)
        if data is None:
            return None
        out = dict(data)
        out.setdefault("symbol", sym)
        bid, ask = out.get("bid"), out.get("ask")
        if bid is not None and ask is not None:
            try:
                out.setdefault("spread", float(ask) - float(bid))
                info = self.get_symbol_info(sym) or {}
                point = float(info.get("point", 0.01))
                if math.isfinite(point) and point > 0:
                    out["spread_points"] = (float(ask) - float(bid)) / point
            except (TypeError, ValueError):
                pass
        return out

    def get_symbol_info(self, symbol: Optional[str] = None) -> Optional[Dict[str, Any]]:
        module = self._mt5
        sym = symbol or self.symbol
        if module is None or not self.connected:
            return None
        fn = getattr(module, "symbol_info", None)
        if not callable(fn):
            return None
        try:
            return _to_dict(fn(sym))
        except Exception:
            return None

    def get_bars(self, symbol: Optional[str] = None,
                 timeframe: Union[str, int, Any] = "M5",
                 count: int = 500) -> Any:
        """Latest ``count`` bars as a DataFrame (contract columns).

        Columns: ``time, open, high, low, close, volume``. Returns an
        empty DataFrame with exactly those columns in stub mode, when
        disconnected, or when the terminal returns no rates -- callers
        (backtest, AutoTrader, streamer) can always rely on the shape.
        """
        module = self._mt5
        sym = symbol or self.symbol
        if module is None or not self.connected:
            return _empty_bars()
        copy_rates = getattr(module, "copy_rates_from_pos", None)
        if not callable(copy_rates):
            return _empty_bars()
        try:
            tf_value = resolve_timeframe(timeframe, module)
        except ValueError:
            raise
        select = getattr(module, "symbol_select", None)
        if callable(select):
            try:
                select(sym, True)
            except Exception:
                pass
        try:
            rates = copy_rates(sym, tf_value, 0, int(count))
        except TypeError:
            try:
                rates = copy_rates(sym, tf_value, 0, int(count))
            except Exception:
                return _empty_bars()
        except Exception as exc:
            self.last_error = f"copy_rates_from_pos() raised: {exc}"
            return _empty_bars()
        return _rates_to_dataframe(rates)

    # Alias matching the wording used elsewhere in the codebase.
    def fetch_bars(self, symbol: Optional[str] = None,
                   timeframe: Union[str, int, Any] = "M5",
                   count: int = 500) -> Any:
        return self.get_bars(symbol, timeframe, count)

    # -- context manager -------------------------------------------------------

    def __enter__(self) -> "MT5Connector":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.disconnect()


# Convenient aliases (other packages / tests may use either name).
GoldMT5Connector = MT5Connector
Connector = MT5Connector


def create_connector(symbol: str = "XAUUSD", **overrides: Any) -> MT5Connector:
    """Factory: build an :class:`MT5Connector` from the environment."""
    return MT5Connector.from_env(symbol=symbol, **overrides)


# Module-level convenience singleton (lazy: no connection is attempted
# at import time, so importing this module is always safe).
_default_connector: Optional[MT5Connector] = None


def get_connector() -> MT5Connector:
    global _default_connector
    if _default_connector is None:
        _default_connector = MT5Connector.from_env()
    return _default_connector


__all__ = [
    "BAR_COLUMNS",
    "MT5_AVAILABLE",
    "TIMEFRAME_MAP",
    "MT5Connector",
    "GoldMT5Connector",
    "Connector",
    "create_connector",
    "get_connector",
    "resolve_timeframe",
    "mt5",
]
