"""Closed-bar feeds for historical replay and a guarded gateway seam.

The replay feed reads the same six-column layout used by ``mt5-trader``
(``time,open,high,low,close,volume``).  Each emission is a cumulative
DataFrame with exactly those columns, which is the shape consumed by the
project's strategies and by ``AiAutoLoop.on_closed_bar``.  The latest frame
also carries ``symbol``, ``timeframe`` and ``closed`` in ``DataFrame.attrs``.

``BarFeed.subscribe`` is deliberately small: a subscriber receives one
DataFrame per closed bar.  A sink can additionally be injected for the
automatic loop.  A sink may be a callable, an object exposing
``on_closed_bar(symbol, df[, tick])``, or a one-argument callable accepting
the DataFrame.  Callback failures are recorded in status and do not silently
turn a replay into a successful live feed.

The gateway adapter below is an interface seam only.  It does not open a
socket, import a websocket package, or claim that a gateway is connected.
Callers may inject a websocket-like object later (``receive_json`` or
``recv``) and subscribe to its decoded ticks.  Until then ``wired`` remains
false and ``receive_once`` raises a clear ``RuntimeError``.
"""

from __future__ import annotations

import inspect
import math
import threading
from datetime import datetime, timezone
from numbers import Real
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

try:  # pandas is a project dependency, but importing this module stays safe
    import pandas as pd
except Exception:  # pragma: no cover - allows guarded import diagnostics
    pd = None  # type: ignore[assignment]

__all__ = [
    "PANDAS_AVAILABLE",
    "TIMEFRAME_SECONDS",
    "timeframe_seconds",
    "load_bars_csv",
    "BarFeed",
    "ReplayBarFeed",
    "HistoricalBarFeed",
    "CSVBarFeed",
    "GatewayTickAdapter",
    "GatewayFeedAdapter",
    "WebSocketTickAdapter",
]

PANDAS_AVAILABLE = pd is not None

TIMEFRAME_SECONDS: Dict[str, int] = {
    "M1": 60,
    "M2": 120,
    "M3": 180,
    "M5": 300,
    "M10": 600,
    "M15": 900,
    "M30": 1800,
    "H1": 3600,
    "H4": 14400,
    "D1": 86400,
    "W1": 604800,
}


def _canonical_timeframe(value: Any) -> str:
    raw = str(value or "M5").strip()
    upper = raw.upper()
    aliases = {
        "1MIN": "M1", "1M": "M1", "5MIN": "M5", "5M": "M5",
        "15MIN": "M15", "15M": "M15", "30MIN": "M30", "30M": "M30",
        "1H": "H1", "60MIN": "H1", "4H": "H4", "1D": "D1",
        "1W": "W1",
    }
    return aliases.get(upper, upper)


def timeframe_seconds(value: Any) -> int:
    """Return the interval in seconds, with a conservative M5 fallback."""
    tf = _canonical_timeframe(value)
    if tf in TIMEFRAME_SECONDS:
        return TIMEFRAME_SECONDS[tf]
    # Accept uncommon MT5-style values such as M2/H2 without maintaining a
    # large registry.  Unknown names still get a useful short interval for
    # replay timing; the timeframe label itself is preserved on the feed.
    try:
        if tf.startswith("M"):
            return max(1, int(tf[1:]) * 60)
        if tf.startswith("H"):
            return max(1, int(tf[1:]) * 3600)
        if tf.startswith("D"):
            return max(1, int(tf[1:]) * 86400)
    except (TypeError, ValueError):
        pass
    return TIMEFRAME_SECONDS["M5"]


