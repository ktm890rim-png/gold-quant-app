"""Bollinger Band mean-reversion strategy for gold-quant-app (XAUUSD).

Idea
----
Gold (and most range-bound instruments) tends to snap back after a stretch
to a Bollinger extreme. This strategy *fades* the extremes:

- LONG  : price stretched to / below the lower band and then turns back
          inside the band (mean reversion up toward the middle band).
- SHORT : price stretched to / above the upper band and then turns back
          inside the band (mean reversion down toward the middle band).

An optional RSI filter (on by default) requires the stretch to be a real
exhaustion move, not just a touch:

- LONG  only when RSI <= ``rsi_oversold``   (default 30)
- SHORT only when RSI >= ``rsi_overbought`` (default 70)

Entry timing (``require_reentry``, default True): the signal fires on the
bar where the close crosses *back inside* the band after the previous bar
closed outside it. This avoids catching a falling knife bar after bar.
With ``require_reentry=False`` the signal fires on the first bar that
closes outside the band (earlier, noisier).

Exits (baked into the signal frame as hard prices):
- TP : the middle band (the mean itself) -- the reversion target.
       Falls back to an ATR multiple if the middle band is not on the
       profitable side (degenerate data) or ``tp_at_middle`` is False.
- SL : hard stop at ``sl_atr_mult`` x ATR beyond the entry close
       (ATR from the shared base helper). If ATR is unavailable the
       band width (rolling std) is used instead. A signal whose SL
       cannot be placed on the correct side of price is dropped --
       every order MUST have a hard stop-loss.

on_tick: optional break-even protection. Once an open position of this
strategy has moved ``be_trigger_r`` x its initial risk in profit, the
stop is moved to the entry price (+ ``be_offset_price``). Only positions
carrying this strategy's magic number are touched.

Safety: this module only computes signals / stop-modify intents. It never
places orders, never reads credentials and never imports anything from
~/workspace/mt5-trader. RiskManager + the executor decide what is sent.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

try:  # package import (normal path)
    from .base import BaseStrategy, atr as _atr
except ImportError:  # pragma: no cover - direct file loading in tests
    from base import BaseStrategy, atr as _atr  # type: ignore

__all__ = ["BollingerReversionStrategy", "BollingerReversion",
           "bollinger_bands", "rsi"]


# ---------------------------------------------------------------------------
# Indicators
# ---------------------------------------------------------------------------

def bollinger_bands(close: pd.Series, period: int = 20,
                    num_std: float = 2.0):
    """Return (mid, upper, lower) Bollinger Band series.

    mid   = SMA(period) of close
    upper = mid + num_std * rolling std(period, population, ddof=0)
    lower = mid - num_std * rolling std(period, population, ddof=0)
    Warm-up rows (fewer than ``period`` bars) are NaN.
    """
    period = int(period)
    if period < 2:
        raise ValueError("bollinger period must be >= 2")
    close = close.astype(float)
    mid = close.rolling(window=period, min_periods=period).mean()
    std = close.rolling(window=period, min_periods=period).std(ddof=0)
    upper = mid + float(num_std) * std
    lower = mid - float(num_std) * std
    return mid, upper, lower


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder RSI series (0-100), aligned with ``close``.

    Uses Wilder smoothing (EMA with alpha = 1/period). Warm-up rows are
    NaN; a flat series yields 50, a series with gains only yields 100.
    """
    period = int(period)
    if period < 1:
        raise ValueError("rsi period must be >= 1")
    close = close.astype(float)
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False,
                        min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False,
                        min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    out = 100.0 - (100.0 / (1.0 + rs))
    # Degenerate cases: no losses -> 100, no gains -> 0, neither -> 50.
    out = out.where(avg_loss != 0, 100.0)
    out = out.where(~((avg_gain == 0) & (avg_loss == 0)), 50.0)
    out = out.where(avg_gain.notna() & avg_loss.notna(), np.nan)
    return out


