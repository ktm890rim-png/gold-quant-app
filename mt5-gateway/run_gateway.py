"""run_gateway.py — fully automatic MT5 gateway main loop (package #22).

This is the entry point that turns gold-quant-app into a hands-free
trading system on a Windows VPS next to a MetaTrader 5 terminal:

    connect -> stream bars -> on each CLOSED bar call
    AutoTrader.on_closed_bar -> per-tick AutoTrader.manage_positions
    -> heartbeat / reconnect -> graceful stop

Pipeline per closed bar (no manual step inside the loop):

    bars DataFrame (time, open, high, low, close, volume)
      -> AutoTrader: each enabled strategy.generate_signals(df)
      -> act ONLY on the last bar's signal
      -> skip when that strategy (magic) already holds a position
      -> RiskManager.check_order (hard SL mandatory, lot cap 0.03,
         daily-loss halt, position / total-lot limits, spread policy)
      -> GoldOrderExecutor.send_market_order(action, lot, sl, tp, magic)

Per tick, AutoTrader.manage_positions forwards each strategy's
on_tick trailing / break-even stop-modify actions to the executor.

SAFETY (non-negotiable, enforced here and in the layers below):
* Default mode is DRY_RUN / paper. Nothing is sent to a real account
  unless ALL of these hold at the same time:
      GOLDQUANT_LIVE=1                      (environment)
      GOLDQUANT_MASTER_LIVE_ENABLED=1       (app master switch, env)
      GOLDQUANT_DRY_RUN=0                   (dry-run explicitly off)
  The executor performs its own GOLDQUANT_LIVE check on top of this.
* Every order MUST carry a hard stop-loss (RiskManager + executor
  both reject SL-less orders). Lot is capped at 0.03 hard max.
* Credentials are read from environment variables ONLY
  (GOLDQUANT_MT5_SERVER / _LOGIN / _PASSWORD / _TERMINAL_PATH).
  No credential value ever appears in this file or in the logs.
* This module NEVER imports or starts anything from
  ~/workspace/mt5-trader — that project is a read-only data
  reference only.
* Master switch off, panic, daily-loss halt, SIGINT / SIGTERM and
  Ctrl+C all stop the loop gracefully (disconnect + summary log).

Stub safety: the MetaTrader5 package, the MT5 terminal and even the
sibling gateway modules are all optional at import time. Without
them the runner still starts, logs exactly what is missing, keeps
heartbeating in DRY_RUN idle mode and exits cleanly — it never
crashes with an ImportError and never pretends to be live.

Usage (on the Windows VPS, from the mt5-gateway folder):

    python run_gateway.py                  # DRY_RUN loop (default)
    python run_gateway.py --once           # one poll iteration, then exit
    python run_gateway.py --bars 500 --poll-seconds 1.0

Environment (see README.md in this folder for the full table):
    GOLDQUANT_LIVE, GOLDQUANT_MASTER_LIVE_ENABLED, GOLDQUANT_DRY_RUN
    GOLDQUANT_SYMBOL (XAUUSD), GOLDQUANT_TIMEFRAME (M5)
    GOLDQUANT_MT5_SERVER / _LOGIN / _PASSWORD / _TERMINAL_PATH
    GOLDQUANT_DEFAULT_LOT, GOLDQUANT_MAX_SPREAD_POINTS, risk limits
    GOLDQUANT_STOP_FILE   — create this file to stop the loop cleanly
    GOLDQUANT_PANIC_FILE  — create this file to panic-close + stop

Only pandas / numpy / stdlib are used (pandas only for the bars
DataFrame the strategies consume).
"""

from __future__ import annotations

import argparse
import importlib.util
import logging
import math
import os
import signal
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

# ---------------------------------------------------------------------------
# Paths — this file lives in <project>/mt5-gateway/ (note the hyphen:
# the folder is NOT a Python package, so siblings load by file path).
# ---------------------------------------------------------------------------

GATEWAY_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = GATEWAY_DIR.parent
BACKEND_DIR = PROJECT_ROOT / "backend"

