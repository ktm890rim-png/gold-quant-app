"""Indicator combination presets (指标搭配组合) for gold-quant-app.

同源原则 (single source of truth)
---------------------------------
Every indicator value used here comes ONLY from
``backend/app/indicators/library.py`` (imported as ``.library``). This
module contains NO indicator math of its own — it only combines library
outputs into trade signals. Because chart display (前端画图), the
AutoTrader (自动交易) and the backtest engine (回测) all call these same
combo functions on top of the same library, the signals a user sees on
the chart are exactly the signals that are traded and exactly the
signals that are backtested. Never reimplement an indicator here; if a
combination needs a new indicator, add it to library.py first.

Signal contract (same as strategies/base.py)
--------------------------------------------
Each signal function takes ``(df, params=None)`` where df has columns
time, open, high, low, close, volume, and returns a COPY of df with:

- ``signal``   : int, 1 = long, -1 = short, 0 = no signal.
                 Event style: a signal appears only on the bar where the
                 combination triggers, not on every bar of a state.
- ``sl_price`` : float hard stop-loss price (NaN when signal == 0).
                 Every emitted signal carries an ATR-based hard SL;
                 rows whose SL cannot be computed are zeroed out.
- ``tp_price`` : float take-profit price (NaN when signal == 0).

Registry
--------
``COMBOS`` maps a combo key to a preset dict::

    {
        "key": str,
        "name": <Chinese name>,
        "description": <Chinese description>,
        "indicators": [<library indicator names this combo requires>],
        "default_params": {...},
        "param_grid": {...},          # for the mining / optimisation lab
        "signal": callable(df, params=None) -> DataFrame,
    }

Custom combinations: ``build_combo(indicator_names, mode=...)`` builds a
preset dict of the same shape from any list of library indicator names,
with mode ``"all"`` (all voting indicators must agree) or ``"majority"``
(majority vote). ATR never votes; it only sizes the hard SL / TP.

This module only computes signals. It never places orders and never
imports anything from ~/workspace/mt5-trader.
"""
from __future__ import annotations

from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

try:  # package import (normal use inside backend/app)
    from . import library as _library
except ImportError:  # pragma: no cover - direct file loading in tests
    import library as _library  # type: ignore

__all__ = [
    "COMBOS",
    "build_combo",
    "get_combo",
    "list_combos",
    "trend_combo_signals",
    "range_combo_signals",
    "breakout_combo_signals",
    "momentum_combo_signals",
]


# ---------------------------------------------------------------------------
# Library access helpers (glue only — no indicator math in this module)
# ---------------------------------------------------------------------------

def _lib_fn(*names: str) -> Callable:
    """Resolve an indicator function from .library by candidate names.

    Package 41 (library.py) is the single indicator source; this resolver
    tolerates the library's naming variants (e.g. bollinger_bands /
    bollinger / bbands) without duplicating any calculation here.
    """
    for name in names:
        fn = getattr(_library, name, None)
        if callable(fn):
            return fn
    raise AttributeError(
        f"indicators/library.py provides none of {names!r}; "
        "add the indicator to library.py (combos.py must not reimplement it)"
    )


def _call(fn: Callable, df: pd.DataFrame, *args, **kwargs):
    """Call a library indicator, tolerating (df, ...) / (close, ...) /
    (series, ...) signature variants. TypeErrors from wrong argument
    *counts* are retried with the next convention; genuine errors raise.
    """
    close = df["close"].astype(float)
    attempts = (
        lambda: fn(df, *args, **kwargs),
        lambda: fn(close, *args, **kwargs),
        lambda: fn(df),
        lambda: fn(close),
    )
    last_exc: Optional[Exception] = None
    for attempt in attempts:
        try:
            return attempt()
        except TypeError as exc:  # wrong signature convention -> try next
            last_exc = exc
    raise TypeError(f"could not call library indicator {fn!r}: {last_exc}")


