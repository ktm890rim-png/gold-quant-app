"""Tick / bar streamer for gold-quant-app (package #21).

Polls MT5 (or a synthetic fake source in dry mode), aggregates ticks
into CLOSED bars per timeframe, and exposes the feed through three
interfaces that all share the same internal state:

1. **Callbacks** — ``on_tick`` / ``on_bar`` / ``on_frame`` callables
   (sync or ``async def``) registered on the streamer. Bar callbacks
   receive one closed-bar dict; frame callbacks receive the full bars
   DataFrame (columns ``time, open, high, low, close, volume``) exactly
   as ``AutoTrader.on_closed_bar(df)`` and the strategies expect it.
2. **Async generators** — ``stream_ticks()``, ``stream_bars()``,
   ``stream_frames()`` and ``stream_events()`` (typed ``tick`` / ``bar``
   envelopes, JSON-serialisable, ready for a WebSocket broadcast loop).
   ``create_subscription()`` returns an ``asyncio.Queue`` fan-out
   channel for multi-client WebSocket handlers.
3. **Direct AutoTrader feeding** — ``attach_auto_trader(trader)`` makes
   every closed bar call ``trader.on_closed_bar(bars_df)`` and every
   tick call ``trader.manage_positions(tick, positions)`` when a
   positions provider is supplied. No manual step sits inside the loop.

Safety / environment rules (project-wide, encoded here too):

* Default mode is PAPER / DRY_RUN. When MetaTrader5 is missing, the
  terminal is unreachable, or ``dry_run=True`` (the default unless the
  caller explicitly opts out), a clearly-labelled synthetic source is
  used — its ticks/bars carry ``"stub": True`` and are NOT real market
  data.
* The ``MetaTrader5`` import is guarded: this module imports and runs
  fine without the package installed.
* No credentials anywhere: MT5 login is the connector's job and reads
  env only; this module never logs in and never reads secrets.
* Nothing is imported from ``~/workspace/mt5-trader`` (read-only data
  reference only, per project rules).

Tick dict shape (what callbacks, generators and ``on_tick`` hooks see)::

    {"symbol": "XAUUSD", "time": <datetime, UTC>, "timestamp": <epoch>,
     "bid": float, "ask": float, "last": float, "price": float (mid),
     "mid": float, "spread": float (price), "spread_points": float,
     "volume": float, "stub": bool}

Bar dict shape::

    {"symbol": "XAUUSD", "timeframe": "M5", "time": <datetime, UTC>,
     "timestamp": <epoch>, "open": float, "high": float, "low": float,
     "close": float, "volume": float, "ticks": int, "closed": True,
     "stub": bool}

Only pandas / numpy / stdlib are used.
"""

from __future__ import annotations

import asyncio
import inspect
import math
import os
import random
import threading
import time as _time
from collections import deque
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Callable, Deque, Dict, Iterable, \
    List, Optional

try:  # pandas is part of the backend stack; guard so tick-only use works
    import pandas as pd
except Exception:  # pragma: no cover - pandas missing
    pd = None  # type: ignore[assignment]

try:  # MetaTrader5 is optional and Windows-terminal bound. Guarded.
    import MetaTrader5 as _mt5  # type: ignore
    MT5_AVAILABLE = True
except Exception:  # pragma: no cover - exercised on non-MT5 machines
    _mt5 = None  # type: ignore[assignment]
    MT5_AVAILABLE = False

__all__ = [
    "MT5_AVAILABLE",
    "TIMEFRAME_SECONDS",
    "TIMEFRAME_ALIASES",
    "timeframe_seconds",
    "floor_time",
    "normalize_tick",
    "bars_to_dataframe",
    "tick_payload",
    "bar_payload",
    "BarBuilder",
    "SyntheticTickSource",
    "FakeTickSource",
    "MT5TickSource",
    "TickStreamer",
    "create_streamer",
]


# ---------------------------------------------------------------------------
# Timeframes
# ---------------------------------------------------------------------------

TIMEFRAME_SECONDS: Dict[str, int] = {
    "M1": 60,
    "M2": 120,
    "M3": 180,
    "M4": 240,
    "M5": 300,
    "M6": 360,
    "M10": 600,
    "M12": 720,
    "M15": 900,
    "M20": 1200,
    "M30": 1800,
    "H1": 3600,
    "H2": 7200,
    "H3": 10800,
    "H4": 14400,
    "H6": 21600,
    "H8": 28800,
    "H12": 43200,
    "D1": 86400,
    "W1": 604800,
}

# Lower-case / verbose spellings accepted anywhere a timeframe is taken.
TIMEFRAME_ALIASES: Dict[str, str] = {
    "1m": "M1", "2m": "M2", "3m": "M3", "4m": "M4", "5m": "M5",
    "6m": "M6", "10m": "M10", "12m": "M12", "15m": "M15",
    "20m": "M20", "30m": "M30",
    "1h": "H1", "2h": "H2", "3h": "H3", "4h": "H4", "6h": "H6",
    "8h": "H8", "12h": "H12",
    "1d": "D1", "d": "D1", "1w": "W1", "w": "W1",
    "m1": "M1", "m5": "M5", "m15": "M15", "m30": "M30",
    "h1": "H1", "h4": "H4", "d1": "D1", "w1": "W1",
}


def canonical_timeframe(timeframe: str) -> str:
    """Normalise a timeframe spelling to its canonical MT5-style name."""
    tf = str(timeframe or "M5").strip()
    if tf in TIMEFRAME_SECONDS:
        return tf
    upper = tf.upper()
    if upper in TIMEFRAME_SECONDS:
        return upper
    alias = TIMEFRAME_ALIASES.get(tf) or TIMEFRAME_ALIASES.get(tf.lower())
    if alias:
        return alias
    raise ValueError(f"unknown timeframe: {timeframe!r}")