def _numeric(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    return number


def _timestamp_seconds(value: Any) -> Optional[float]:
    """Best-effort timestamp conversion used only for replay pacing."""
    if value is None:
        return None
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return moment.timestamp()
    if isinstance(value, Real) and not isinstance(value, bool):
        number = float(value)
        if not math.isfinite(number):
            return None
        return number / 1000.0 if abs(number) > 1e12 else number
    if pd is not None:
        try:
            parsed = pd.to_datetime(value, utc=True, errors="coerce")
            if not pd.isna(parsed):
                return parsed.timestamp()
        except Exception:
            return None
    return None


def load_bars_csv(csv_path: str) -> Any:
    """Read and validate a historical CSV into the project OHLCV shape."""
    if pd is None:  # pragma: no cover - guarded import path
        raise RuntimeError("pandas is required for CSV bar replay")
    path = Path(str(csv_path)).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"CSV bar source does not exist: {path}")
    frame = pd.read_csv(path)
    frame.columns = [str(column).strip().lower() for column in frame.columns]
    required = ["time", "open", "high", "low", "close", "volume"]
    missing = [column for column in required if column not in frame.columns]
    if missing:
        raise ValueError("CSV missing required columns: " + ", ".join(missing))
    frame = frame[required].copy()
    for column in ("open", "high", "low", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=["time", "open", "high", "low", "close"])
    if frame.empty:
        raise ValueError("CSV contains no valid OHLC bars")
    # Keep source time values intact.  Project code accepts strings, UTC
    # datetimes, and epoch values; preserving them also avoids surprising
    # precision changes in a replay.
    return frame[required].reset_index(drop=True)


def _positional_capacity(fn: Callable[..., Any]) -> Optional[int]:
    """Return positional capacity, or None when signature inspection fails."""
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return None
    positional = [
        parameter for parameter in signature.parameters.values()
        if parameter.kind in (parameter.POSITIONAL_ONLY,
                              parameter.POSITIONAL_OR_KEYWORD)
    ]
    if any(parameter.kind == parameter.VAR_POSITIONAL
           for parameter in signature.parameters.values()):
        return 99
    return len(positional)


def _call_subscriber(callback: Callable[..., Any], symbol: str,
                     timeframe: str, frame: Any) -> Any:
    capacity = _positional_capacity(callback)
    if capacity is not None and capacity >= 3:
        return callback(symbol, timeframe, frame)
    if capacity is not None and capacity >= 2:
        return callback(symbol, frame)
    return callback(frame)


def _call_sink(sink: Any, symbol: str, timeframe: str, frame: Any) -> Any:
    method = getattr(sink, "on_closed_bar", None)
    callback = method if callable(method) else sink
    if not callable(callback):
        raise TypeError("sink must be callable or expose on_closed_bar")
    capacity = _positional_capacity(callback)
    if capacity is not None and capacity >= 3:
        return callback(symbol, frame, None)
    if capacity is not None and capacity >= 2:
        return callback(symbol, frame)
    return callback(frame)


