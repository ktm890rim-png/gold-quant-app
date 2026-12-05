"""Pure pandas/numpy technical indicator library for gold-quant-app.

Every public function takes a bars ``DataFrame`` with columns
``time, open, high, low, close, volume`` and returns a ``Series`` or
``DataFrame`` aligned to ``df.index`` (same length, same index), so results
can be dropped straight onto the bars frame for charting (TradingView-style
overlays), strategy signal generation and backtesting — one shared source
of calculation for all three.

No-lookahead guarantee
----------------------
The value at bar *i* is computed only from bars ``<= i``. Warm-up bars that
do not yet have enough history are ``NaN`` (never back-filled from the
future).

Ichimoku exception (plotting convention only): ``senkou_a`` / ``senkou_b``
are shifted *forward* by ``displacement`` bars, exactly as TradingView draws
the cloud ahead of price. The value stored at bar *i* was fully known at
bar ``i - displacement``; the shift is display placement, not new
information, and strategies must not treat the cloud at bar *i* as a fresh
signal generated at bar *i*. ``chikou`` is returned **unshifted** (it equals
the close); the chart layer draws it displaced *back* by ``displacement``
bars, again purely as a display convention, so this module never needs
future closes.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from numbers import Integral

__all__ = [
    "ema",
    "sma",
    "rsi",
    "macd",
    "bollinger",
    "atr",
    "vwap",
    "donchian",
    "ichimoku",
    "supertrend",
]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _require(df: pd.DataFrame, *cols: str) -> None:
    missing = [c for c in cols if c not in df.columns]
    if missing:
        raise ValueError(f"bars DataFrame missing columns: {missing}")


def _period(value: int, name: str = "period", minimum: int = 1) -> None:
    if isinstance(value, bool) or not isinstance(value, Integral) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")


def _positive(value: float, name: str) -> None:
    if not np.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be finite and positive")


def _true_range(df: pd.DataFrame) -> pd.Series:
    """True range of each bar (uses current bar + previous close only)."""
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr


# ---------------------------------------------------------------------------
# trend averages
# ---------------------------------------------------------------------------

def ema(df: pd.DataFrame, period: int = 20, column: str = "close") -> pd.Series:
    """Exponential moving average of ``column`` (default close).

    Uses the standard ``span=period`` smoothing (alpha = 2/(period+1)),
    seeded from the first bar; the first ``period - 1`` values are NaN.
    """
    _require(df, column)
    _period(period)
    out = df[column].ewm(span=period, adjust=False, min_periods=period).mean()
    return out.rename(f"ema_{period}")


def sma(df: pd.DataFrame, period: int = 20, column: str = "close") -> pd.Series:
    """Simple moving average of ``column`` (default close)."""
    _require(df, column)
    _period(period)
    out = df[column].rolling(window=period, min_periods=period).mean()
    return out.rename(f"sma_{period}")


# ---------------------------------------------------------------------------
# momentum
# ---------------------------------------------------------------------------

def rsi(df: pd.DataFrame, period: int = 14, column: str = "close") -> pd.Series:
    """Relative Strength Index with Wilder's smoothing.

    Returns values in [0, 100]; the first ``period`` values are NaN.
    A perfectly flat series yields 50 (no gain, no loss) instead of NaN
    once warmed up, and a series with gains but zero losses yields 100.
    """
    _require(df, column)
    _period(period)
    delta = df[column].diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.where(avg_loss != 0.0)
    out = 100.0 - 100.0 / (1.0 + rs)
    # avg_loss == 0 branches: gains>0 -> 100, both 0 (flat) -> 50.
    out = out.where(avg_loss != 0.0, np.where(avg_gain > 0.0, 100.0, 50.0))
    # Warm-up bars (before `period` deltas) must stay NaN.
    out.iloc[:period] = np.nan
    return out.rename(f"rsi_{period}")


def macd(
    df: pd.DataFrame,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
    column: str = "close",
) -> pd.DataFrame:
    """MACD: returns DataFrame with columns ``macd``, ``signal``, ``hist``.

    ``macd = EMA(fast) - EMA(slow)`` (both EMAs seeded from the first bar,
    no warm-up truncation, matching TradingView), ``signal`` is the EMA of
    the MACD line and ``hist = macd - signal``.
    """
    _require(df, column)
    for name, value in (("fast", fast), ("slow", slow), ("signal", signal)):
        _period(value, name)
    ema_fast = df[column].ewm(span=fast, adjust=False).mean()
    ema_slow = df[column].ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    hist = macd_line - signal_line
    return pd.DataFrame(
        {"macd": macd_line, "signal": signal_line, "hist": hist},
        index=df.index,
    )


# ---------------------------------------------------------------------------
# volatility bands / ranges
# ---------------------------------------------------------------------------

def bollinger(
    df: pd.DataFrame,
    period: int = 20,
    std_mult: float = 2.0,
    column: str = "close",
) -> pd.DataFrame:
    """Bollinger Bands: DataFrame with ``mid``, ``upper``, ``lower``.

    ``mid`` is the SMA of ``column``; bands are ``mid +/- std_mult * std``
    using the rolling sample standard deviation (ddof=1, pandas default).
    """
    _require(df, column)
    _period(period)
    _positive(std_mult, "std_mult")
    mid = df[column].rolling(window=period, min_periods=period).mean()
    std = df[column].rolling(window=period, min_periods=period).std()
    return pd.DataFrame(
        {"mid": mid, "upper": mid + std_mult * std, "lower": mid - std_mult * std},
        index=df.index,
    )


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average True Range with Wilder's smoothing."""
    _require(df, "high", "low", "close")
    _period(period)
    tr = _true_range(df)
    out = tr.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    return out.rename(f"atr_{period}")