def timeframe_seconds(timeframe: str) -> int:
    """Length of one bar of ``timeframe`` in seconds."""
    return TIMEFRAME_SECONDS[canonical_timeframe(timeframe)]


def _to_utc_datetime(value: Any) -> datetime:
    """Best-effort conversion of a timestamp-ish value to aware UTC."""
    if isinstance(value, datetime):
        return value if value.tzinfo is not None \
            else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = float(value)
        if v > 1e12:  # epoch millis
            v /= 1000.0
        return datetime.fromtimestamp(v, tz=timezone.utc)
    if pd is not None:
        try:
            ts = pd.to_datetime(value, utc=True)
            if ts is not None and not _is_nan(ts):
                return ts.to_pydatetime()
        except Exception:
            pass
    raise ValueError(f"cannot interpret timestamp: {value!r}")


def _is_nan(value: Any) -> bool:
    try:
        return bool(value is None or (isinstance(value, float)
                                      and math.isnan(value)))
    except Exception:
        return False


def _f(value: Any) -> Optional[float]:
    if _is_nan(value):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(out) else out


def floor_time(moment: datetime, seconds: int) -> datetime:
    """Floor ``moment`` to the start of its ``seconds``-wide bucket (UTC)."""
    moment = _to_utc_datetime(moment)
    epoch = int(moment.timestamp())
    floored = epoch - (epoch % int(seconds))
    return datetime.fromtimestamp(floored, tz=timezone.utc)


# ---------------------------------------------------------------------------
# Tick / bar normalisation + payloads
# ---------------------------------------------------------------------------

def normalize_tick(raw: Any, symbol: str = "XAUUSD",
                   point: float = 0.01, stub: bool = False) -> dict:
    """Normalise a raw tick (dict / MT5 namedtuple-ish) to the tick shape.

    Accepts dicts with any of bid/ask/last/price/close/mid keys and
    objects with matching attributes (e.g. an MT5 ``Tick`` struct).
    """
    if isinstance(raw, dict):
        get = raw.get
    else:
        get = lambda k, d=None: getattr(raw, k, d)  # noqa: E731
    bid = _f(get("bid"))
    ask = _f(get("ask"))
    last = _f(get("last")) or _f(get("price")) or _f(get("close")) \
        or _f(get("mid"))
    if last is None and bid is not None and ask is not None:
        last = (bid + ask) / 2.0
    if bid is None:
        bid = last
    if ask is None:
        ask = last
    if bid is None or ask is None or last is None:
        raise ValueError(f"tick carries no usable price: {raw!r}")
    mid = (bid + ask) / 2.0
    when_raw = get("time", None)
    if when_raw is None:
        when_raw = get("timestamp", None)
    when = _to_utc_datetime(when_raw) if when_raw is not None \
        else datetime.now(timezone.utc)
    spread = max(ask - bid, 0.0)
    volume = _f(get("volume")) or _f(get("volume_real")) or 0.0
    return {
        "symbol": str(get("symbol", None) or symbol),
        "time": when,
        "timestamp": when.timestamp(),
        "bid": float(bid),
        "ask": float(ask),
        "last": float(last),
        "price": float(mid),
        "mid": float(mid),
        "spread": float(spread),
        "spread_points": float(spread / point) if point else 0.0,
        "volume": float(volume),
        "stub": bool(get("stub", stub)),
    }


def tick_payload(tick: dict) -> dict:
    """JSON-serialisable WebSocket envelope for one tick."""
    when = _to_utc_datetime(tick["time"])
    return {
        "type": "tick",
        "data": {
            "symbol": tick.get("symbol", "XAUUSD"),
            "time": when.isoformat(),
            "timestamp": when.timestamp(),
            "bid": tick.get("bid"),
            "ask": tick.get("ask"),
            "last": tick.get("last"),
            "price": tick.get("price", tick.get("mid")),
            "spread_points": tick.get("spread_points"),
            "volume": tick.get("volume", 0.0),
            "stub": bool(tick.get("stub", False)),
        },
    }


def bar_payload(bar: dict) -> dict:
    """JSON-serialisable WebSocket envelope for one closed bar."""
    when = _to_utc_datetime(bar["time"])
    return {
        "type": "bar",
        "data": {
            "symbol": bar.get("symbol", "XAUUSD"),
            "timeframe": bar.get("timeframe"),
            "time": when.isoformat(),
            "timestamp": when.timestamp(),
            "open": bar.get("open"),
            "high": bar.get("high"),
            "low": bar.get("low"),
            "close": bar.get("close"),
            "volume": bar.get("volume", 0.0),
            "closed": True,
            "stub": bool(bar.get("stub", False)),
        },
    }


def bars_to_dataframe(bars: Iterable[dict]) -> Any:
    """Bars (list of bar dicts) -> DataFrame(time, open, high, low,
    close, volume), sorted by time. Requires pandas."""
    if pd is None:  # pragma: no cover
        raise RuntimeError("pandas is required for bars_to_dataframe")
    rows = [{
        "time": _to_utc_datetime(b["time"]),
        "open": float(b["open"]),
        "high": float(b["high"]),
        "low": float(b["low"]),
        "close": float(b["close"]),
        "volume": float(b.get("volume", 0.0)),
    } for b in bars]
    df = pd.DataFrame(rows, columns=["time", "open", "high", "low",
                                     "close", "volume"])
    if len(df):
        df = df.sort_values("time").reset_index(drop=True)
    return df


# ---------------------------------------------------------------------------
# Bar builder: tick aggregation into closed bars
# ---------------------------------------------------------------------------