# ---------------------------------------------------------------------------
# Strategy
# ---------------------------------------------------------------------------

class BollingerReversionStrategy(BaseStrategy):
    """Bollinger Band mean reversion with an optional RSI exhaustion filter."""

    name = "bollinger_reversion"
    description = ("Bollinger mean reversion: fade closes outside the "
                   "bands (RSI exhaustion filter), target the middle "
                   "band, hard ATR stop beyond the entry.")

    default_params: Dict[str, Any] = {
        "bb_period": 20,          # Bollinger lookback
        "bb_std": 2.0,            # band width in standard deviations
        "rsi_period": 14,         # RSI lookback (Wilder)
        "use_rsi_filter": True,   # require RSI exhaustion at the extreme
        "rsi_oversold": 30.0,     # long requires RSI <= this
        "rsi_overbought": 70.0,   # short requires RSI >= this
        "require_reentry": True,  # signal on cross back inside the band
        "atr_period": 14,         # ATR lookback for the hard stop
        "sl_atr_mult": 1.5,       # SL distance = mult x ATR
        "tp_at_middle": True,     # TP at the middle band (the mean)
        "tp_atr_mult": 2.0,       # fallback TP distance when not at middle
        "use_breakeven": True,    # on_tick break-even protection
        "be_trigger_r": 1.0,      # move SL to entry after +1R in profit
        "be_offset_price": 0.0,   # extra offset (price units) past entry
    }

    param_grid: Dict[str, list] = {
        "bb_period": [14, 20, 30],
        "bb_std": [1.8, 2.0, 2.5],
        "rsi_oversold": [25, 30, 35],
        "rsi_overbought": [65, 70, 75],
        "sl_atr_mult": [1.0, 1.5, 2.0],
    }

    # -- signals ------------------------------------------------------------

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """Return a COPY of df with signal / sl_price / tp_price columns.

        Also carries diagnostic columns bb_mid / bb_upper / bb_lower / rsi
        so the backtest lab / charts can show exactly why a signal fired.
        """
        if df is None or len(df) == 0:
            return super().generate_signals(df)

        p = self.params
        bb_period = int(p.get("bb_period", 20))
        bb_std = float(p.get("bb_std", 2.0))
        rsi_period = int(p.get("rsi_period", 14))
        use_rsi = bool(p.get("use_rsi_filter", True))
        rsi_os = float(p.get("rsi_oversold", 30.0))
        rsi_ob = float(p.get("rsi_overbought", 70.0))
        require_reentry = bool(p.get("require_reentry", True))
        atr_period = int(p.get("atr_period", 14))
        sl_mult = float(p.get("sl_atr_mult", 1.5))
        tp_at_middle = bool(p.get("tp_at_middle", True))
        tp_mult = float(p.get("tp_atr_mult", 2.0))

        out = df.copy()
        close = out["close"].astype(float)

        mid, upper, lower = bollinger_bands(close, bb_period, bb_std)
        std = (upper - mid) / bb_std if bb_std != 0 else (upper - mid)
        rsi_s = rsi(close, rsi_period)
        atr_s = _atr(out, atr_period)

        out["bb_mid"] = mid
        out["bb_upper"] = upper
        out["bb_lower"] = lower
        out["rsi"] = rsi_s

        # --- raw extreme conditions -------------------------------------
        below = close <= lower          # stretched to / under lower band
        above = close >= upper          # stretched to / over upper band
        prev_below = below.shift(1, fill_value=False)
        prev_above = above.shift(1, fill_value=False)

        if require_reentry:
            # Fire when the close comes back inside after being outside.
            long_raw = prev_below & (close > lower)
            short_raw = prev_above & (close < upper)
            # RSI is read on the stretch bar (the exhaustion bar).
            rsi_for_long = rsi_s.shift(1)
            rsi_for_short = rsi_s.shift(1)
        else:
            # Fire on the first close outside the band only (no repeats
            # while price stays outside).
            long_raw = below & ~prev_below
            short_raw = above & ~prev_above
            rsi_for_long = rsi_s
            rsi_for_short = rsi_s

        if use_rsi:
            long_raw = long_raw & (rsi_for_long <= rsi_os)
            short_raw = short_raw & (rsi_for_short >= rsi_ob)

        valid = mid.notna() & upper.notna() & lower.notna()
        long_raw = (long_raw & valid).fillna(False)
        short_raw = (short_raw & valid).fillna(False)

        signal = pd.Series(0, index=out.index, dtype=int)
        signal.loc[long_raw] = 1
        signal.loc[short_raw] = -1

        # --- SL / TP ------------------------------------------------------
        # Stop distance: ATR multiple, falling back to the band std so a
        # signal is never emitted without a computable hard stop.
        stop_dist = sl_mult * atr_s
        fallback_dist = 1.0 * std
        stop_dist = stop_dist.where(stop_dist.notna() & (stop_dist > 0),
                                    fallback_dist)

        sl_price = pd.Series(np.nan, index=out.index, dtype=float)
        tp_price = pd.Series(np.nan, index=out.index, dtype=float)

        is_long = signal == 1
        is_short = signal == -1

        sl_price.loc[is_long] = close.loc[is_long] - stop_dist.loc[is_long]
        sl_price.loc[is_short] = close.loc[is_short] + stop_dist.loc[is_short]

        if tp_at_middle:
            tp_price.loc[is_long] = mid.loc[is_long]
            tp_price.loc[is_short] = mid.loc[is_short]
            # Middle band must sit on the profitable side; otherwise use
            # an ATR-scaled target instead of a nonsense TP.
            bad_long_tp = is_long & (tp_price <= close)
            bad_short_tp = is_short & (tp_price >= close)
            tp_price.loc[bad_long_tp] = close.loc[bad_long_tp] + tp_mult * atr_s.loc[bad_long_tp]
            tp_price.loc[bad_short_tp] = close.loc[bad_short_tp] - tp_mult * atr_s.loc[bad_short_tp]
        else:
            tp_price.loc[is_long] = close.loc[is_long] + tp_mult * atr_s.loc[is_long]
            tp_price.loc[is_short] = close.loc[is_short] - tp_mult * atr_s.loc[is_short]

        # If ATR has not warmed up (or the requested target is invalid),
        # use the actual stop distance to retain a finite, correctly-sided
        # target instead of emitting a signal with NaN TP.
        risk_distance = (close - sl_price).abs()
        reward_risk = (tp_mult / sl_mult) if sl_mult > 0 else 1.0
        if not np.isfinite(reward_risk) or reward_risk <= 0:
            reward_risk = 1.0
        fallback_tp_distance = risk_distance * reward_risk
        fallback_tp_distance = fallback_tp_distance.where(
            fallback_tp_distance > 0, risk_distance)
        invalid_tp = ((is_long & (~np.isfinite(tp_price) | (tp_price <= close)))
                      | (is_short & (~np.isfinite(tp_price) | (tp_price >= close))))
        tp_price.loc[invalid_tp & is_long] = (
            close.loc[invalid_tp & is_long]
            + fallback_tp_distance.loc[invalid_tp & is_long]
        )
        tp_price.loc[invalid_tp & is_short] = (
            close.loc[invalid_tp & is_short]
            - fallback_tp_distance.loc[invalid_tp & is_short]
        )

        # Sanity: SL must be strictly on the losing side of the entry.
        bad_sl = ((is_long & (sl_price >= close))
                  | (is_short & (sl_price <= close))
                  | (signal != 0) & (~np.isfinite(stop_dist)
                                     | (stop_dist <= 0)))
        if bad_sl.any():
            signal.loc[bad_sl] = 0
            sl_price.loc[bad_sl] = np.nan
            tp_price.loc[bad_sl] = np.nan

        out["signal"] = signal.astype(int)
        out["sl_price"] = sl_price
        out["tp_price"] = tp_price
        # finalize_signals re-checks the hard-SL safety rule and clears
        # sl/tp on every no-signal row.
        return self.finalize_signals(out)

    # -- tick hook: break-even protection ------------------------------------

    @staticmethod
    def _pos_open_price(pos: dict) -> Optional[float]:
        for key in ("price_open", "open_price", "entry_price", "price"):
            v = pos.get(key)
            if v is not None:
                try:
                    f = float(v)
                except (TypeError, ValueError):
                    continue
                if np.isfinite(f) and f > 0:
                    return f
        return None

    @staticmethod
    def _pos_sl(pos: dict) -> Optional[float]:
        for key in ("sl", "sl_price", "stop_loss"):
            v = pos.get(key)
            if v is not None:
                try:
                    f = float(v)
                except (TypeError, ValueError):
                    continue
                if np.isfinite(f):
                    return f
        return None

    @staticmethod
    def _pos_direction(pos: dict) -> int:
        """1 = long, -1 = short, 0 = unknown."""
        for key in ("direction", "signal"):
            v = pos.get(key)
            if v is not None:
                try:
                    return 1 if float(v) > 0 else (-1 if float(v) < 0 else 0)
                except (TypeError, ValueError):
                    pass
        for key in ("type", "position_type", "order_type"):
            v = pos.get(key)
            if v is None:
                continue
            if isinstance(v, str):
                s = v.strip().lower()
                if "buy" in s or s == "long":
                    return 1
                if "sell" in s or s == "short":
                    return -1
                continue
            try:
                iv = int(v)  # MT5: POSITION_TYPE_BUY=0, SELL=1
            except (TypeError, ValueError):
                continue
            return 1 if iv == 0 else -1
        for key in ("action", "side"):
            v = pos.get(key)
            if isinstance(v, str):
                s = v.strip().lower()
                if s in ("buy", "long"):
                    return 1
                if s in ("sell", "short"):
                    return -1
        return 0

    def on_tick(self, tick: dict, open_positions: list) -> List[dict]:
        """Move the stop to break-even once price is +be_trigger_r in profit.

        Initial risk R = |open_price - current SL|. When the market has
        moved at least ``be_trigger_r`` x R in the position's favour and
        the stop is still worse than break-even, emit a modify_sl action
        moving it to the entry price (+/- be_offset_price). Positions of
        other strategies (different magic) are never touched.
        """
        if not tick or not bool(self.params.get("use_breakeven", True)):
            return []
        bid = tick.get("bid", tick.get("price", tick.get("last")))
        ask = tick.get("ask", tick.get("price", tick.get("last")))
        if bid is None and ask is None:
            return []
        bid = float(bid) if bid is not None else float(ask)
        ask = float(ask) if ask is not None else float(bid)

        trigger_r = float(self.params.get("be_trigger_r", 1.0))
        offset = float(self.params.get("be_offset_price", 0.0))

        actions: List[dict] = []
        for pos in self.own_positions(open_positions):
            direction = self._pos_direction(pos)
            open_price = self._pos_open_price(pos)
            cur_sl = self._pos_sl(pos)
            if direction == 0 or open_price is None or cur_sl is None:
                continue
            risk = abs(open_price - cur_sl)
            if risk <= 0:
                continue
            if direction > 0:
                if bid < open_price + trigger_r * risk:
                    continue
                new_sl = open_price + offset
                if cur_sl >= new_sl:  # already at/past break-even
                    continue
            else:
                if ask > open_price - trigger_r * risk:
                    continue
                new_sl = open_price - offset
                if cur_sl <= new_sl:
                    continue
            actions.append(self.modify_sl_action(
                pos, new_sl, reason="bollinger_reversion breakeven"))
        return actions


# Short alias (registry / tests may use either name).
BollingerReversion = BollingerReversionStrategy
