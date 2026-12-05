"""Base strategy for gold-quant-app.

Contract (shared by every strategy in this project):
- Bars DataFrame columns: time, open, high, low, close, volume.
- BaseStrategy.__init__(magic_number: int, symbol='XAUUSD', params: dict = None)
- generate_signals(df) returns a COPY of df with added columns:
    signal   : int, 1 = long, -1 = short, 0 = no signal
    sl_price : float, hard stop-loss price (NaN when signal == 0)
    tp_price : float, take-profit price (NaN when signal == 0)
- on_tick(tick: dict, open_positions: list) -> list of stop-modify actions.
  Each action is a dict like:
    {"action": "modify_sl", "magic": <int>, "ticket": <int|None>,
     "position_id": <int|None>, "new_sl": float, "new_tp": float|None,
     "reason": str}
  The base implementation returns [] (no trailing behaviour); subclasses
  (e.g. ATR trailing) override it.

Safety: this module never places orders and never imports anything from
~/workspace/mt5-trader. It only computes signals / stop-modify intents;
RiskManager + the executor decide whether anything is sent.
"""
from __future__ import annotations

import datetime as _dt
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

__all__ = ["BaseStrategy", "atr", "ema", "in_session", "session_mask"]


# ---------------------------------------------------------------------------
# Indicator / session helpers (also re-exported as BaseStrategy staticmethods)
# ---------------------------------------------------------------------------