class BarBuilder:
    """Aggregates a tick stream into closed OHLCV bars for one timeframe.

    Feed ticks in time order via :meth:`update`; it returns the bar that
    just closed (or ``None`` while the current bar is still forming).
    The forming bar is available via :attr:`current`. A tick landing in
    an older bucket than the forming bar is ignored (late tick) and
    counted in :attr:`late_ticks`.
    """

    def __init__(self, symbol: str = "XAUUSD", timeframe: str = "M5"):
        self.symbol = symbol or "XAUUSD"
        self.timeframe = canonical_timeframe(timeframe)
        self.seconds = TIMEFRAME_SECONDS[self.timeframe]
        self._current: Optional[dict] = None
        self.closed_count = 0
        self.late_ticks = 0

    @property
    def current(self) -> Optional[dict]:
        """The still-forming bar (a copy), or None before the first tick."""
        return dict(self._current) if self._current is not None else None

    def _open_bar(self, tick: dict) -> dict:
        price = float(tick.get("price", tick.get("mid", tick["last"])))
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "time": floor_time(tick["time"], self.seconds),
            "open": price,
            "high": price,
            "low": price,
            "close": price,
            "volume": 0.0,
            "ticks": 0,
            "closed": False,
            "stub": bool(tick.get("stub", False)),
        }

    def update(self, tick: dict) -> Optional[dict]:
        """Feed one normalised tick; return the closed bar if one closed."""
        price = float(tick.get("price", tick.get("mid", tick["last"])))
        bucket = floor_time(tick["time"], self.seconds)
        closed: Optional[dict] = None
        if self._current is None:
            self._current = self._open_bar(tick)
        elif bucket > self._current["time"]:
            # A seed-primed placeholder bar (0 ticks) is context only —
            # never emit it as a real bar.
            if self._current.get("ticks", 0) > 0:
                closed = self._close_current()
            self._current = self._open_bar(tick)
            # Keep the new bar's open anchored to this tick's bucket even
            # when whole buckets were skipped (weekend / halt gaps).
            self._current["time"] = bucket
        elif bucket < self._current["time"]:
            self.late_ticks += 1
            return None
        bar = self._current
        bar["high"] = max(bar["high"], price)
        bar["low"] = min(bar["low"], price)
        bar["close"] = price
        bar["ticks"] += 1
        tick_volume = _f(tick.get("volume")) or 0.0
        # MT5 gold ticks usually carry volume 0; fall back to tick count
        # so the volume column is never a useless all-zero series.
        bar["volume"] += tick_volume if tick_volume > 0 else 1.0
        return closed

    def _close_current(self) -> dict:
        bar = dict(self._current)  # type: ignore[arg-type]
        bar["timestamp"] = _to_utc_datetime(bar["time"]).timestamp()
        bar["closed"] = True
        self.closed_count += 1
        return bar

    def flush(self) -> Optional[dict]:
        """Force-close the forming bar (shutdown / end of a replay)."""
        if self._current is None or self._current.get("ticks", 0) == 0:
            self._current = None
            return None
        closed = self._close_current()
        self._current = None
        return closed

    def seed(self, bar: dict) -> None:
        """Adopt a historical bar's close as the next bar's context.

        Only the timeframe bucket bookkeeping is affected: the next tick
        in a later bucket starts a fresh bar (history itself is kept by
        the streamer, not the builder)."""
        bucket = floor_time(bar["time"], self.seconds)
        nxt = bucket + timedelta(seconds=self.seconds)
        price = float(bar["close"])
        self._current = {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "time": nxt,
            "open": price,
            "high": price,
            "low": price,
            "close": price,
            "volume": 0.0,
            "ticks": 0,
            "closed": False,
            "stub": bool(bar.get("stub", False)),
        }


# ---------------------------------------------------------------------------
# Tick sources
# ---------------------------------------------------------------------------

class SyntheticTickSource:
    """Fake tick source for DRY_RUN / tests — NOT real market data.

    A seeded random walk around ``seed_price`` with a fixed typical
    XAUUSD spread. With ``time_step_seconds`` set, each poll advances a
    virtual clock by that step instead of using wall time, so tests can
    cross bar boundaries in milliseconds; without it, ticks are stamped
    with the current UTC time.
    """

    stub = True

    def __init__(self, symbol: str = "XAUUSD", seed_price: float = 2650.0,
                 spread_price: float = 0.30, volatility: float = 0.35,
                 seed: Optional[int] = 42,
                 time_step_seconds: Optional[float] = None,
                 start_time: Optional[Any] = None):
        self.symbol = symbol or "XAUUSD"
        self.price = float(seed_price)
        self.spread_price = float(spread_price)
        self.volatility = float(volatility)
        self._rng = random.Random(seed)
        self.time_step_seconds = time_step_seconds
        self._virtual = _to_utc_datetime(start_time) if start_time \
            else datetime.now(timezone.utc)

    def _now(self) -> datetime:
        if self.time_step_seconds is not None:
            self._virtual += timedelta(seconds=float(self.time_step_seconds))
            return self._virtual
        return datetime.now(timezone.utc)

    def poll_tick(self) -> dict:
        step = self._rng.gauss(0.0, self.volatility)
        self.price = max(self.price + step, 1.0)
        half = self.spread_price / 2.0
        mid = self.price
        return normalize_tick({
            "symbol": self.symbol,
            "time": self._now(),
            "bid": mid - half,
            "ask": mid + half,
            "last": mid,
            "volume": 0.0,
            "stub": True,
        }, symbol=self.symbol, stub=True)

    def generate_history(self, count: int, timeframe: str = "M5",
                         end_time: Optional[Any] = None) -> List[dict]:
        """Deterministic synthetic CLOSED bars ending at the last closed
        bucket before ``end_time`` (for seeding the streamer's history)."""
        seconds = timeframe_seconds(timeframe)
        end = _to_utc_datetime(end_time) if end_time is not None \
            else floor_time(datetime.now(timezone.utc), seconds)
        price = self.price
        bars: List[dict] = []
        for i in range(int(count), 0, -1):
            start = end - timedelta(seconds=seconds * i)
            open_ = price
            close = max(open_ + self._rng.gauss(0.0, self.volatility * 4),
                        1.0)
            high = max(open_, close) + abs(self._rng.gauss(0.0, 0.4))
            low = min(open_, close) - abs(self._rng.gauss(0.0, 0.4))
            bars.append({
                "symbol": self.symbol,
                "timeframe": canonical_timeframe(timeframe),
                "time": start,
                "timestamp": start.timestamp(),
                "open": round(open_, 2),
                "high": round(high, 2),
                "low": round(low, 2),
                "close": round(close, 2),
                "volume": float(self._rng.randint(40, 400)),
                "ticks": int(self._rng.randint(40, 400)),
                "closed": True,
                "stub": True,
            })
            price = close
        self.price = price
        return bars