class BarFeed:
    """Replay closed bars and fan them out to subscribers and an optional sink."""

    def __init__(self, symbol: str = "XAUUSD", timeframe: str = "M5",
                 speed: float = 1.0, sink: Any = None) -> None:
        self.symbol = str(symbol or "XAUUSD").strip().upper()
        self.timeframe = _canonical_timeframe(timeframe)
        self.speed = self._validate_speed(speed)
        self._sink = sink
        self._subscribers: List[Callable[..., Any]] = []
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._status: Dict[str, Any] = {
            "running": False,
            "finished": False,
            "source": None,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "speed": self.speed,
            "rows": 0,
            "emitted": 0,
            "last_time": None,
            "error": None,
            "callback_errors": 0,
            "wired": bool(sink),
        }

    @staticmethod
    def _validate_speed(value: Any) -> float:
        try:
            speed = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("speed must be a non-negative number") from exc
        if not math.isfinite(speed) or speed < 0:
            raise ValueError("speed must be a non-negative number")
        return speed

    @property
    def running(self) -> bool:
        with self._lock:
            return bool(self._status["running"])

    @property
    def sink(self) -> Any:
        return self._sink

    def set_sink(self, sink: Any) -> Any:
        """Inject or replace the closed-bar sink; ``None`` disconnects it."""
        if sink is not None and not callable(sink) and not callable(
                getattr(sink, "on_closed_bar", None)):
            raise TypeError("sink must be callable or expose on_closed_bar")
        with self._lock:
            self._sink = sink
            self._status["wired"] = bool(sink)
        return sink

    def subscribe(self, callback: Callable[..., Any]) -> Callable[..., Any]:
        """Register a callback and return it for convenient caller bookkeeping."""
        if not callable(callback):
            raise TypeError("subscriber must be callable")
        with self._lock:
            if callback not in self._subscribers:
                self._subscribers.append(callback)
        return callback

    add_subscriber = subscribe
    on_closed_bar = subscribe

    def unsubscribe(self, callback: Callable[..., Any]) -> bool:
        with self._lock:
            if callback not in self._subscribers:
                return False
            self._subscribers.remove(callback)
            return True

    remove_subscriber = unsubscribe

    def status(self) -> Dict[str, Any]:
        with self._lock:
            result = dict(self._status)
            result["subscribers"] = len(self._subscribers)
            result["thread_alive"] = bool(self._thread and self._thread.is_alive())
            return result

    def replay(self, csv_path: str, *, symbol: Optional[str] = None,
               timeframe: Optional[str] = None, speed: Optional[float] = None,
               sink: Any = None, _preloaded: Any = None) -> Dict[str, Any]:
        """Synchronously replay ``csv_path`` and return the final status.

        ``speed=0`` disables sleeping.  Positive values divide the elapsed
        source interval (a speed of 2 is twice as fast).  Long weekend gaps
        are capped at one timeframe so a replay never waits for a market
        closure that is already represented by the next historical bar.
        """
        with self._lock:
            # ``start_replay`` marks the worker as running before spawning the
            # thread.  Its worker passes the already validated frame through
            # ``_preloaded``; only a second public synchronous replay should
            # be rejected here.
            if self._status["running"] and _preloaded is None:
                raise RuntimeError("bar replay is already running")
            if symbol is not None:
                self.symbol = str(symbol or "XAUUSD").strip().upper()
            if timeframe is not None:
                self.timeframe = _canonical_timeframe(timeframe)
            if speed is not None:
                self.speed = self._validate_speed(speed)
            if sink is not None:
                self.set_sink(sink)
            if _preloaded is None:
                self._stop_event.clear()
            self._status.update({
                "running": True, "finished": False,
                "source": str(Path(str(csv_path)).expanduser()),
                "symbol": self.symbol, "timeframe": self.timeframe,
                "speed": self.speed, "rows": 0, "emitted": 0,
                "last_time": None, "error": None, "callback_errors": 0,
                "wired": bool(self._sink),
            })
        try:
            frame = _preloaded if _preloaded is not None else load_bars_csv(csv_path)
            with self._lock:
                self._status["rows"] = int(len(frame))
            previous_time: Optional[float] = None
            interval = float(timeframe_seconds(self.timeframe))
            for index in range(len(frame)):
                if self._stop_event.is_set():
                    break
                current = frame.iloc[: index + 1].copy()
                raw_time = current["time"].iloc[-1]
                current_time = _timestamp_seconds(raw_time)
                if self.speed > 0 and previous_time is not None \
                        and current_time is not None:
                    delta = max(0.0, current_time - previous_time)
                    if self._stop_event.wait(min(delta, interval) / self.speed):
                        break
                current.attrs.update({
                    "symbol": self.symbol,
                    "timeframe": self.timeframe,
                    "closed": True,
                })
                self._emit(current)
                with self._lock:
                    self._status["emitted"] = index + 1
                    self._status["last_time"] = str(raw_time)
                previous_time = current_time
            return self.status()
        except Exception as exc:
            with self._lock:
                self._status["error"] = str(exc)
            return self.status()
        finally:
            with self._lock:
                self._status["running"] = False
                self._status["finished"] = True

    def _emit(self, frame: Any) -> None:
        with self._lock:
            subscribers = list(self._subscribers)
            sink = self._sink
            symbol = self.symbol
            timeframe = self.timeframe
        for callback in subscribers:
            try:
                _call_subscriber(callback, symbol, timeframe, frame.copy())
            except Exception:
                with self._lock:
                    self._status["callback_errors"] += 1
        if sink is not None:
            try:
                _call_sink(sink, symbol, timeframe, frame.copy())
            except Exception as exc:
                with self._lock:
                    self._status["callback_errors"] += 1
                    self._status["error"] = f"sink callback failed: {exc}"

    def start_replay(self, csv_path: str, *, symbol: Optional[str] = None,
                     timeframe: Optional[str] = None,
                     speed: Optional[float] = None) -> Dict[str, Any]:
        """Validate a CSV and start replay in a daemon thread."""
        if self.running:
            raise RuntimeError("bar replay is already running")
        # Validate before returning a successful API response.  The worker
        # reloads the file so callers can still use the synchronous method.
        frame = load_bars_csv(csv_path)
        with self._lock:
            if symbol is not None:
                self.symbol = str(symbol or "XAUUSD").strip().upper()
            if timeframe is not None:
                self.timeframe = _canonical_timeframe(timeframe)
            if speed is not None:
                self.speed = self._validate_speed(speed)
            self._stop_event.clear()
            self._status.update({
                "running": True, "finished": False,
                "source": str(Path(str(csv_path)).expanduser()),
                "symbol": self.symbol, "timeframe": self.timeframe,
                "speed": self.speed, "rows": int(len(frame)), "emitted": 0,
                "last_time": None, "error": None, "callback_errors": 0,
                "wired": bool(self._sink),
            })
        thread = threading.Thread(
            target=self._thread_replay,
            args=(str(csv_path), frame),
            name="goldquant-bar-replay",
            daemon=True,
        )
        with self._lock:
            self._thread = thread
        thread.start()
        return self.status()

    start = start_replay
    replay_csv = replay

    def _thread_replay(self, csv_path: str, frame: Any) -> None:
        try:
            # replay() performs the lifecycle transition itself; the worker
            # already owns the validated frame to avoid a second CSV parse.
            self.replay(csv_path, _preloaded=frame)
        except Exception as exc:  # defensive: status must remain honest
            with self._lock:
                self._status["error"] = str(exc)
                self._status["running"] = False
                self._status["finished"] = True

    def stop(self, timeout: float = 2.0) -> Dict[str, Any]:
        """Request a stop and wait briefly for the worker to exit."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(max(0.0, float(timeout)))
        return self.status()

    stop_replay = stop

    def wait(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Wait for an asynchronous replay and return its current status."""
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        return self.status()