def _as_series(obj, index: pd.Index, *col_names: str) -> pd.Series:
    """Normalise a library return value to a single float Series."""
    if isinstance(obj, pd.Series):
        return pd.to_numeric(obj, errors="coerce").reindex(index)
    if isinstance(obj, pd.DataFrame):
        for col in col_names:
            if col in obj.columns:
                return pd.to_numeric(obj[col], errors="coerce").reindex(index)
        if obj.shape[1] == 1:
            return pd.to_numeric(obj.iloc[:, 0], errors="coerce").reindex(index)
        raise KeyError(f"none of {col_names!r} in DataFrame columns "
                       f"{list(obj.columns)!r}")
    if isinstance(obj, dict):
        for col in col_names:
            if col in obj:
                return _as_series(obj[col], index)
        raise KeyError(f"none of {col_names!r} in dict keys {list(obj)!r}")
    if isinstance(obj, (tuple, list)) and len(obj) == 1:
        return _as_series(obj[0], index, *col_names)
    arr = pd.to_numeric(pd.Series(obj, index=index), errors="coerce")
    return arr


def _parts(obj, index: pd.Index,
           groups: Sequence[Tuple[str, ...]]) -> List[pd.Series]:
    """Split a multi-output library result (DataFrame / dict / tuple)
    into one Series per candidate-column group, in group order."""
    if isinstance(obj, (tuple, list)):
        if len(obj) != len(groups):
            raise ValueError(f"expected {len(groups)} outputs, "
                             f"got {len(obj)}")
        return [_as_series(item, index) for item in obj]
    return [_as_series(obj, index, *cols) for cols in groups]


# --- typed accessors over library.py ---------------------------------------

def _ema(df: pd.DataFrame, period: int) -> pd.Series:
    return _as_series(_call(_lib_fn("ema", "EMA"), df, int(period)),
                      df.index)


def _sma(df: pd.DataFrame, period: int) -> pd.Series:
    return _as_series(_call(_lib_fn("sma", "SMA"), df, int(period)),
                      df.index)


def _rsi(df: pd.DataFrame, period: int) -> pd.Series:
    return _as_series(_call(_lib_fn("rsi", "RSI"), df, int(period)),
                      df.index)


def _atr(df: pd.DataFrame, period: int) -> pd.Series:
    return _as_series(_call(_lib_fn("atr", "ATR"), df, int(period)),
                      df.index)


def _vwap(df: pd.DataFrame) -> pd.Series:
    return _as_series(_call(_lib_fn("vwap", "VWAP"), df), df.index)


def _macd(df: pd.DataFrame, fast: int, slow: int,
          signal: int) -> Tuple[pd.Series, pd.Series, pd.Series]:
    """Return (macd_line, signal_line, histogram) from library.macd."""
    fn = _lib_fn("macd", "MACD")
    try:
        raw = fn(df, int(fast), int(slow), int(signal))
    except TypeError:
        try:
            raw = fn(df["close"].astype(float),
                     int(fast), int(slow), int(signal))
        except TypeError:
            raw = _call(fn, df)
    line, sig, hist = _parts(raw, df.index, (
        ("macd", "macd_line", "line"),
        ("signal", "macd_signal", "signal_line"),
        ("hist", "histogram", "macd_hist"),
    ))
    return line, sig, hist


def _bollinger(df: pd.DataFrame, period: int,
               std_mult: float) -> Tuple[pd.Series, pd.Series, pd.Series]:
    """Return (upper, middle, lower) from library Bollinger bands."""
    fn = _lib_fn("bollinger_bands", "bollinger", "bbands", "bollinger_band")
    try:
        raw = fn(df, int(period), float(std_mult))
    except TypeError:
        try:
            raw = fn(df["close"].astype(float),
                     int(period), float(std_mult))
        except TypeError:
            raw = _call(fn, df)
    upper, middle, lower = _parts(raw, df.index, (
        ("upper", "upper_band", "bb_upper"),
        ("middle", "mid", "middle_band", "basis", "sma"),
        ("lower", "lower_band", "bb_lower"),
    ))
    return upper, middle, lower