for _p in (str(BACKEND_DIR), str(PROJECT_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

log = logging.getLogger("goldquant.gateway")


# ---------------------------------------------------------------------------
# Small env helpers (stdlib only; real env vars always win)
# ---------------------------------------------------------------------------

def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_str(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return default if value is None or value == "" else value.strip()


def live_requested() -> bool:
    """True only when live trading is fully and explicitly enabled.

    Mirrors backend/app/core/config.py ``Settings.is_live``: the env
    flag AND the app master switch AND dry-run explicitly off. Any
    single missing piece means DRY_RUN.
    """
    dry_raw = os.environ.get("GOLDQUANT_DRY_RUN")
    dry_run = True if dry_raw is None else _env_bool("GOLDQUANT_DRY_RUN", True)
    return bool(
        os.environ.get("GOLDQUANT_LIVE", "") == "1"
        and _env_bool("GOLDQUANT_MASTER_LIVE_ENABLED", False)
        and not dry_run
    )


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

class GatewayConfig:
    """Runtime configuration for the gateway loop (env-driven).

    Plain class (not a dataclass) so this module loads cleanly via
    importlib file loading from the hyphenated mt5-gateway folder,
    without needing sys.modules registration first.
    """

    def __init__(
        self,
        symbol: str = "XAUUSD",
        timeframe: str = "M5",
        bars: int = 300,                    # bars in the working DataFrame
        lot: float = 0.01,                  # default lot (capped below)
        max_spread_points: int = 350,
        poll_seconds: float = 1.0,          # tick / bar poll interval
        heartbeat_seconds: float = 30.0,    # connector heartbeat interval
        sync_seconds: float = 5.0,          # account / positions sync
        reconnect_max_seconds: float = 60.0,  # reconnect backoff cap
        stop_file: str = "",                # create file -> graceful stop
        panic_file: str = "",               # create file -> panic + stop
        enabled_strategies: Optional[List[str]] = None,  # None/[] = all
    ) -> None:
        self.symbol = symbol
        self.timeframe = timeframe
        self.bars = bars
        self.lot = lot
        self.max_spread_points = max_spread_points
        self.poll_seconds = poll_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.sync_seconds = sync_seconds
        self.reconnect_max_seconds = reconnect_max_seconds
        self.stop_file = stop_file
        self.panic_file = panic_file
        self.enabled_strategies = list(enabled_strategies or [])

    def __repr__(self) -> str:
        return (
            f"GatewayConfig(symbol={self.symbol!r}, "
            f"timeframe={self.timeframe!r}, bars={self.bars!r}, "
            f"lot={self.lot!r}, max_spread_points={self.max_spread_points!r}, "
            f"poll_seconds={self.poll_seconds!r})"
        )

    @classmethod
    def from_env(cls) -> "GatewayConfig":
        keys = _env_str("GOLDQUANT_STRATEGIES", "")
        return cls(
            symbol=_env_str("GOLDQUANT_SYMBOL", "XAUUSD") or "XAUUSD",
            timeframe=_env_str("GOLDQUANT_TIMEFRAME", "M5") or "M5",
            bars=max(50, _env_int("GOLDQUANT_BARS", 300)),
            lot=_env_float("GOLDQUANT_DEFAULT_LOT", 0.01),
            max_spread_points=_env_int("GOLDQUANT_MAX_SPREAD_POINTS", 350),
            poll_seconds=max(0.1, _env_float("GOLDQUANT_POLL_SECONDS", 1.0)),
            heartbeat_seconds=max(
                5.0, _env_float("GOLDQUANT_HEARTBEAT_SECONDS", 30.0)),
            sync_seconds=max(
                1.0, _env_float("GOLDQUANT_SYNC_SECONDS", 5.0)),
            reconnect_max_seconds=max(
                5.0, _env_float("GOLDQUANT_RECONNECT_MAX_SECONDS", 60.0)),
            stop_file=_env_str("GOLDQUANT_STOP_FILE", ""),
            panic_file=_env_str("GOLDQUANT_PANIC_FILE", ""),
            enabled_strategies=[k.strip() for k in keys.split(",")
                                if k.strip()],
        )


# ---------------------------------------------------------------------------
# Sibling-module loading (mt5-gateway has a hyphen -> load by file path)
# ---------------------------------------------------------------------------

def _load_gateway_module(name: str):
    """Load a sibling module (mt5_connector / order_executor /
    tick_streamer) by file path. Returns the module or None."""
    path = GATEWAY_DIR / f"{name}.py"
    if not path.is_file():
        log.warning("gateway module %s not found at %s — stub mode",
                    name, path)
        return None
    try:
        spec = importlib.util.spec_from_file_location(
            f"goldquant_gateway_{name}", str(path))
        if spec is None or spec.loader is None:
            log.warning("cannot build import spec for %s", path)
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    except Exception:
        log.warning("failed to load gateway module %s:\n%s",
                    name, traceback.format_exc())
        return None


def _first_attr(obj: Any, names: List[str]) -> Optional[Callable]:
    for name in names:
        fn = getattr(obj, name, None)
        if callable(fn):
            return fn
    return None


def _find_class(module: Any, names: List[str]) -> Optional[type]:
    if module is None:
        return None
    for name in names:
        cls = getattr(module, name, None)
        if isinstance(cls, type):
            return cls
    return None


# ---------------------------------------------------------------------------
# Fallback stubs — used ONLY when a sibling module / MT5 is unavailable.
# They never send anything anywhere; they exist so the loop can run,
# heartbeat and shut down cleanly on a machine without a terminal.
# ---------------------------------------------------------------------------

class StubConnector:
    """No-terminal connector: reports disconnected, syncs empty state."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.connected = False

    def connect(self) -> bool:
        return False

    def disconnect(self) -> None:
        self.connected = False

    def heartbeat(self) -> bool:
        return False

    def is_connected(self) -> bool:
        return False

    def get_account(self) -> Optional[dict]:
        return None

    def get_positions(self, symbol: Optional[str] = None) -> List[dict]:
        return []


class DryRunExecutor:
    """Paper executor used when order_executor.py is unavailable.

    Records every would-be order in memory and returns a clearly
    labelled DRY_RUN result. It is also the shape AutoTrader expects:
    send_market_order(action, lot, sl, tp, magic).
    """

    def __init__(self, symbol: str = "XAUUSD",
                 max_spread_points: int = 350, dry_run: bool = True) -> None:
        self.symbol = symbol
        self.max_spread_points = int(max_spread_points)
        self.dry_run = True  # this stub is paper-only, by construction
        self.sent: List[dict] = []
        self.open_positions: List[dict] = []

    def check_spread_safe(self) -> bool:
        return True

    def send_market_order(self, action: Any, lot: float, sl: Any,
                          tp: Any, magic: int) -> dict:
        # Same hard rules as the real executor: no SL / lot cap.
        try:
            sl, lot = float(sl), float(lot)
        except (TypeError, ValueError, OverflowError):
            return {"ok": False, "dry_run": True, "reason": "invalid SL or lot"}
        if not math.isfinite(sl) or sl <= 0:
            return {"ok": False, "dry_run": True,
                    "reason": "rejected: missing hard stop-loss"}
        if not math.isfinite(lot) or not 0 < lot <= 0.03:
            return {"ok": False, "dry_run": True,
                    "reason": "rejected: lot exceeds hard max 0.03"}
        record = {"action": action, "lot": float(lot), "sl": sl,
                  "tp": tp, "magic": int(magic), "dry_run": True}
        self.sent.append(record)
        log.info("[DRY_RUN stub executor] would send %s", record)
        return {"ok": True, "dry_run": True, "stub": True, **record}

    def get_open_positions(self) -> List[dict]:
        return list(self.open_positions)


class StubStreamer:
    """No-terminal streamer: yields no tick and no bars."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def get_tick(self, symbol: Optional[str] = None) -> Optional[dict]:
        return None

    def get_bars(self, *args: Any, **kwargs: Any) -> Any:
        return None


# ---------------------------------------------------------------------------
# Executor adapter — gives AutoTrader one stable interface regardless of
# which executor implementation is underneath.
# ---------------------------------------------------------------------------

class ExecutorAdapter:
    """Wraps GoldOrderExecutor (or the dry-run stub) for AutoTrader.

    AutoTrader calls send_market_order(action, lot, sl_price, tp_price,
    magic), queries get_open_positions() when available and forwards
    stop-modify actions via modify_position(action_dict) when present.
    """

    def __init__(self, executor: Any, connector: Any = None) -> None:
        self._executor = executor
        self._connector = connector

    def send_market_order(self, action: Any, lot: float, sl: Any,
                          tp: Any, magic: int) -> Any:
        send = _first_attr(self._executor, ["send_market_order", "execute"])
        if send is None:
            raise TypeError("executor exposes no send_market_order")
        return send(action, lot, sl, tp, magic)

    def close_position(self, position: Any, **kwargs: Any) -> Any:
        fn = _first_attr(self._executor, ["close_position"])
        if fn is None:
            return {"ok": False, "reason": "executor has no close support"}
        return fn(position, **kwargs)

    def panic_close_all(self, positions: Optional[List[dict]] = None) -> List[Any]:
        return [self.close_position(position) for position in (positions or [])]

    close_all_positions = panic_close_all
    close_all = panic_close_all

    def check_spread_safe(self) -> Optional[bool]:
        fn = _first_attr(self._executor, ["check_spread_safe"])
        return fn() if fn is not None else None

    def get_open_positions(self) -> List[dict]:
        fn = _first_attr(self._executor,
                         ["get_open_positions", "fetch_positions",
                          "get_positions"])
        if fn is not None:
            try:
                result = fn()
                if result is not None:
                    return [dict(p) for p in result]
            except Exception:
                pass
        if self._connector is not None:
            fn = _first_attr(self._connector,
                             ["get_positions", "fetch_positions",
                              "positions"])
            if fn is not None:
                try:
                    result = fn()
                    if result is not None:
                        return [dict(p) for p in result]
                except Exception:
                    pass
        attr = getattr(self._executor, "open_positions", None)
        if isinstance(attr, list):
            return [dict(p) for p in attr]
        return []

    def modify_position(self, action: dict) -> Any:
        fn = _first_attr(self._executor,
                         ["modify_position", "apply_action", "modify"])
        if fn is None:
            log.info("[gateway] executor has no modify support; "
                     "stop-modify intent recorded only: %s", action)
            return None
        try:
            return fn(action)
        except TypeError:
            return fn(action.get("ticket"), action.get("sl_price"))


# ---------------------------------------------------------------------------
# Backend wiring — RiskManager + STRATEGIES registry + AutoTrader
# ---------------------------------------------------------------------------

def _build_risk_manager():
    """Build RiskManager/RiskConfig from backend core (env-seeded)."""
    from app.core.risk_manager import RiskConfig, RiskManager  # type: ignore

    config = RiskConfig(
        daily_loss_limit_pct=_env_float("GOLDQUANT_DAILY_LOSS_LIMIT_PCT", 3.0),
        max_positions=_env_int("GOLDQUANT_MAX_POSITIONS", 3),
        max_total_lot=_env_float("GOLDQUANT_MAX_TOTAL_LOT", 0.03),
        default_lot=_env_float("GOLDQUANT_DEFAULT_LOT", 0.01),
        hard_max_lot=_env_float("GOLDQUANT_HARD_MAX_LOT", 0.03),
        max_spread_points=_env_int("GOLDQUANT_MAX_SPREAD_POINTS", 350),
        point=_env_float("GOLDQUANT_POINT", 0.01),
    )
    return RiskManager(config=config)


def _build_strategies(cfg: GatewayConfig) -> Dict[str, Any]:
    """Return the {key: registry-entry} dict AutoTrader consumes."""
    from app.strategies.registry import STRATEGIES  # type: ignore

    if not cfg.enabled_strategies:
        return dict(STRATEGIES)
    selected: Dict[str, Any] = {}
    for key in cfg.enabled_strategies:
        if key in STRATEGIES:
            selected[key] = STRATEGIES[key]
        else:
            log.warning("strategy %r not in registry — ignored", key)
    return selected or dict(STRATEGIES)


def _build_connector(cfg: GatewayConfig):
    module = _load_gateway_module("mt5_connector")
    cls = _find_class(module, ["MT5Connector", "Mt5Connector", "Connector",
                               "GoldConnector"])
    if cls is None:
        log.warning("mt5_connector unavailable — using StubConnector "
                    "(no terminal connection will be made)")
        return StubConnector()
    for kwargs in ({"symbol": cfg.symbol},
                   {}):
        try:
            return cls(**kwargs)
        except TypeError:
            continue
    return cls()


def _build_executor(cfg: GatewayConfig, live: bool):
    module = _load_gateway_module("order_executor")
    cls = _find_class(module, ["GoldOrderExecutor", "OrderExecutor"])
    if cls is None:
        log.warning("order_executor unavailable — using built-in "
                    "DRY_RUN stub executor (paper only)")
        return DryRunExecutor(symbol=cfg.symbol,
                              max_spread_points=cfg.max_spread_points)
    # The real executor defaults to dry_run=True itself; live is passed
    # only when the full live gate (env + master switch) is satisfied.
    for kwargs in (
        {"symbol": cfg.symbol,
         "max_spread_points": cfg.max_spread_points,
         "dry_run": not live},
        {"symbol": cfg.symbol, "max_spread_points": cfg.max_spread_points},
        {},
    ):
        try:
            return cls(**kwargs)
        except TypeError:
            continue
    return cls()


def _build_streamer(cfg: GatewayConfig, connector: Any, live: bool = False):
    module = _load_gateway_module("tick_streamer")
    cls = _find_class(module, ["TickStreamer", "BarStreamer", "Streamer"])
    if cls is None:
        return StubStreamer()
    # Keyword-only construction: the real TickStreamer's first
    # positional parameter is `symbol`, so never pass the connector
    # positionally. dry_run mirrors the gateway mode so the streamer
    # only selects its real MT5 tick source when live is fully on.
    for kwargs in (
        {"symbol": cfg.symbol, "timeframe": cfg.timeframe,
         "history_bars": cfg.bars, "dry_run": not live},
        {"symbol": cfg.symbol, "timeframe": cfg.timeframe},
        {"symbol": cfg.symbol},
        {},
    ):
        try:
            return cls(**kwargs)
        except TypeError:
            continue
    return StubStreamer()


# ---------------------------------------------------------------------------
# Bar / tick fetching with layered fallbacks
# ---------------------------------------------------------------------------

_TIMEFRAME_MAP = {
    "M1": 1, "M5": 5, "M15": 15, "M30": 30,
    "H1": 16385, "H4": 16388, "D1": 16408,
}


def _bars_to_frame(raw: Any):
    """Normalise any bars payload to a DataFrame with the contract
    columns (time, open, high, low, close, volume), or None."""
    if raw is None:
        return None
    try:
        import pandas as pd
    except ImportError:
        log.error("pandas is required for bar handling but not installed")
        return None
    try:
        if isinstance(raw, pd.DataFrame):
            frame = raw.copy()
        elif isinstance(raw, (list, tuple)) and raw and isinstance(raw[0], dict):
            frame = pd.DataFrame(list(raw))
        else:  # numpy structured array from mt5.copy_rates_*
            frame = pd.DataFrame(raw)
            if "tick_volume" in frame.columns and "volume" not in frame.columns:
                frame = frame.rename(columns={"tick_volume": "volume"})
        for col in ("time", "open", "high", "low", "close", "volume"):
            if col not in frame.columns:
                return None
        frame = frame[["time", "open", "high", "low", "close", "volume"]]
        if "time" in frame.columns:
            try:
                numeric = pd.to_numeric(frame["time"], errors="coerce")
                if numeric.notna().all() and float(numeric.iloc[0]) > 1e8:
                    frame["time"] = pd.to_datetime(numeric, unit="s")
            except Exception:
                pass
        return frame.reset_index(drop=True)
    except Exception:
        log.warning("could not normalise bars payload:\n%s",
                    traceback.format_exc())
        return None


# ---------------------------------------------------------------------------
# The runner
# ---------------------------------------------------------------------------

class GatewayRunner:
    """Owns the whole automatic loop and its lifecycle."""

    def __init__(self, cfg: Optional[GatewayConfig] = None) -> None:
        self.cfg = cfg or GatewayConfig.from_env()
        self.live = live_requested()
        self._stop_requested = False
        self._stop_reason = ""
        self._connected = False
        self._frame_includes_forming = True
        self._last_closed_time: Any = None
        self._last_heartbeat = 0.0
        self._last_sync = 0.0
        self._day_anchor: Optional[str] = None
        self.stats: Dict[str, int] = {
            "bars_processed": 0, "orders_sent": 0,
            "modify_actions": 0, "reconnects": 0, "heartbeats": 0,
        }
        self.connector: Any = None
        self.executor: Any = None
        self.streamer: Any = None
        self.risk: Any = None
        self.trader: Any = None

    # -- lifecycle ------------------------------------------------------

    def request_stop(self, reason: str = "stop requested") -> None:
        if not self._stop_requested:
            log.info("stop requested: %s", reason)
        self._stop_requested = True
        self._stop_reason = reason

    def build(self) -> None:
        """Construct connector / executor / streamer / risk / trader."""
        from app.core.auto_trader import AutoTrader  # type: ignore

        cfg = self.cfg
        self.risk = _build_risk_manager()
        self.connector = _build_connector(cfg)
        raw_executor = _build_executor(cfg, self.live)
        self.executor = ExecutorAdapter(raw_executor, self.connector)
        self.streamer = _build_streamer(cfg, self.connector, self.live)
        strategies = _build_strategies(cfg)
        self.trader = AutoTrader(
            strategies=strategies,
            risk=self.risk,
            executor=self.executor,
            lot=cfg.lot,
            symbol=cfg.symbol,
        )
        log.info("strategies loaded: %s",
                 {k: v.get("magic") if isinstance(v, dict) else
                  getattr(v, "magic_number", "?")
                  for k, v in strategies.items()})
        log.info("mode: %s (GOLDQUANT_LIVE=%s, master=%s, dry_run=%s)",
                 "LIVE" if self.live else "DRY_RUN",
                 os.environ.get("GOLDQUANT_LIVE", "0"),
                 os.environ.get("GOLDQUANT_MASTER_LIVE_ENABLED", "0"),
                 os.environ.get("GOLDQUANT_DRY_RUN", "1 (default)"))
        if self.live:
            log.warning("LIVE MODE — real orders can be sent. "
                        "Hard SL + lot cap 0.03 + risk halts still apply.")

    # -- connection management -------------------------------------------

    def connect(self) -> bool:
        fn = _first_attr(self.connector, ["connect", "initialize", "start"])
        if fn is None:
            self._connected = False
            return False
        try:
            result = fn()
        except TypeError:
            try:
                result = fn(self.cfg.symbol)
            except Exception:
                log.warning("connector connect() raised:\n%s",
                            traceback.format_exc())
                self._connected = False
                return False
        except Exception:
            log.warning("connector connect() raised:\n%s",
                        traceback.format_exc())
            self._connected = False
            return False
        self._connected = bool(result) if result is not None else True
        if self._connected:
            log.info("MT5 connector connected (symbol=%s)", self.cfg.symbol)
        return self._connected

    def disconnect(self) -> None:
        fn = _first_attr(self.connector, ["disconnect", "shutdown", "close"])
        if fn is not None:
            try:
                fn()
            except Exception:
                pass
        self._connected = False

    def _connector_unavailable(self) -> bool:
        """True when connecting can never succeed on this machine
        (no MetaTrader5 package): the built-in stub, or a real
        connector reporting stub mode via available / is_stub."""
        if isinstance(self.connector, StubConnector):
            return True
        for attr in ("is_stub", "available"):
            value = getattr(self.connector, attr, None)
            if callable(value):
                try:
                    value = value()
                except Exception:
                    value = None
            if attr == "is_stub" and value:
                return True
            if attr == "available" and value is False:
                return True
        return False

    def ensure_connected(self, quick: bool = False) -> bool:
        """Connect, retrying with exponential backoff until stopped.

        When the connector can never connect here (stub mode), or in
        quick (--once) mode after a couple of attempts, returns False
        and the caller runs the idle DRY_RUN heartbeat path instead of
        spinning forever.
        """
        if self._connected:
            return True
        delay = 5.0
        attempts = 0
        while not self._stop_requested:
            if self.connect():
                return True
            attempts += 1
            if self._connector_unavailable():
                log.warning("no MT5 terminal available — entering idle "
                            "DRY_RUN mode (heartbeat only, no trading)")
                return False
            if quick and attempts >= 2:
                log.warning("quick mode: still not connected after %d "
                            "attempts — finishing the single iteration "
                            "in idle mode", attempts)
                return False
            log.warning("connect failed — retrying in %.0fs", delay)
            self._sleep(delay)
            delay = min(delay * 2, self.cfg.reconnect_max_seconds)
            self.stats["reconnects"] += 1
        return False

    def heartbeat(self) -> bool:
        fn = _first_attr(self.connector,
                         ["heartbeat", "ping", "is_connected"])
        if fn is None:
            return self._connected
        try:
            result = fn()
        except Exception:
            log.warning("heartbeat raised:\n%s", traceback.format_exc())
            return False
        self.stats["heartbeats"] += 1
        return bool(result) if result is not None else self._connected

    # -- market data -------------------------------------------------------

    def fetch_bars(self):
        """Latest bars incl. the still-forming bar, or None.

        The connector is tried first: it reads rates straight from the
        terminal. The streamer is the fallback — its get_bars() returns
        CLOSED bars only, which the closed-bar logic below also
        handles (it simply finds no newer closed bar on most polls).
        An empty-but-valid frame from the connector (stub mode) is a
        definitive "no data" and stops the fallback chain.
        """
        raw = None
        self._frame_includes_forming = True
        for source_idx, (target, names) in enumerate((
            (self.connector, ["get_bars", "fetch_bars", "copy_rates",
                              "get_rates"]),
            (self.streamer, ["get_bars_df", "get_bars", "fetch_bars",
                             "bars"]),
        )):
            # A source that silently fell back to synthetic data must never
            # drive a live executor after a terminal/package failure.
            if self.live and target is self.streamer and getattr(target, "is_stub", True):
                continue
            fn = _first_attr(target, names)
            if fn is None:
                continue
            for args, kwargs in (
                ((self.cfg.symbol, self.cfg.timeframe, self.cfg.bars), {}),
                ((self.cfg.symbol, self.cfg.bars), {}),
                ((), {"symbol": self.cfg.symbol,
                      "timeframe": self.cfg.timeframe,
                      "count": self.cfg.bars}),
                ((), {}),
            ):
                try:
                    raw = fn(*args, **kwargs)
                except TypeError:
                    continue
                except Exception:
                    log.warning("bar fetch via %s raised:\n%s",
                                names, traceback.format_exc())
                    raw = None
                if raw is not None:
                    break
            if raw is not None:
                # Streamer bars are already closed-only; connector /
                # direct-MT5 rates include the still-forming bar.
                self._frame_includes_forming = source_idx == 0
                break
        if raw is None:
            raw = self._fetch_bars_via_mt5()
            self._frame_includes_forming = True
        return _bars_to_frame(raw)

    def _fetch_bars_via_mt5(self):
        """Last-resort direct MetaTrader5 read (guarded import)."""
        try:
            import MetaTrader5 as mt5  # type: ignore
        except Exception:  # broken platform DLLs are also stub-safe
            return None
        try:
            tf = getattr(mt5, f"TIMEFRAME_{self.cfg.timeframe}", None)
            if tf is None:
                tf = _TIMEFRAME_MAP.get(self.cfg.timeframe, 5)
            rates = mt5.copy_rates_from_pos(
                self.cfg.symbol, tf, 0, self.cfg.bars)
            return rates
        except Exception:
            return None

    def fetch_tick(self) -> Optional[dict]:
        for target, names in (
            (self.connector, ["get_tick", "fetch_tick", "tick"]),
            (self.streamer, ["get_tick", "fetch_tick", "tick", "poll_tick"]),
        ):
            if self.live and target is self.streamer and getattr(target, "is_stub", True):
                continue
            fn = _first_attr(target, names)
            if fn is None:
                continue
            for args in ((self.cfg.symbol,), ()):
                try:
                    tick = fn(*args)
                except TypeError:
                    continue
                except Exception:
                    tick = None
                if tick is not None:
                    if self.live and isinstance(tick, dict) and tick.get("stub", False):
                        continue
                    return dict(tick) if isinstance(tick, dict) else {
                        "bid": getattr(tick, "bid", None),
                        "ask": getattr(tick, "ask", None),
                        "time": getattr(tick, "time", None),
                        "symbol": self.cfg.symbol,
                    }
        return None

    def fetch_positions(self) -> List[dict]:
        if self.executor is not None:
            try:
                return self.executor.get_open_positions()
            except Exception:
                pass
        return []

    def fetch_equity(self) -> Optional[float]:
        fn = _first_attr(self.connector,
                         ["get_account", "account", "get_account_info"])
        if fn is not None:
            try:
                account = fn()
            except Exception:
                account = None
            if isinstance(account, dict):
                for key in ("equity", "balance"):
                    value = account.get(key)
                    if value is not None:
                        return float(value)
            elif account is not None:
                value = getattr(account, "equity", None)
                if value is not None:
                    return float(value)
        return None

    # -- control files / master switch / panic ----------------------------

    def _file_exists(self, path: str) -> bool:
        return bool(path) and Path(path).is_file()

    def check_external_controls(self, positions: List[dict]) -> bool:
        """Return False when the loop must stop (master off / panic)."""
        if self._file_exists(self.cfg.panic_file):
            log.error("PANIC file detected (%s) — panic close + stop",
                      self.cfg.panic_file)
            self._do_panic(positions)
            self.request_stop("panic file")
            return False
        if self.risk is not None and getattr(self.risk, "panicked", False):
            log.error("risk manager panicked — stopping loop")
            self._do_panic(positions)
            self.request_stop("risk panic")
            return False
        if self.trader is not None and self.trader.scheduler is not None:
            scheduler = self.trader.scheduler
            if getattr(scheduler, "panicked", False):
                log.error("scheduler panicked — stopping loop")
                self.request_stop("scheduler panic")
                return False
        if self._file_exists(self.cfg.stop_file):
            log.info("STOP file detected (%s) — graceful stop",
                     self.cfg.stop_file)
            self.request_stop("stop file")
            return False
        # App master switch: when a live session's master switch is
        # turned off mid-run, drop back to a graceful stop rather than
        # silently continuing to trade.
        if self.live and not live_requested():
            log.error("master switch turned OFF mid-run — graceful stop")
            self.request_stop("master switch off")
            return False
        return True

    def _do_panic(self, positions: List[dict]) -> None:
        try:
            if self.trader is not None:
                plan = self.trader.panic(positions)
                log.error("panic close plan: %d action(s): %s",
                          len(plan), plan)
            elif self.risk is not None and hasattr(self.risk, "panic"):
                self.risk.panic()
        except Exception:
            log.warning("panic handling raised:\n%s", traceback.format_exc())

    # -- day rollover / equity ----------------------------------------------

    def sync_account(self, positions: List[dict]) -> None:
        equity = self.fetch_equity()
        if equity is None or self.risk is None:
            return
        today = time.strftime("%Y-%m-%d")
        if self._day_anchor != today:
            self._day_anchor = today
            self.risk.start_day(equity)
            log.info("new trading day %s anchored at equity %.2f",
                     today, equity)
        halted = self.risk.update_equity(equity)
        if halted:
            log.error("risk manager HALTED: %s — no new orders will pass",
                      getattr(self.risk, "halt_reason", ""))

    # -- main loop -----------------------------------------------------------

    def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while not self._stop_requested and time.monotonic() < end:
            time.sleep(min(0.25, max(0.0, end - time.monotonic())))

    def run(self, once: bool = False) -> int:
        """Run the automatic loop. Returns a process exit code."""
        self.build()
        if self.trader is not None:
            self.trader.start()  # scheduler master switch ON
        connected = self.ensure_connected(quick=once)
        idle_mode = not connected
        log.info("gateway loop started (symbol=%s timeframe=%s bars=%d "
                 "poll=%.1fs idle=%s)",
                 self.cfg.symbol, self.cfg.timeframe, self.cfg.bars,
                 self.cfg.poll_seconds, idle_mode)
        try:
            while not self._stop_requested:
                loop_started = time.monotonic()

                positions = self.fetch_positions() if not idle_mode else []

                if not self.check_external_controls(positions):
                    break

                # Heartbeat / reconnect.
                if loop_started - self._last_heartbeat >= \
                        self.cfg.heartbeat_seconds:
                    self._last_heartbeat = loop_started
                    if idle_mode and not self._connector_unavailable():
                        # A previously unavailable terminal may become ready.
                        # Retry once per heartbeat without blocking this loop.
                        idle_mode = not self.connect()
                    if not idle_mode and not self.heartbeat():
                        log.warning("heartbeat failed — reconnecting")
                        self._connected = False
                        self.disconnect()
                        idle_mode = not self.ensure_connected(quick=once)
                        positions = self.fetch_positions() if not idle_mode else []

                # Periodic account sync (equity -> risk breakers).
                if not idle_mode and loop_started - self._last_sync >= \
                        self.cfg.sync_seconds:
                    self._last_sync = loop_started
                    positions = self.fetch_positions()
                    self.sync_account(positions)

                if not idle_mode:
                    self._process_market(positions)

                if once:
                    break
                elapsed = time.monotonic() - loop_started
                self._sleep(max(0.0, self.cfg.poll_seconds - elapsed))
        except KeyboardInterrupt:
            log.info("KeyboardInterrupt — graceful stop")
        finally:
            self._shutdown()
        return 0

    def _process_market(self, positions: List[dict]) -> None:
        """One poll iteration: tick management + closed-bar trading."""
        assert self.trader is not None

        # 0) Advance the streamer (it builds its closed bars by
        #    polling its tick source); harmless when unsupported.
        poll_once = _first_attr(self.streamer, ["poll_once"])
        if poll_once is not None:
            try:
                poll_once()
            except Exception:
                pass

        # 1) Tick-level position management (trailing / break-even).
        tick = self.fetch_tick()
        if tick is not None:
            try:
                actions = self.trader.manage_positions(tick, positions)
            except Exception:
                log.warning("manage_positions raised:\n%s",
                            traceback.format_exc())
                actions = []
            if actions:
                self.stats["modify_actions"] += len(actions)
                log.info("stop-modify actions: %s", actions)

        # 2) Closed-bar signal processing.
        frame = self.fetch_bars()
        if frame is None or len(frame) == 0:
            return
        # Connector/MT5 frames carry the still-forming bar as the
        # last row — drop it. Streamer frames are closed-only already.
        # Either way, strategies receive closed bars only.
        if self._frame_includes_forming:
            if len(frame) < 2:
                return
            closed = frame.iloc[:-1].reset_index(drop=True)
        else:
            closed = frame.reset_index(drop=True)
        last_closed_time = closed.iloc[-1]["time"]
        if self._last_closed_time is not None and \
                str(last_closed_time) == str(self._last_closed_time):
            return  # no new closed bar yet
        self._last_closed_time = last_closed_time
        self.stats["bars_processed"] += 1

        positions = self.fetch_positions()
        self.sync_account(positions)
        try:
            executed = self.trader.on_closed_bar(
                closed, open_positions=positions)
        except Exception:
            log.warning("on_closed_bar raised:\n%s", traceback.format_exc())
            return
        if executed:
            self.stats["orders_sent"] += len(executed)
            for record in executed:
                log.info("ORDER %s lot=%.2f sl=%s tp=%s magic=%s -> %s",
                         record.get("action"), record.get("lot"),
                         record.get("sl_price"), record.get("tp_price"),
                         record.get("magic"), record.get("executor_result"))
        rejections = getattr(self.trader, "rejections", [])
        if rejections:
            for rejection in rejections[-3:]:
                log.debug("rejection/skip: %s", rejection)

    def _shutdown(self) -> None:
        log.info("gateway stopping (%s) — stats: %s",
                 self._stop_reason or "loop ended", self.stats)
        if self.trader is not None:
            try:
                self.trader.pause()
            except Exception:
                pass
        self.disconnect()
        log.info("gateway stopped cleanly")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _setup_logging() -> None:
    level = _env_str("GOLDQUANT_LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="run_gateway",
        description="gold-quant-app fully automatic MT5 gateway "
                    "(default DRY_RUN; live needs GOLDQUANT_LIVE=1 + "
                    "GOLDQUANT_MASTER_LIVE_ENABLED=1 + GOLDQUANT_DRY_RUN=0)")
    parser.add_argument("--symbol", default=None)
    parser.add_argument("--timeframe", default=None)
    parser.add_argument("--bars", type=int, default=None)
    parser.add_argument("--poll-seconds", type=float, default=None)
    parser.add_argument("--once", action="store_true",
                        help="run a single poll iteration, then exit "
                             "(smoke check)")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    _setup_logging()
    args = _parse_args(argv)
    cfg = GatewayConfig.from_env()
    if args.symbol:
        cfg.symbol = args.symbol
    if args.timeframe:
        cfg.timeframe = args.timeframe
    if args.bars:
        cfg.bars = max(50, args.bars)
    if args.poll_seconds:
        cfg.poll_seconds = max(0.1, args.poll_seconds)

    runner = GatewayRunner(cfg)

    def _on_signal(signum, _frame):  # graceful stop on SIGINT/SIGTERM
        runner.request_stop(f"signal {signum}")

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass  # not the main thread / unsupported platform

    try:
        return runner.run(once=args.once)
    except Exception:
        log.error("gateway crashed:\n%s", traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