ReplayBarFeed = BarFeed
HistoricalBarFeed = BarFeed
CSVBarFeed = BarFeed


class GatewayTickAdapter:
    """Guarded adapter seam for a future gateway WebSocket tick stream.

    This class is intentionally transport-neutral.  Inject a websocket-like
    object with an async ``receive_json`` or ``recv`` method when the gateway
    is available; no socket is opened by this project module.  ``push_tick``
    is useful for gateway tests and for a future bridge that already decoded
    a message.
    """

    def __init__(self, websocket: Any = None,
                 on_tick: Optional[Callable[[Any], Any]] = None) -> None:
        self.websocket = websocket
        self._subscribers: List[Callable[[Any], Any]] = []
        if on_tick is not None:
            self.subscribe(on_tick)

    @property
    def wired(self) -> bool:
        return self.websocket is not None

    def status(self) -> Dict[str, Any]:
        return {
            "wired": self.wired,
            "stub": True,
            "subscribers": len(self._subscribers),
            "reason": None if self.wired else "gateway websocket not injected",
        }

    def subscribe(self, callback: Callable[[Any], Any]) -> Callable[[Any], Any]:
        if not callable(callback):
            raise TypeError("tick subscriber must be callable")
        if callback not in self._subscribers:
            self._subscribers.append(callback)
        return callback

    on_tick = subscribe

    def attach(self, websocket: Any) -> Any:
        """Attach an already-created websocket-like transport."""
        self.websocket = websocket
        return websocket

    connect = attach

    def close(self) -> None:
        """Detach the transport; this stub never owns a socket lifecycle."""
        self.websocket = None

    def push_tick(self, tick: Any) -> Any:
        """Dispatch an already-decoded tick to subscribers."""
        for callback in list(self._subscribers):
            callback(tick)
        return tick

    async def receive_once(self) -> Any:
        """Receive one decoded tick from an injected websocket-like object."""
        if self.websocket is None:
            raise RuntimeError(
                "gateway websocket adapter is a guarded stub; inject a websocket"
            )
        receiver = getattr(self.websocket, "receive_json", None)
        if receiver is None:
            receiver = getattr(self.websocket, "recv", None)
        if not callable(receiver):
            raise RuntimeError(
                "injected gateway websocket has no receive_json or recv method"
            )
        result = receiver()
        if inspect.isawaitable(result):
            result = await result
        return self.push_tick(result)

    async def stream(self):
        """Yield decoded ticks until the injected transport raises/stops."""
        while self.wired:
            yield await self.receive_once()


WebSocketTickAdapter = GatewayTickAdapter
GatewayFeedAdapter = GatewayTickAdapter