def ema(series: pd.Series, period: int) -> pd.Series:
    """Exponential moving average series (adjust=False, min_periods=period)."""
    if period is None or int(period) < 1:
        raise ValueError("ema period must be >= 1")
    return series.astype(float).ewm(span=int(period), adjust=False,
                                    min_periods=int(period)).mean()


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average True Range series aligned with df.index.

    True range = max(high-low, |high-prev_close|, |low-prev_close|).
    Smoothed with Wilder-style EMA (alpha = 1/period).
    """
    if period is None or int(period) < 1:
        raise ValueError("atr period must be >= 1")
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    prev_close = close.shift(1)
    tr = pd.concat(
        [(high - low), (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / int(period), adjust=False,
                  min_periods=int(period)).mean()


def _bar_hour(ts: Any) -> Optional[int]:
    """Extract hour-of-day from a bar timestamp (int/float/str/datetime)."""
    if ts is None:
        return None
    if isinstance(ts, (pd.Timestamp, _dt.datetime)):
        return int(ts.hour)
    if isinstance(ts, _dt.time):
        return int(ts.hour)
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        # Heuristic: epoch seconds/millis, or HHMM / HH.MM style numbers.
        v = float(ts)
        if v > 1e12:  # epoch millis
            return int(pd.Timestamp(v, unit="ms").hour)
        if v > 1e9:  # epoch seconds
            return int(pd.Timestamp(v, unit="s").hour)
        if 0 <= v < 24:
            return int(v)
        if 0 <= v < 2400:  # HHMM
            return int(v // 100)
        return None
    try:
        parsed = pd.to_datetime(ts, errors="coerce")
        if pd.isna(parsed):
            return None
        return int(parsed.hour)
    except Exception:
        return None


def session_mask(df: pd.DataFrame, start_hour: int, end_hour: int,
                 time_col: str = "time") -> pd.Series:
    """Boolean mask: True where the bar time is inside [start_hour, end_hour).

    Handles overnight sessions (start_hour > end_hour, e.g. 22 -> 6).
    If timestamps cannot be parsed, all rows are False.
    """
    start_hour = int(start_hour) % 24
    end_hour = int(end_hour) % 24
    if time_col in df.columns:
        hours = df[time_col].map(_bar_hour)
    elif isinstance(df.index, pd.DatetimeIndex):
        hours = pd.Series(df.index.hour, index=df.index)
    else:
        hours = pd.Series([None] * len(df), index=df.index)
    if start_hour == end_hour:
        mask = hours.notna()
    elif start_hour < end_hour:
        mask = (hours >= start_hour) & (hours < end_hour)
    else:  # overnight wrap
        mask = (hours >= start_hour) | (hours < end_hour)
    return mask.fillna(False).astype(bool)


def in_session(ts: Any, start_hour: int, end_hour: int) -> bool:
    """Single-timestamp version of session_mask."""
    h = _bar_hour(ts)
    if h is None:
        return False
    start_hour = int(start_hour) % 24
    end_hour = int(end_hour) % 24
    if start_hour == end_hour:
        return True
    if start_hour < end_hour:
        return start_hour <= h < end_hour
    return h >= start_hour or h < end_hour


# Named sessions (UTC hours, approximate exchange-session windows).
SESSIONS: Dict[str, tuple] = {
    "asia": (0, 9),
    "london": (7, 16),
    "new_york": (13, 22),
    "london_ny_overlap": (13, 16),
}


# ---------------------------------------------------------------------------
# Base strategy
# ---------------------------------------------------------------------------

class BaseStrategy:
    """Base class every strategy inherits from.

    Subclasses override generate_signals(); the default implementation
    returns a no-signal copy so the class is directly usable in tests.
    """

    name: str = "base"
    description: str = "Base strategy (no signals)."

    def __init__(self, magic_number: int, symbol: str = "XAUUSD",
                 params: Optional[dict] = None):
        self.magic_number = int(magic_number)
        self.magic = self.magic_number  # alias used across the codebase
        self.symbol = symbol or "XAUUSD"
        # Merge subclass defaults (if any) under caller-supplied params.
        merged: Dict[str, Any] = {}
        defaults = getattr(self, "default_params", None)
        if isinstance(defaults, dict):
            merged.update(defaults)
        if params:
            merged.update(params)
        self.params: Dict[str, Any] = merged

    # -- params -------------------------------------------------------------
    def get_param(self, key: str, default: Any = None) -> Any:
        return self.params.get(key, default)

    # -- indicator helpers (bound conveniences) ------------------------------
    @staticmethod
    def ema(series: pd.Series, period: int) -> pd.Series:
        return ema(series, period)

    @staticmethod
    def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
        return atr(df, period)

    @staticmethod
    def session_mask(df: pd.DataFrame, start_hour: int, end_hour: int,
                     time_col: str = "time") -> pd.Series:
        return session_mask(df, start_hour, end_hour, time_col=time_col)

    @staticmethod
    def in_session(ts: Any, start_hour: int, end_hour: int) -> bool:
        return in_session(ts, start_hour, end_hour)

    def filter_session(self, df: pd.DataFrame,
                       session: Optional[str] = None,
                       start_hour: Optional[int] = None,
                       end_hour: Optional[int] = None) -> pd.Series:
        """Session filter helper: boolean mask of bars inside a session.

        Usage: pass a named session ('london', 'new_york', 'asia',
        'london_ny_overlap') or explicit start_hour/end_hour (UTC).
        Falls back to params session_start_hour / session_end_hour.
        """
        if session is not None:
            if session not in SESSIONS:
                raise ValueError(f"unknown session: {session!r}")
            start_hour, end_hour = SESSIONS[session]
        if start_hour is None:
            start_hour = self.get_param("session_start_hour", 0)
        if end_hour is None:
            end_hour = self.get_param("session_end_hour", 24)
        return session_mask(df, int(start_hour), int(end_hour))

    # -- signal frame helpers -------------------------------------------------
    @staticmethod
    def empty_signals(df: pd.DataFrame) -> pd.DataFrame:
        """Return a COPY of df with signal=0 and NaN sl/tp columns."""
        out = df.copy()
        out["signal"] = 0
        out["sl_price"] = np.nan
        out["tp_price"] = np.nan
        return out

    @staticmethod
    def finalize_signals(out: pd.DataFrame) -> pd.DataFrame:
        """Normalize signal values and enforce the hard-stop invariant.

        Invalid directions are discarded instead of being coerced into a
        trade. Every surviving nonzero signal must have a finite, positive
        stop on the losing side of its bar close when that column is present.
        """
        out = out.copy()
        if "signal" not in out.columns:
            out["signal"] = 0
        raw_signal = pd.to_numeric(out["signal"], errors="coerce")
        valid_signal = raw_signal.isin((-1, 0, 1))
        out["signal"] = raw_signal.where(valid_signal, 0).fillna(0).astype(int)
        for col in ("sl_price", "tp_price"):
            if col not in out.columns:
                out[col] = np.nan
            out[col] = pd.to_numeric(out[col], errors="coerce")
        no_signal = out["signal"] == 0
        out.loc[no_signal, ["sl_price", "tp_price"]] = np.nan
        # Safety: a signal without a valid hard SL is not a tradeable signal.
        active = out["signal"] != 0
        sl = out["sl_price"]
        bad_sl = active & (~np.isfinite(sl) | (sl <= 0))
        if "close" in out.columns:
            close = pd.to_numeric(out["close"], errors="coerce")
            bad_entry = active & ~np.isfinite(close)
            wrong_side = (((out["signal"] == 1) & (sl >= close))
                          | ((out["signal"] == -1) & (sl <= close)))
            bad_sl = bad_sl | bad_entry | wrong_side
        if bad_sl.any():
            out.loc[bad_sl, "signal"] = 0
            out.loc[bad_sl, ["sl_price", "tp_price"]] = np.nan
        return out

    @staticmethod
    def sl_tp_from_atr(close: float, atr_value: float, direction: int,
                       sl_mult: float = 1.5, tp_mult: float = 3.0):
        """(sl_price, tp_price) from price + ATR multiples for a direction."""
        if direction == 0 or atr_value is None or not np.isfinite(atr_value) \
                or atr_value <= 0:
            return (np.nan, np.nan)
        if direction > 0:
            return (close - sl_mult * atr_value, close + tp_mult * atr_value)
        return (close + sl_mult * atr_value, close - tp_mult * atr_value)

    # -- core API ---------------------------------------------------------------
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """Return a COPY of df with signal / sl_price / tp_price columns.

        Base implementation: no signals. Subclasses override this.
        """
        if df is None or len(df) == 0:
            out = df.copy() if df is not None else pd.DataFrame(
                columns=["time", "open", "high", "low", "close", "volume"])
            out["signal"] = pd.Series(dtype=int)
            out["sl_price"] = pd.Series(dtype=float)
            out["tp_price"] = pd.Series(dtype=float)
            return out
        return self.finalize_signals(self.empty_signals(df))

    def on_tick(self, tick: dict, open_positions: list) -> List[dict]:
        """Tick hook: return stop-modify actions for own open positions.

        Base implementation does nothing. Trailing-stop strategies override
        this and must only touch positions whose magic == self.magic_number.
        """
        return []

    # -- helpers for on_tick implementations ------------------------------------
    def own_positions(self, open_positions: Optional[list]) -> List[dict]:
        """Filter open_positions down to this strategy's magic number."""
        if not open_positions:
            return []
        own = []
        for pos in open_positions:
            if not isinstance(pos, dict):
                continue
            magic = pos.get("magic", pos.get("magic_number"))
            try:
                if magic is not None and int(magic) == self.magic_number:
                    own.append(pos)
            except (TypeError, ValueError, OverflowError):
                continue
        return own

    @staticmethod
    def modify_sl_action(position: dict, new_sl: float,
                         new_tp: Optional[float] = None,
                         reason: str = "") -> dict:
        """Build a standard stop-modify action dict for a position."""
        return {
            "action": "modify_sl",
            "ticket": position.get("ticket", position.get("position_id")),
            "position_id": position.get("position_id",
                                        position.get("ticket")),
            "symbol": position.get("symbol"),
            "new_sl": float(new_sl),
            "new_tp": (float(new_tp) if new_tp is not None
                       else position.get("tp", position.get("tp_price"))),
            "reason": reason,
        }

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return (f"{type(self).__name__}(magic_number={self.magic_number}, "
                f"symbol={self.symbol!r}, params={self.params!r})")