# Friendly alias: the contract calls this the "fake source in dry mode".
FakeTickSource = SyntheticTickSource


class MT5TickSource:
    """Polls a live MT5 terminal via an (injected or imported) module.

    The module is only *polled* here — ``symbol_info_tick`` for ticks
    and ``copy_rates_from_pos`` for closed-bar history. Login /
    connection lifecycle belongs to ``mt5_connector``; credentials are
    never touched by this module. When the terminal is unreachable,
    :meth:`poll_tick` returns ``None`` instead of raising, so the
    streamer can keep retrying on its poll interval.
    """

    stub = False

    def __init__(self, symbol: str = "XAUUSD", mt5_module: Any = None,
                 point: float = 0.01):
        self.symbol = symbol or "XAUUSD"
        self.point = float(point)
        self.mt5 = mt5_module if mt5_module is not None else _mt5
        if self.mt5 is None:
            raise RuntimeError(
                "MetaTrader5 package/terminal unavailable; "
                "use dry_run=True (synthetic source) instead")
        try:  # make sure the symbol is visible in Market Watch
            select = getattr(self.mt5, "symbol_select", None)
            if callable(select):
                select(self.symbol, True)
        except Exception:
            pass

    def poll_tick(self) -> Optional[dict]:
        try:
            raw = self.mt5.symbol_info_tick(self.symbol)
        except Exception:
            return None
        if raw is None:
            return None
        try:
            tick = normalize_tick(raw, symbol=self.symbol, point=self.point)
        except (ValueError, TypeError):
            return None
        # MT5 tick times arrive as epoch seconds already.
        tick["stub"] = False
        return tick

    def fetch_history(self, count: int,
                      timeframe: str = "M5") -> List[dict]:
        """Last ``count`` CLOSED bars from the terminal (the still-forming
        final rate returned by MT5 is dropped)."""
        tf_name = "TIMEFRAME_" + canonical_timeframe(timeframe)
        tf_const = getattr(self.mt5, tf_name, None)
        if tf_const is None:
            return []
        try:
            rates = self.mt5.copy_rates_from_pos(self.symbol, tf_const,
                                                 0, int(count) + 1)
        except Exception:
            return []
        if rates is None or len(rates) == 0:
            return []
        bars: List[dict] = []
        for r in list(rates)[:-1]:  # last entry is the forming bar
            try:
                when = _to_utc_datetime(_f(_field(r, "time")) or 0)
                bars.append({
                    "symbol": self.symbol,
                    "timeframe": canonical_timeframe(timeframe),
                    "time": when,
                    "timestamp": when.timestamp(),
                    "open": float(_field(r, "open")),
                    "high": float(_field(r, "high")),
                    "low": float(_field(r, "low")),
                    "close": float(_field(r, "close")),
                    "volume": float(_field(r, "tick_volume",
                                           _field(r, "volume", 0.0)) or 0.0),
                    "ticks": 0,
                    "closed": True,
                    "stub": False,
                })
            except (TypeError, ValueError):
                continue
        return bars[-int(count):] if count else bars


def _field(record: Any, name: str, default: Any = None) -> Any:
    if isinstance(record, dict):
        return record.get(name, default)
    try:
        return record[name]  # numpy structured array row
    except Exception:
        return getattr(record, name, default)


# ---------------------------------------------------------------------------
# The streamer
# ---------------------------------------------------------------------------