def donchian(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """Donchian Channel: DataFrame with ``upper``, ``lower``, ``mid``.

    ``upper``/``lower`` are the highest high / lowest low of the last
    ``period`` bars **including** the current bar, so the value at bar *i*
    is known at the close of bar *i* (no lookahead).
    """
    _require(df, "high", "low")
    _period(period)
    upper = df["high"].rolling(window=period, min_periods=period).max()
    lower = df["low"].rolling(window=period, min_periods=period).min()
    return pd.DataFrame(
        {"upper": upper, "lower": lower, "mid": (upper + lower) / 2.0},
        index=df.index,
    )


# ---------------------------------------------------------------------------
# VWAP (session anchored)
# ---------------------------------------------------------------------------

def vwap(df: pd.DataFrame) -> pd.Series:
    """Session-anchored VWAP, resetting at each calendar-date change.

    The session key is the calendar date of the ``time`` column (parsed as
    datetimes; if ``time`` is already a DatetimeIndex-style value it is used
    as-is). Typical price is ``(high + low + close) / 3``.

    Fallback: some gold feeds ship ``volume == 0`` for every bar. When the
    cumulative session volume is still zero, use the cumulative session
    mean of typical price. Once positive volume arrives, zero-volume bars
    contribute no weight. The fallback depends only on history so far.
    """
    _require(df, "time", "high", "low", "close", "volume")
    times = pd.to_datetime(df["time"])
    session = pd.Series(times.dt.date, index=df.index)
    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    volume = df["volume"].astype(float)
    if not np.isfinite(volume).all() or (volume < 0).any():
        raise ValueError("volume must be finite and nonnegative")
    weight = volume
    pv = (typical * weight).groupby(session).cumsum()
    cum_weight = weight.groupby(session).cumsum()
    fallback = typical.groupby(session).cumsum() / (typical.groupby(session).cumcount() + 1)
    out = (pv / cum_weight.where(cum_weight > 0)).where(cum_weight > 0, fallback)
    return out.rename("vwap")


# ---------------------------------------------------------------------------
# Ichimoku
# ---------------------------------------------------------------------------

def ichimoku(
    df: pd.DataFrame,
    tenkan_period: int = 9,
    kijun_period: int = 26,
    senkou_b_period: int = 52,
    displacement: int = 26,
) -> pd.DataFrame:
    """Ichimoku Kinko Hyo.

    Returns DataFrame with columns ``tenkan``, ``kijun``, ``senkou_a``,
    ``senkou_b``, ``chikou``.

    * ``tenkan`` / ``kijun``: midpoint of the highest high / lowest low over
      their lookback windows (current bar included).
    * ``senkou_a``: midpoint of tenkan/kijun, shifted forward by
      ``displacement`` bars — TradingView's cloud plotting convention (see
      module docstring); the stored value was known ``displacement`` bars
      earlier.
    * ``senkou_b``: midpoint over ``senkou_b_period``, shifted the same way.
    * ``chikou``: the close itself, **unshifted** (the chart layer draws it
      displaced back by ``displacement`` bars). Returning it unshifted keeps
      this function free of any future data.
    """
    _require(df, "high", "low", "close")
    for name, value in (("tenkan_period", tenkan_period), ("kijun_period", kijun_period),
                        ("senkou_b_period", senkou_b_period)):
        _period(value, name)
    _period(displacement, "displacement", minimum=0)

    def _midpoint(period: int) -> pd.Series:
        hh = df["high"].rolling(window=period, min_periods=period).max()
        ll = df["low"].rolling(window=period, min_periods=period).min()
        return (hh + ll) / 2.0

    tenkan = _midpoint(tenkan_period)
    kijun = _midpoint(kijun_period)
    senkou_a = ((tenkan + kijun) / 2.0).shift(displacement)
    senkou_b = _midpoint(senkou_b_period).shift(displacement)
    chikou = df["close"].copy()
    return pd.DataFrame(
        {
            "tenkan": tenkan,
            "kijun": kijun,
            "senkou_a": senkou_a,
            "senkou_b": senkou_b,
            "chikou": chikou,
        },
        index=df.index,
    )


# ---------------------------------------------------------------------------
# Supertrend
# ---------------------------------------------------------------------------

def supertrend(
    df: pd.DataFrame,
    period: int = 10,
    multiplier: float = 3.0,
) -> pd.DataFrame:
    """Supertrend indicator.

    Returns DataFrame with columns:

    * ``supertrend`` — the trailing line value for the current trend.
    * ``direction`` — ``1`` while price is in an uptrend (line below price,
      long bias), ``-1`` while in a downtrend. Warm-up bars are ``NaN`` / 0
      until the ATR has seeded.

    Standard construction: basic upper/lower bands from
    ``(high+low)/2 +/- multiplier * ATR`` (Wilder ATR), final bands carried
    forward unless crossed, trend flips when the close crosses the opposite
    final band. The loop only ever reads bars ``<= i``.
    """
    _require(df, "high", "low", "close")
    _period(period)
    _positive(multiplier, "multiplier")
    n = len(df)
    high = df["high"].to_numpy(dtype=float)
    low = df["low"].to_numpy(dtype=float)
    close = df["close"].to_numpy(dtype=float)
    atr_values = atr(df, period=period).to_numpy(dtype=float)

    line = np.full(n, np.nan)
    direction = np.zeros(n, dtype=int)

    final_upper = np.nan
    final_lower = np.nan
    current_direction = 1
    started = False

    for i in range(n):
        a = atr_values[i]
        if np.isnan(a):
            continue
        mid = (high[i] + low[i]) / 2.0
        basic_upper = mid + multiplier * a
        basic_lower = mid - multiplier * a
        if not started:
            final_upper, final_lower = basic_upper, basic_lower
            current_direction = 1 if close[i] >= mid else -1
            started = True
        else:
            # Carry bands forward unless the previous close crossed them.
            if basic_upper < final_upper or close[i - 1] > final_upper:
                final_upper = basic_upper
            if basic_lower > final_lower or close[i - 1] < final_lower:
                final_lower = basic_lower
            # Flip / keep trend based on the current close vs the bands.
            if current_direction == 1 and close[i] < final_lower:
                current_direction = -1
            elif current_direction == -1 and close[i] > final_upper:
                current_direction = 1
        direction[i] = current_direction
        line[i] = final_lower if current_direction == 1 else final_upper

    return pd.DataFrame(
        {"supertrend": line, "direction": direction},
        index=df.index,
    )