def _donchian(df: pd.DataFrame,
              period: int) -> Tuple[pd.Series, pd.Series, pd.Series]:
    """Return (upper, middle, lower) from library Donchian channels."""
    fn = _lib_fn("donchian", "donchian_channels", "donchian_channel", "DC")
    raw = _call(fn, df, int(period))
    upper, middle, lower = _parts(raw, df.index, (
        ("upper", "upper_band", "dc_upper", "high_band"),
        ("middle", "mid", "middle_band", "dc_middle"),
        ("lower", "lower_band", "dc_lower", "low_band"),
    ))
    return upper, middle, lower


def _ichimoku(df: pd.DataFrame) -> Dict[str, pd.Series]:
    """Return Ichimoku components keyed tenkan/kijun/span_a/span_b."""
    fn = _lib_fn("ichimoku", "ichimoku_cloud", "ICHIMOKU")
    raw = _call(fn, df)
    out: Dict[str, pd.Series] = {}
    for key, cols in (
        ("tenkan", ("tenkan", "tenkan_sen", "conversion")),
        ("kijun", ("kijun", "kijun_sen", "base")),
        ("span_a", ("senkou_a", "span_a", "senkou_span_a", "leading_span_a")),
        ("span_b", ("senkou_b", "span_b", "senkou_span_b", "leading_span_b")),
    ):
        try:
            out[key] = _as_series(raw, df.index, *cols)
        except (KeyError, ValueError):
            pass
    return out


def _supertrend_dir(df: pd.DataFrame, period: int,
                    multiplier: float) -> pd.Series:
    """Supertrend direction series (+1 up / -1 down / 0 unknown)."""
    fn = _lib_fn("supertrend", "super_trend", "SUPERTREND")
    try:
        raw = fn(df, int(period), float(multiplier))
    except TypeError:
        raw = _call(fn, df)
    if isinstance(raw, pd.DataFrame):
        for col in ("direction", "trend", "dir"):
            if col in raw.columns:
                vals = pd.to_numeric(raw[col], errors="coerce")
                return np.sign(vals.fillna(0)).reindex(df.index)
        # Fall back to the trend line vs close.
        line = _as_series(raw, df.index, "supertrend", "line", "st")
        return np.sign((df["close"].astype(float) - line).fillna(0.0))
    vals = pd.to_numeric(_as_series(raw, df.index), errors="coerce")
    # A bare line series: direction = price side of the line.
    if vals.notna().any() and not set(vals.dropna().unique()) <= {-1.0, 0.0, 1.0}:
        return np.sign((df["close"].astype(float) - vals).fillna(0.0))
    return np.sign(vals.fillna(0.0))


# ---------------------------------------------------------------------------
# Signal frame helpers (plumbing only, mirroring strategies/base.py rules)
# ---------------------------------------------------------------------------