class TickStreamer:
    """Poll a tick source, build closed bars, fan out ticks and bars.

    Parameters
    ----------
    symbol, timeframe:
        Instrument and bar timeframe (``M1``..``W1``, aliases accepted).
    poll_interval:
        Seconds between source polls in the run/stream loops.
    history_bars:
        How many closed bars to retain (ring buffer) and to seed from
        the source at startup when it offers history.
    source:
        Tick source override: an object with ``poll_tick()`` (and
        optionally ``fetch_history()`` / ``generate_history()``), a
        callable returning a tick dict / ``None``, or an iterable of
        tick dicts (replayed in order — handy for tests/backtests).
    dry_run:
        ``None`` (default) = dry unless a real MT5 module is usable and
        the caller passed ``dry_run=False``. ``True`` forces the
        synthetic source. Either way the streamer itself NEVER sends
        orders; the flag only selects the data source.
    on_tick / on_bar / on_frame:
        Optional first callbacks (more can be added later).
    auto_trader:
        Optional AutoTrader (or any object with ``on_closed_bar(df)``
        and ``manage_positions(tick, positions)``).
    """

    def __init__(self, symbol: str = "XAUUSD", timeframe: str = "M5",
                 poll_interval: float = 1.0, history_bars: int = 500,
                 source: Any = None, dry_run: Optional[bool] = None,
                 mt5_module: Any = None, point: float = 0.01,
                 seed_price: float = 2650.0,
                 on_tick: Optional[Callable] = None,
                 on_bar: Optional[Callable] = None,
                 on_frame: Optional[Callable] = None,
                 auto_trader: Any = None,
                 positions_provider: Optional[Callable] = None):
        self.symbol = symbol or "XAUUSD"
        self.timeframe = canonical_timeframe(timeframe)
        self.poll_interval = max(float(poll_interval), 0.0)
        self.history_bars = max(int(history_bars), 1)
        self.point = float(point)

        self._iter_source: Optional[Iterable] = None
        self.source, self.dry_run = self._resolve_source(
            source, dry_run, mt5_module, seed_price)
        self.is_stub = bool(getattr(self.source, "stub", self.dry_run))

        self.builder = BarBuilder(self.symbol, self.timeframe)
        self._bars: Deque[dict] = deque(maxlen=self.history_bars)
        self._last_bar_time: Optional[datetime] = None
        self.latest_tick: Optional[dict] = None
        self.ticks_seen = 0
        self.bars_closed = 0
        self.last_actions: List[dict] = []   # last AutoTrader actions
        self.errors: List[dict] = []         # callback/source errors

        self._tick_callbacks: List[Callable] = []
        self._bar_callbacks: List[Callable] = []
        self._frame_callbacks: List[Callable] = []
        if on_tick is not None:
            self.add_tick_callback(on_tick)
        if on_bar is not None:
            self.add_bar_callback(on_bar)
        if on_frame is not None:
            self.add_frame_callback(on_frame)

        self._subscribers: List["asyncio.Queue"] = []
        self.auto_trader: Any = None
        self.positions_provider = positions_provider
        if auto_trader is not None:
            self.attach_auto_trader(auto_trader, positions_provider)

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._seeded = False

    # -- source resolution ------------------------------------------------

    def _resolve_source(self, source: Any, dry_run: Optional[bool],
                        mt5_module: Any, seed_price: float):
        if source is not None:
            if callable(getattr(source, "poll_tick", None)) \
                    or hasattr(source, "poll_tick"):
                return source, bool(getattr(source, "stub", False))
            if callable(source):
                return _CallableSource(source), False
            if isinstance(source, Iterable):
                self._iter_source = iter(source)
                return _IterableSource(self._iter_source), True
            raise TypeError("source must expose poll_tick(), be callable, "
                            "or be an iterable of tick dicts")
        # Market-data selection is explicit and independent of order gates.
        # Merely setting GOLDQUANT_LIVE never changes the default source.
        want_live = dry_run is False
        module = mt5_module if mt5_module is not None else _mt5
        if want_live and module is not None:
            try:
                return MT5TickSource(self.symbol, module, self.point), False
            except Exception:
                pass  # fall through to the safe synthetic source
        return SyntheticTickSource(self.symbol, seed_price=seed_price), True

    # -- callback registration ---------------------------------------------

    def add_tick_callback(self, fn: Callable) -> Callable:
        """Register ``fn(tick)``; may be sync or ``async def``."""
        self._tick_callbacks.append(fn)
        return fn

    def add_bar_callback(self, fn: Callable) -> Callable:
        """Register ``fn(bar)`` for every CLOSED bar; sync or async."""
        self._bar_callbacks.append(fn)
        return fn

    def add_frame_callback(self, fn: Callable) -> Callable:
        """Register ``fn(df)`` receiving the full bars DataFrame on
        every closed bar — the exact input AutoTrader consumes."""
        self._frame_callbacks.append(fn)
        return fn

    # Aliases matching common naming in websocket/scheduler code.
    on_tick = add_tick_callback
    on_bar = add_bar_callback
    subscribe_ticks = add_tick_callback
    subscribe_bars = add_bar_callback

    def remove_callback(self, fn: Callable) -> bool:
        removed = False
        for lst in (self._tick_callbacks, self._bar_callbacks,
                    self._frame_callbacks):
            if fn in lst:
                lst.remove(fn)
                removed = True
        return removed

    # -- AutoTrader wiring ---------------------------------------------------

    def attach_auto_trader(self, auto_trader: Any,
                           positions_provider: Optional[Callable] = None
                           ) -> None:
        """Feed this stream into an AutoTrader automatically.

        On every closed bar: ``auto_trader.on_closed_bar(bars_df)``.
        On every tick: ``auto_trader.manage_positions(tick, positions)``
        — only when ``positions_provider`` (a zero-arg callable returning
        the current open positions list) is set, or the trader exposes
        ``_current_open_positions``; otherwise tick management is left to
        the caller's own loop.
        """
        self.auto_trader = auto_trader
        if positions_provider is not None:
            self.positions_provider = positions_provider

    def detach_auto_trader(self) -> None:
        self.auto_trader = None
        self.positions_provider = None

    def _current_positions(self) -> Optional[List[dict]]:
        if self.positions_provider is not None:
            try:
                return list(self.positions_provider() or [])
            except Exception as exc:
                self.errors.append({"where": "positions_provider",
                                    "error": str(exc)})
                return None
        getter = getattr(self.auto_trader, "_current_open_positions", None)
        if callable(getter):
            try:
                return list(getter() or [])
            except Exception:
                return None
        return None

    # -- history -------------------------------------------------------------

    def seed_history(self, bars: Optional[Iterable[dict]] = None) -> int:
        """Seed retained history from explicit bars or the source.

        Returns the number of bars seeded. Seeded bars are CLOSED bars;
        the builder is primed so the next live tick starts a fresh bar.
        """
        if bars is None:
            bars = []
            fetcher = getattr(self.source, "fetch_history", None)
            if callable(fetcher):
                try:
                    bars = fetcher(self.history_bars, self.timeframe) or []
                except Exception as exc:
                    self.errors.append({"where": "fetch_history",
                                        "error": str(exc)})
                    bars = []
            if not bars:
                generator = getattr(self.source, "generate_history", None)
                if callable(generator):
                    try:
                        bars = generator(self.history_bars,
                                         self.timeframe) or []
                    except Exception as exc:
                        self.errors.append({"where": "generate_history",
                                            "error": str(exc)})
                        bars = []
        count = 0
        for raw in bars or []:
            bar = self._normalise_bar(raw)
            if bar is None:
                continue
            if self._last_bar_time is not None \
                    and bar["time"] <= self._last_bar_time:
                continue
            bar["closed"] = True
            self._bars.append(bar)
            self._last_bar_time = bar["time"]
            count += 1
        if self._bars:
            self.builder.seed(self._bars[-1])
            self.bars_closed += count
        self._seeded = True
        return count

    def _normalise_bar(self, raw: Any) -> Optional[dict]:
        try:
            if isinstance(raw, dict):
                get = raw.get
            else:
                get = lambda k, d=None: _field(raw, k, d)  # noqa: E731
            when = _to_utc_datetime(get("time"))
            return {
                "symbol": str(get("symbol", None) or self.symbol),
                "timeframe": canonical_timeframe(
                    get("timeframe", None) or self.timeframe),
                "time": when,
                "timestamp": when.timestamp(),
                "open": float(get("open")),
                "high": float(get("high")),
                "low": float(get("low")),
                "close": float(get("close")),
                "volume": float(get("volume", 0.0) or 0.0),
                "ticks": int(get("ticks", 0) or 0),
                "closed": True,
                "stub": bool(get("stub", self.is_stub)),
            }
        except (TypeError, ValueError, KeyError):
            return None

    # -- state accessors -----------------------------------------------------

    @property
    def running(self) -> bool:
        return self._running

    @property
    def current_bar(self) -> Optional[dict]:
        return self.builder.current

    def get_bars(self) -> List[dict]:
        """Retained CLOSED bars as a list of bar dicts (oldest first)."""
        return [dict(b) for b in self._bars]

    def get_bars_df(self) -> Any:
        """Retained CLOSED bars as a DataFrame with exactly the columns
        ``time, open, high, low, close, volume`` (shared contract)."""
        return bars_to_dataframe(self._bars)

    # Backwards-friendly aliases.
    bars_df = get_bars_df
    history_df = get_bars_df

    def status(self) -> dict:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "dry_run": bool(self.dry_run),
            "stub": bool(self.is_stub),
            "mt5_available": MT5_AVAILABLE,
            "source": type(self.source).__name__,
            "running": self._running,
            "ticks_seen": self.ticks_seen,
            "bars_closed": self.bars_closed,
            "bars_retained": len(self._bars),
            "last_tick_time": (self.latest_tick["time"].isoformat()
                               if self.latest_tick else None),
            "last_bar_time": (self._last_bar_time.isoformat()
                              if self._last_bar_time else None),
            "errors": len(self.errors),
        }

    # -- core ingestion ------------------------------------------------------

    def update_tick(self, raw_tick: Any) -> Optional[dict]:
        """Feed one tick (any accepted raw shape) WITHOUT polling.

        Dispatches tick callbacks / AutoTrader tick management, updates
        the bar builder, and — when the tick closes a bar — records the
        bar, dispatches bar/frame callbacks and AutoTrader bar handling.
        Returns the closed bar dict, or ``None`` if no bar closed.
        This is the deterministic entry point used by replays and tests.
        """
        tick = raw_tick if isinstance(raw_tick, dict) \
            and "spread_points" in raw_tick else normalize_tick(
                raw_tick, symbol=self.symbol, point=self.point,
                stub=self.is_stub)
        self.latest_tick = tick
        self.ticks_seen += 1
        self._dispatch_sync(self._tick_callbacks, tick)
        self._manage_positions_sync(tick)
        self._fan_out({"type": "tick", "data": tick})
        closed = self.builder.update(tick)
        if closed is not None:
            self._record_bar(closed)
        return closed

    # Alias: several callers naturally say feed/process.
    feed_tick = update_tick
    process_tick = update_tick

    def _record_bar(self, bar: dict) -> None:
        bar.setdefault("symbol", self.symbol)
        bar.setdefault("timeframe", self.timeframe)
        if self._last_bar_time is not None \
                and bar["time"] <= self._last_bar_time:
            return  # duplicate / out-of-order bar from a rates poll
        self._bars.append(bar)
        self._last_bar_time = bar["time"]
        self.bars_closed += 1
        self._dispatch_sync(self._bar_callbacks, bar)
        self._fan_out({"type": "bar", "data": bar})
        self._handle_bar_for_trader(bar)

    def _handle_bar_for_trader(self, bar: dict) -> None:
        df = None
        if self._frame_callbacks or self.auto_trader is not None:
            try:
                df = self.get_bars_df()
            except Exception as exc:  # pragma: no cover
                self.errors.append({"where": "get_bars_df",
                                    "error": str(exc)})
        if df is not None and self._frame_callbacks:
            self._dispatch_sync(self._frame_callbacks, df)
        if df is not None and self.auto_trader is not None:
            try:
                actions = self.auto_trader.on_closed_bar(df)
                self.last_actions = list(actions or [])
            except Exception as exc:
                self.errors.append({"where": "auto_trader.on_closed_bar",
                                    "error": str(exc)})

    def _manage_positions_sync(self, tick: dict) -> None:
        if self.auto_trader is None:
            return
        manage = getattr(self.auto_trader, "manage_positions", None)
        if not callable(manage):
            return
        positions = self._current_positions()
        if positions is None:
            return
        try:
            manage(tick, positions)
        except Exception as exc:
            self.errors.append({"where": "auto_trader.manage_positions",
                                "error": str(exc)})

    # -- dispatch helpers ------------------------------------------------------

    def _dispatch_sync(self, callbacks: List[Callable], payload: Any) -> None:
        for fn in list(callbacks):
            try:
                result = fn(payload)
                if inspect.isawaitable(result):
                    self._run_awaitable(result)
            except Exception as exc:
                self.errors.append({"where": getattr(fn, "__name__", "cb"),
                                    "error": str(exc)})

    @staticmethod
    def _run_awaitable(awaitable: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            loop.create_task(awaitable)
        else:
            asyncio.run(_await_it(awaitable))

    async def _dispatch_async(self, callbacks: List[Callable],
                              payload: Any) -> None:
        for fn in list(callbacks):
            try:
                result = fn(payload)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                self.errors.append({"where": getattr(fn, "__name__", "cb"),
                                    "error": str(exc)})

    def _fan_out(self, event: dict) -> None:
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # Slow consumer: drop its oldest event, never block the feed.
                try:
                    queue.get_nowait()
                    queue.put_nowait(event)
                except Exception:
                    pass
            except Exception:
                pass

    def create_subscription(self, maxsize: int = 1000) -> "asyncio.Queue":
        """Fan-out channel for WebSocket handlers: an ``asyncio.Queue``
        receiving ``{"type": "tick"|"bar", "data": ...}`` events."""
        queue: "asyncio.Queue" = asyncio.Queue(maxsize=maxsize)
        self._subscribers.append(queue)
        return queue

    def drop_subscription(self, queue: "asyncio.Queue") -> None:
        if queue in self._subscribers:
            self._subscribers.remove(queue)

    # -- polling ---------------------------------------------------------------

    def poll_once(self) -> dict:
        """Poll the source once.

        Returns ``{"tick": tick|None, "bar": closed_bar|None}``. A
        source may additionally offer freshly closed bars via
        ``poll_closed_bars()`` (the MT5 rates path); those are ingested
        and the newest one is reported as ``bar``.
        """
        tick: Optional[dict] = None
        bar: Optional[dict] = None
        poller = getattr(self.source, "poll_tick", None)
        if callable(poller):
            try:
                raw = poller()
            except Exception as exc:
                self.errors.append({"where": "poll_tick",
                                    "error": str(exc)})
                raw = None
            if raw is not None:
                bar = self.update_tick(raw)
                tick = self.latest_tick
        bar_poller = getattr(self.source, "poll_closed_bars", None)
        if callable(bar_poller):
            try:
                for raw_bar in bar_poller(self._last_bar_time) or []:
                    normalised = self._normalise_bar(raw_bar)
                    if normalised is not None:
                        before = self.bars_closed
                        self._record_bar(normalised)
                        if self.bars_closed > before:
                            bar = normalised
            except Exception as exc:
                self.errors.append({"where": "poll_closed_bars",
                                    "error": str(exc)})
        return {"tick": tick, "bar": bar}

    # -- async generators --------------------------------------------------------

    async def stream_ticks(self) -> AsyncIterator[dict]:
        """Yield tick dicts forever (until cancelled / source exhausted)."""
        if not self._seeded:
            self.seed_history()
        while True:
            result = self.poll_once()
            if result["tick"] is not None:
                yield result["tick"]
            elif self._source_exhausted():
                return
            # Always await (even sleep(0)) so a zero poll interval
            # cannot starve the event loop.
            await asyncio.sleep(self.poll_interval)

    async def stream_bars(self) -> AsyncIterator[dict]:
        """Yield CLOSED bar dicts forever (until cancelled / exhausted).

        Only bars closed after the stream starts are yielded (seeded
        history is available synchronously via get_bars()/get_bars_df()).
        """
        if not self._seeded:
            self.seed_history()
        last_time = self._last_bar_time
        while True:
            self.poll_once()
            for bar in list(self._bars):
                if last_time is None or bar["time"] > last_time:
                    last_time = bar["time"]
                    yield dict(bar)
            if self._source_exhausted():
                return
            # Always await (even sleep(0)) so a zero poll interval
            # cannot starve the event loop.
            await asyncio.sleep(self.poll_interval)

    async def stream_frames(self) -> AsyncIterator[Any]:
        """Yield the full bars DataFrame after every closed bar — the
        exact object ``AutoTrader.on_closed_bar`` consumes."""
        async for _bar in self.stream_bars():
            yield self.get_bars_df()

    async def stream_events(self) -> AsyncIterator[dict]:
        """Yield JSON-ready envelopes ``{"type": "tick"|"bar", "data":
        {...}}`` — drop straight into a WebSocket send loop."""
        queue = self.create_subscription()
        task = asyncio.ensure_future(self._pump())
        pending = None
        try:
            while not task.done() or not queue.empty():
                # Race source completion against the next event. A finite
                # replay must not wait forever on an empty subscription.
                if queue.empty():
                    pending = asyncio.create_task(queue.get())
                    done, _ = await asyncio.wait((pending, task),
                                                return_when=asyncio.FIRST_COMPLETED)
                    if pending not in done:
                        pending.cancel()
                        with suppress(asyncio.CancelledError):
                            await pending
                        pending = None
                        continue
                    event = pending.result()
                    pending = None
                else:
                    event = queue.get_nowait()
                if event["type"] == "tick":
                    yield tick_payload(event["data"])
                else:
                    yield bar_payload(event["data"])
            await task  # propagate source failures to the consumer
        finally:
            self.drop_subscription(queue)
            if pending is not None:
                pending.cancel()
                with suppress(asyncio.CancelledError):
                    await pending
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    def _source_exhausted(self) -> bool:
        return bool(getattr(self.source, "exhausted", False))

    async def _pump(self) -> None:
        """Background poll loop feeding subscriptions (used by
        stream_events); stops when cancelled."""
        if not self._seeded:
            self.seed_history()
        while True:
            self.poll_once()
            if self._source_exhausted():
                return
            # Always await (even sleep(0)) so a zero poll interval
            # cannot starve the event loop.
            await asyncio.sleep(self.poll_interval)

    # -- run loops -----------------------------------------------------------------

    async def run(self, max_bars: Optional[int] = None,
                  duration_seconds: Optional[float] = None) -> None:
        """Async main loop: poll -> callbacks -> AutoTrader, until
        stopped, the source is exhausted, or a limit is reached."""
        if not self._seeded:
            self.seed_history()
        self._running = True
        started = _time.monotonic()
        start_bars = self.bars_closed
        try:
            while not self._stop_event.is_set():
                self.poll_once()
                if max_bars is not None \
                        and self.bars_closed - start_bars >= max_bars:
                    break
                if duration_seconds is not None \
                        and _time.monotonic() - started >= duration_seconds:
                    break
                if self._source_exhausted():
                    break
                await asyncio.sleep(self.poll_interval)
        finally:
            self._running = False

    def run_sync(self, max_ticks: Optional[int] = None,
                 max_bars: Optional[int] = None,
                 duration_seconds: Optional[float] = None) -> dict:
        """Blocking sync loop (gateway threads / scripts / tests).

        Returns the final :meth:`status` dict."""
        if not self._seeded:
            self.seed_history()
        self._running = True
        self._stop_event.clear()
        started = _time.monotonic()
        start_ticks, start_bars = self.ticks_seen, self.bars_closed
        try:
            while not self._stop_event.is_set():
                self.poll_once()
                if max_ticks is not None \
                        and self.ticks_seen - start_ticks >= max_ticks:
                    break
                if max_bars is not None \
                        and self.bars_closed - start_bars >= max_bars:
                    break
                if duration_seconds is not None \
                        and _time.monotonic() - started >= duration_seconds:
                    break
                if self._source_exhausted():
                    break
                if self.poll_interval:
                    _time.sleep(self.poll_interval)
        finally:
            self._running = False
        return self.status()

    # -- background thread -----------------------------------------------------------

    def start_background(self) -> threading.Thread:
        """Run :meth:`run_sync` on a daemon thread; returns the thread."""
        if self._thread is not None and self._thread.is_alive():
            return self._thread
        self._stop_event.clear()
        self._thread = threading.Thread(target=self.run_sync,
                                        name=f"tick-streamer-{self.symbol}",
                                        daemon=True)
        self._thread.start()
        return self._thread

    # Alias used by gateway bootstrap code.
    start = start_background

    def stop(self, timeout: float = 5.0) -> None:
        """Signal the loops to stop and join the background thread."""
        self._stop_event.set()
        self._running = False
        thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

    def flush(self) -> Optional[dict]:
        """Force-close the forming bar (end of replay / shutdown)."""
        closed = self.builder.flush()
        if closed is not None:
            self._record_bar(closed)
        return closed

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return (f"TickStreamer(symbol={self.symbol!r}, "
                f"timeframe={self.timeframe!r}, dry_run={self.dry_run}, "
                f"source={type(self.source).__name__}, "
                f"ticks={self.ticks_seen}, bars={self.bars_closed})")


# ---------------------------------------------------------------------------
# Small source adapters
# ---------------------------------------------------------------------------

async def _await_it(awaitable: Any) -> None:
    await awaitable


class _CallableSource:
    """Adapts a zero-arg callable returning tick dicts / None."""

    stub = False

    def __init__(self, fn: Callable):
        self._fn = fn
        self.exhausted = False

    def poll_tick(self) -> Optional[dict]:
        try:
            return self._fn()
        except StopIteration:
            self.exhausted = True
            return None


class _IterableSource:
    """Adapts an iterable of tick dicts (replay / tests)."""

    stub = True

    def __init__(self, iterator: Iterable):
        self._iterator = iterator
        self.exhausted = False

    def poll_tick(self) -> Optional[dict]:
        try:
            return next(self._iterator)  # type: ignore[arg-type]
        except StopIteration:
            self.exhausted = True
            return None


def create_streamer(symbol: str = "XAUUSD", timeframe: str = "M5",
                    **kwargs: Any) -> TickStreamer:
    """Factory mirroring TickStreamer's signature (gateway bootstrap)."""
    return TickStreamer(symbol=symbol, timeframe=timeframe, **kwargs)


if __name__ == "__main__":  # bounded dry-run demo: synthetic data only
    demo = TickStreamer(timeframe="M1", poll_interval=0.0, dry_run=True,
                        source=SyntheticTickSource(
                            time_step_seconds=20.0, seed=7))
    seeded = demo.seed_history()
    print(f"[tick_streamer demo] seeded {seeded} synthetic bars "
          f"(DRY_RUN, stub data — not real market data)")
    demo.run_sync(max_bars=3)
    frame = demo.get_bars_df()
    print(frame.tail(5).to_string(index=False))
    print(demo.status())