def _empty(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["signal"] = 0
    out["sl_price"] = np.nan
    out["tp_price"] = np.nan
    return out


def _finalize(out: pd.DataFrame) -> pd.DataFrame:
    """Normalise signals; zero any signal row without a valid hard SL."""
    out = out.copy()
    out["signal"] = out["signal"].fillna(0).astype(int).clip(-1, 1)
    for col in ("sl_price", "tp_price"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    none_ = out["signal"] == 0
    out.loc[none_, ["sl_price", "tp_price"]] = np.nan
    close = pd.to_numeric(out["close"], errors="coerce")
    direction = out["signal"]
    bad = (direction != 0) & (
        ~np.isfinite(out["sl_price"]) | (out["sl_price"] <= 0)
        | ~np.isfinite(close) | (close <= 0)
        | ((close - out["sl_price"]) * direction <= 0)
        | ~np.isfinite(out["tp_price"]) | (out["tp_price"] <= 0)
        | ((out["tp_price"] - close) * direction <= 0)
    )
    if bad.any():
        out.loc[bad, "signal"] = 0
        out.loc[bad, ["sl_price", "tp_price"]] = np.nan
    return out


def _apply_atr_levels(out: pd.DataFrame, long_mask: pd.Series,
                      short_mask: pd.Series, atr_series: pd.Series,
                      sl_mult: float, tp_mult: float) -> pd.DataFrame:
    """Fill signal/sl/tp for event masks using library ATR levels."""
    close = out["close"].astype(float)
    valid = np.isfinite(atr_series) & (atr_series > 0)
    if not all(np.isfinite(v) and v > 0 for v in (sl_mult, tp_mult)):
        return out
    for mask, direction in ((long_mask, 1), (short_mask, -1)):
        positions = np.flatnonzero((mask.fillna(False) & valid).to_numpy())
        a = atr_series.iloc[positions].to_numpy(dtype=float)
        c = close.iloc[positions].to_numpy(dtype=float)
        out.iloc[positions, out.columns.get_loc("signal")] = direction
        out.iloc[positions, out.columns.get_loc("sl_price")] = c - direction * sl_mult * a
        out.iloc[positions, out.columns.get_loc("tp_price")] = c + direction * tp_mult * a
    return out


def _merged(defaults: Dict, params: Optional[dict]) -> Dict:
    merged = dict(defaults)
    if params:
        merged.update(params)
    return merged


def _usable(df) -> bool:
    return df is not None and len(df) > 0 and \
        {"open", "high", "low", "close"}.issubset(set(df.columns))


# ---------------------------------------------------------------------------
# Preset 1: trend combo — EMA trend + MACD confirmation + ATR stop
# ---------------------------------------------------------------------------

TREND_DEFAULTS: Dict = {
    "ema_fast": 20, "ema_slow": 50,
    "macd_fast": 12, "macd_slow": 26, "macd_signal": 9,
    "atr_period": 14, "sl_atr_mult": 2.0, "tp_atr_mult": 3.0,
}


def trend_combo_signals(df: pd.DataFrame,
                        params: Optional[dict] = None) -> pd.DataFrame:
    """趋势组合: EMA 快线穿越慢线触发, MACD 在信号线同侧确认, ATR 定止损止盈.

    Long : EMA_fast crosses above EMA_slow AND MACD line > MACD signal.
    Short: EMA_fast crosses below EMA_slow AND MACD line < MACD signal.
    """
    if not _usable(df):
        return _empty(df) if df is not None else _empty(pd.DataFrame())
    p = _merged(TREND_DEFAULTS, params)
    out = _empty(df)
    close = out["close"].astype(float)
    fast = _ema(out, p["ema_fast"])
    slow = _ema(out, p["ema_slow"])
    macd_line, macd_sig, _ = _macd(out, p["macd_fast"], p["macd_slow"],
                                   p["macd_signal"])
    atr_s = _atr(out, p["atr_period"])

    above = fast > slow
    cross_up = above & ~above.shift(1, fill_value=False)
    cross_dn = ~above & above.shift(1, fill_value=False)
    warmed = fast.notna() & slow.notna() & fast.shift(1).notna() \
        & slow.shift(1).notna() & macd_line.notna() & macd_sig.notna()

    long_mask = cross_up & warmed & (macd_line > macd_sig)
    short_mask = cross_dn & warmed & (macd_line < macd_sig)
    out = _apply_atr_levels(out, long_mask, short_mask, atr_s,
                            float(p["sl_atr_mult"]), float(p["tp_atr_mult"]))
    return _finalize(out)


# ---------------------------------------------------------------------------
# Preset 2: range combo — Bollinger + RSI mean reversion
# ---------------------------------------------------------------------------

RANGE_DEFAULTS: Dict = {
    "boll_period": 20, "boll_std": 2.0,
    "rsi_period": 14, "rsi_oversold": 30.0, "rsi_overbought": 70.0,
    "atr_period": 14, "sl_atr_mult": 1.5, "tp_atr_mult": 2.0,
}


def range_combo_signals(df: pd.DataFrame,
                        params: Optional[dict] = None) -> pd.DataFrame:
    """震荡组合: 价格跌破布林下轨后收回 + RSI 超卖 -> 做多回归; 对称做空.

    Long : previous close below lower band, current close back above it,
           and RSI at/below the oversold level on the trigger bar.
    Short: mirror image at the upper band with RSI overbought.
    Take-profit uses the smaller ATR multiple (mean-reversion target is
    the band middle, so the default R:R is tighter than trend combos).
    """
    if not _usable(df):
        return _empty(df) if df is not None else _empty(pd.DataFrame())
    p = _merged(RANGE_DEFAULTS, params)
    out = _empty(df)
    close = out["close"].astype(float)
    upper, _middle, lower = _bollinger(out, p["boll_period"], p["boll_std"])
    rsi_s = _rsi(out, p["rsi_period"])
    atr_s = _atr(out, p["atr_period"])

    was_below = close.shift(1) < lower.shift(1)
    back_above = close >= lower
    was_above = close.shift(1) > upper.shift(1)
    back_below = close <= upper
    warmed = upper.notna() & lower.notna() & rsi_s.notna() \
        & upper.shift(1).notna() & lower.shift(1).notna()

    long_mask = was_below & back_above & warmed \
        & (rsi_s <= float(p["rsi_oversold"]))
    short_mask = was_above & back_below & warmed \
        & (rsi_s >= float(p["rsi_overbought"]))
    out = _apply_atr_levels(out, long_mask, short_mask, atr_s,
                            float(p["sl_atr_mult"]), float(p["tp_atr_mult"]))
    return _finalize(out)


# ---------------------------------------------------------------------------
# Preset 3: breakout combo — Donchian breakout + VWAP side filter + ATR
# ---------------------------------------------------------------------------

BREAKOUT_DEFAULTS: Dict = {
    "donchian_period": 20,
    "atr_period": 14, "sl_atr_mult": 2.0, "tp_atr_mult": 3.0,
}


def breakout_combo_signals(df: pd.DataFrame,
                           params: Optional[dict] = None) -> pd.DataFrame:
    """突破组合: 收盘突破前一根的 Donchian 上/下轨, 且价格在 VWAP 同侧确认.

    The channel reference is shifted by one bar so a bar is compared with
    the channel formed by the bars BEFORE it (no look-ahead).
    Long : close > prior Donchian upper AND close > VWAP.
    Short: close < prior Donchian lower AND close < VWAP.
    """
    if not _usable(df):
        return _empty(df) if df is not None else _empty(pd.DataFrame())
    p = _merged(BREAKOUT_DEFAULTS, params)
    out = _empty(df)
    close = out["close"].astype(float)
    upper, _middle, lower = _donchian(out, p["donchian_period"])
    vwap_s = _vwap(out)
    atr_s = _atr(out, p["atr_period"])

    ref_upper = upper.shift(1)
    ref_lower = lower.shift(1)
    warmed = ref_upper.notna() & ref_lower.notna() & vwap_s.notna()

    long_mask = (close > ref_upper) & (close > vwap_s) & warmed
    short_mask = (close < ref_lower) & (close < vwap_s) & warmed
    # Event style: only the first bar of each breakout run.
    long_mask = long_mask & ~long_mask.shift(1, fill_value=False)
    short_mask = short_mask & ~short_mask.shift(1, fill_value=False)
    out = _apply_atr_levels(out, long_mask, short_mask, atr_s,
                            float(p["sl_atr_mult"]), float(p["tp_atr_mult"]))
    return _finalize(out)


# ---------------------------------------------------------------------------
# Preset 4: momentum combo — RSI + MACD + EMA
# ---------------------------------------------------------------------------

MOMENTUM_DEFAULTS: Dict = {
    "ema_trend": 50,
    "macd_fast": 12, "macd_slow": 26, "macd_signal": 9,
    "rsi_period": 14, "rsi_bull": 50.0, "rsi_bear": 50.0,
    "atr_period": 14, "sl_atr_mult": 2.0, "tp_atr_mult": 3.0,
}


def momentum_combo_signals(df: pd.DataFrame,
                           params: Optional[dict] = None) -> pd.DataFrame:
    """动量组合: MACD 金叉/死叉触发, EMA 定方向, RSI 定动量强度.

    Long : MACD crosses up, close above EMA(trend), RSI >= rsi_bull.
    Short: MACD crosses down, close below EMA(trend), RSI <= rsi_bear.
    """
    if not _usable(df):
        return _empty(df) if df is not None else _empty(pd.DataFrame())
    p = _merged(MOMENTUM_DEFAULTS, params)
    out = _empty(df)
    close = out["close"].astype(float)
    trend = _ema(out, p["ema_trend"])
    macd_line, macd_sig, _ = _macd(out, p["macd_fast"], p["macd_slow"],
                                   p["macd_signal"])
    rsi_s = _rsi(out, p["rsi_period"])
    atr_s = _atr(out, p["atr_period"])

    above = macd_line > macd_sig
    cross_up = above & ~above.shift(1, fill_value=False)
    cross_dn = ~above & above.shift(1, fill_value=False)
    warmed = trend.notna() & macd_line.notna() & macd_sig.notna() \
        & macd_line.shift(1).notna() & rsi_s.notna()

    long_mask = cross_up & warmed & (close > trend) \
        & (rsi_s >= float(p["rsi_bull"]))
    short_mask = cross_dn & warmed & (close < trend) \
        & (rsi_s <= float(p["rsi_bear"]))
    out = _apply_atr_levels(out, long_mask, short_mask, atr_s,
                            float(p["sl_atr_mult"]), float(p["tp_atr_mult"]))
    return _finalize(out)


# ---------------------------------------------------------------------------
# Generic custom combinations
# ---------------------------------------------------------------------------

# Directional vote of each supported library indicator. ATR is a
# volatility measure (no direction) and is used only for SL/TP sizing.
_VOTERS = ("ema", "sma", "rsi", "macd", "bollinger", "vwap", "donchian",
           "ichimoku", "supertrend")
_SUPPORTED = _VOTERS + ("atr",)

CUSTOM_DEFAULTS: Dict = {
    "ema_fast": 20, "ema_slow": 50,
    "sma_fast": 20, "sma_slow": 50,
    "rsi_period": 14,
    "macd_fast": 12, "macd_slow": 26, "macd_signal": 9,
    "boll_period": 20, "boll_std": 2.0,
    "donchian_period": 20,
    "supertrend_period": 10, "supertrend_mult": 3.0,
    "atr_period": 14, "sl_atr_mult": 2.0, "tp_atr_mult": 3.0,
}


def _vote(name: str, df: pd.DataFrame, p: Dict) -> pd.Series:
    """Directional vote (+1 / -1 / 0) of one library indicator."""
    close = df["close"].astype(float)
    idx = df.index
    zero = pd.Series(0, index=idx, dtype=float)
    if name == "ema":
        return np.sign((_ema(df, p["ema_fast"])
                        - _ema(df, p["ema_slow"])).fillna(0.0))
    if name == "sma":
        return np.sign((_sma(df, p["sma_fast"])
                        - _sma(df, p["sma_slow"])).fillna(0.0))
    if name == "rsi":
        return np.sign((_rsi(df, p["rsi_period"]) - 50.0).fillna(0.0))
    if name == "macd":
        line, sig, _ = _macd(df, p["macd_fast"], p["macd_slow"],
                             p["macd_signal"])
        return np.sign((line - sig).fillna(0.0))
    if name == "bollinger":
        upper, _mid, lower = _bollinger(df, p["boll_period"], p["boll_std"])
        vote = zero.copy()
        vote[close < lower] = 1.0    # oversold bounce expected
        vote[close > upper] = -1.0   # overbought reversion expected
        return vote
    if name == "vwap":
        return np.sign((close - _vwap(df)).fillna(0.0))
    if name == "donchian":
        _up, mid, _lo = _donchian(df, p["donchian_period"])
        return np.sign((close - mid).fillna(0.0))
    if name == "ichimoku":
        parts = _ichimoku(df)
        if "span_a" in parts and "span_b" in parts:
            cloud_top = pd.concat([parts["span_a"], parts["span_b"]],
                                  axis=1).max(axis=1)
            cloud_bot = pd.concat([parts["span_a"], parts["span_b"]],
                                  axis=1).min(axis=1)
            vote = zero.copy()
            vote[close > cloud_top] = 1.0
            vote[close < cloud_bot] = -1.0
            return vote
        if "tenkan" in parts and "kijun" in parts:
            return np.sign((parts["tenkan"] - parts["kijun"]).fillna(0.0))
        return zero
    if name == "supertrend":
        return _supertrend_dir(df, p["supertrend_period"],
                               p["supertrend_mult"]).astype(float)
    return zero


def build_combo(indicator_names: Sequence[str], mode: str = "all",
                params: Optional[dict] = None) -> Dict:
    """Build a custom combo preset dict from library indicator names.

    ``indicator_names``: any of ema, sma, rsi, macd, bollinger, vwap,
    donchian, ichimoku, supertrend, atr (case-insensitive). ATR never
    votes — it only sizes the hard SL / TP.
    ``mode``: "all" = every voting indicator must agree on direction;
    "majority" = the majority of non-zero votes decides.
    Returns a preset dict of the same shape as the COMBOS entries, whose
    "signal" callable emits event-style signals (only on the bar where
    the combined direction changes into a trade direction).
    """
    names = [str(n).strip().lower() for n in indicator_names]
    unknown = [n for n in names if n not in _SUPPORTED]
    if unknown:
        raise ValueError(f"unsupported indicators {unknown!r}; "
                         f"supported: {list(_SUPPORTED)!r}")
    if mode not in ("all", "majority"):
        raise ValueError("mode must be 'all' or 'majority'")
    voters = [n for n in names if n != "atr"]
    if not voters:
        raise ValueError("a combo needs at least one directional "
                         "indicator (atr alone cannot vote)")
    defaults = _merged(CUSTOM_DEFAULTS, params)

    def _signals(df: pd.DataFrame,
                 call_params: Optional[dict] = None) -> pd.DataFrame:
        if not _usable(df):
            return _empty(df) if df is not None else _empty(pd.DataFrame())
        p = _merged(defaults, call_params)
        out = _empty(df)
        votes = pd.DataFrame({n: _vote(n, out, p) for n in voters},
                             index=out.index)
        total = votes.sum(axis=1)
        if mode == "all":
            state = pd.Series(0.0, index=out.index)
            state[(votes > 0).all(axis=1)] = 1.0
            state[(votes < 0).all(axis=1)] = -1.0
        else:  # majority of non-zero votes
            state = np.sign(total)
            tied = (total == 0) | (votes.eq(0).all(axis=1))
            state = pd.Series(state, index=out.index).mask(tied, 0.0)
        # Event style: fire only when the combined direction changes.
        prev = state.shift(1, fill_value=0.0)
        long_mask = (state > 0) & (prev <= 0)
        short_mask = (state < 0) & (prev >= 0)
        atr_s = _atr(out, p["atr_period"])
        out = _apply_atr_levels(out, long_mask, short_mask, atr_s,
                                float(p["sl_atr_mult"]),
                                float(p["tp_atr_mult"]))
        return _finalize(out)

    label = "+".join(names)
    return {
        "key": f"custom_{label}_{mode}",
        "name": f"自定义组合({label})",
        "description": (
            f"用户自定义搭配: {'全部指标一致才开仓' if mode == 'all' else '多数指标投票决定方向'}"
            f"; 指标: {', '.join(names)}; ATR 只负责止损止盈距离, 不投票。"
        ),
        "indicators": list(names),
        "default_params": dict(defaults),
        "param_grid": {},
        "signal": _signals,
    }


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

COMBOS: Dict[str, Dict] = {
    "trend_combo": {
        "key": "trend_combo",
        "name": "趋势组合",
        "description": "EMA 快慢线定趋势 + MACD 同侧确认 + ATR 止损止盈; "
                       "顺势跟随, 适合伦敦/纽约盘的单边行情。",
        "indicators": ["ema", "macd", "atr"],
        "default_params": dict(TREND_DEFAULTS),
        "param_grid": {
            "ema_fast": [10, 20, 30], "ema_slow": [40, 50, 100],
            "sl_atr_mult": [1.5, 2.0, 2.5], "tp_atr_mult": [2.0, 3.0, 4.0],
        },
        "signal": trend_combo_signals,
    },
    "range_combo": {
        "key": "range_combo",
        "name": "震荡组合",
        "description": "布林带下轨收回 + RSI 超卖做多回归 (上轨对称做空); "
                       "适合亚盘等无方向震荡行情, 目标位更近, 止盈倍数更小。",
        "indicators": ["bollinger", "rsi", "atr"],
        "default_params": dict(RANGE_DEFAULTS),
        "param_grid": {
            "boll_period": [14, 20, 30], "boll_std": [1.8, 2.0, 2.2],
            "rsi_oversold": [25.0, 30.0, 35.0],
            "rsi_overbought": [65.0, 70.0, 75.0],
            "sl_atr_mult": [1.0, 1.5, 2.0], "tp_atr_mult": [1.5, 2.0, 3.0],
        },
        "signal": range_combo_signals,
    },
    "breakout_combo": {
        "key": "breakout_combo",
        "name": "突破组合",
        "description": "Donchian 通道突破 + VWAP 同侧过滤 + ATR 止损止盈; "
                       "只做真突破, 假突破被 VWAP 方向过滤掉一部分。",
        "indicators": ["donchian", "vwap", "atr"],
        "default_params": dict(BREAKOUT_DEFAULTS),
        "param_grid": {
            "donchian_period": [10, 20, 30, 55],
            "sl_atr_mult": [1.5, 2.0, 2.5], "tp_atr_mult": [2.0, 3.0, 4.0],
        },
        "signal": breakout_combo_signals,
    },
    "momentum_combo": {
        "key": "momentum_combo",
        "name": "动量组合",
        "description": "MACD 金叉/死叉触发 + EMA 定方向 + RSI 过 50 定动量; "
                       "三者同向才开仓, 适合有量能配合的趋势启动段。",
        "indicators": ["rsi", "macd", "ema", "atr"],
        "default_params": dict(MOMENTUM_DEFAULTS),
        "param_grid": {
            "ema_trend": [30, 50, 100],
            "rsi_bull": [50.0, 55.0], "rsi_bear": [45.0, 50.0],
            "sl_atr_mult": [1.5, 2.0, 2.5], "tp_atr_mult": [2.0, 3.0, 4.0],
        },
        "signal": momentum_combo_signals,
    },
}


def list_combos() -> List[Dict]:
    """All built-in combo presets (metadata only, signal excluded)."""
    return [
        {k: v for k, v in preset.items() if k != "signal"}
        for preset in COMBOS.values()
    ]


def get_combo(key: str) -> Dict:
    """One combo preset by key (raises KeyError for unknown keys)."""
    if key not in COMBOS:
        raise KeyError(f"unknown combo {key!r}; available: "
                       f"{sorted(COMBOS)!r}")
    return COMBOS[key]
