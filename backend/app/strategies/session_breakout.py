"""London / New York session high-low breakout strategy.

Idea
----
Gold tends to range quietly during the Asian session and trend once London
(and later New York) opens. This strategy:

1. Builds the *range* from an early window of the day (by default the Asian
   session, 00:00-07:00 UTC): range_high / range_low.
2. During the trade window (by default London+NY, 07:00-22:00 UTC) it takes
   a breakout of that range:
     - close (or high) above range_high + buffer  -> long  (signal =  1)
     - close (or low)  below range_low  - buffer  -> short (signal = -1)
3. Every signal carries a hard stop-loss and a take-profit derived from ATR
   (falling back to the opposite range edge when ATR is not yet available).

All session hours are UTC and fully configurable via params. An
``avoid_asia`` option (default on) suppresses signals during the pure-Asian
hours even if the user widens the trade window earlier than the London open.

Contract: see BaseStrategy in base.py. Bars DataFrame columns are
time, open, high, low, close, volume. This module only computes signals;
it never places orders and never imports anything from ~/workspace/mt5-trader.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

try:  # package import (backend/app/strategies/...)
    from .base import BaseStrategy, atr, session_mask
except ImportError:  # direct module import (tests loading the file standalone)
    from base import BaseStrategy, atr, session_mask  # type: ignore

__all__ = ["SessionBreakoutStrategy"]


class SessionBreakoutStrategy(BaseStrategy):
    """Session high-low breakout (London / New York) with time filter."""

    name = "session_breakout"
    description = (
        "London/NY session breakout: build the Asian-session range, then "
        "trade the first break of its high/low during the London+NY window "
        "(UTC hours configurable, Asia session avoidable)."
    )

    default_params: Dict[str, Any] = {
        # --- range window (UTC hours, [start, end) ) -----------------------
        "range_start_hour": 0,     # Asian session start
        "range_end_hour": 7,       # range complete at the London open
        "min_range_bars": 3,       # need at least this many bars in the range
        # --- trade window (UTC hours, [start, end) ) -----------------------
        "trade_start_hour": 7,     # London open
        "trade_end_hour": 22,      # after the New York afternoon
        # --- session filter -------------------------------------------------
        "avoid_asia": True,        # no signals in pure-Asia hours (< 07:00)
        "asia_start_hour": 0,
        "asia_end_hour": 9,        # nominal Asia session end (UTC)
        "london_start_hour": 7,    # London overlap exempts 07:00-09:00
        # --- breakout rules -------------------------------------------------
        "buffer_price": 0.10,      # extra distance beyond the range edge
        "require_close_break": True,  # close must break; else use high/low
        "one_trade_per_day": True,    # only the first breakout of each day
        "allow_long": True,
        "allow_short": True,
        # --- range sanity filters -------------------------------------------
        "min_range_price": 0.0,    # skip ranges narrower than this (0 = off)
        "max_range_atr_mult": 0.0,  # skip ranges wider than mult*ATR (0 = off)
        # --- stop / target ----------------------------------------------------
        "atr_period": 14,
        "sl_atr_mult": 1.5,        # SL distance = mult * ATR (ATR mode)
        "tp_atr_mult": 3.0,        # TP distance = mult * ATR (ATR mode)
        "fallback_rr": 2.0,        # TP = rr * risk when SL uses range edge
    }

    # ------------------------------------------------------------------
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """Return a COPY of df with signal / sl_price / tp_price columns."""
        if df is None or len(df) == 0:
            return super().generate_signals(df)

        out = self.empty_signals(df)
        p = self.params

        times = pd.to_datetime(out["time"], errors="coerce")
        if times.isna().all():
            # Without usable timestamps there is no session to speak of.
            return self.finalize_signals(out)

        hours = pd.Series(times.dt.hour.values, index=out.index)
        days = pd.Series(times.dt.date.values, index=out.index)

        high = out["high"].astype(float)
        low = out["low"].astype(float)
        close = out["close"].astype(float)

        # --- range mask / trade mask -------------------------------------
        range_mask = session_mask(
            out, int(p["range_start_hour"]), int(p["range_end_hour"]))
        trade_mask = session_mask(
            out, int(p["trade_start_hour"]), int(p["trade_end_hour"]))

        if bool(p.get("avoid_asia", True)):
            asia_mask = session_mask(
                out, int(p["asia_start_hour"]), int(p["asia_end_hour"]))
            london_mask = session_mask(
                out, int(p["london_start_hour"]), 24)
            # Pure-Asia bars = in Asia session but before the London open.
            trade_mask = trade_mask & ~(asia_mask & ~london_mask)

        # Only bars at/after the range window's end may trade the range.
        after_range = hours >= (int(p["range_end_hour"]) % 24)
        if int(p["range_start_hour"]) % 24 > int(p["range_end_hour"]) % 24:
            # Overnight range window: bars before range_start are "after".
            after_range = after_range | (
                hours < (int(p["range_start_hour"]) % 24))
        trade_mask = trade_mask & after_range

        # --- per-day range high/low ---------------------------------------
        range_high = pd.Series(np.nan, index=out.index, dtype=float)
        range_low = pd.Series(np.nan, index=out.index, dtype=float)
        range_bars = pd.Series(0, index=out.index, dtype=int)
        for day, idx in days.groupby(days).groups.items():
            day_idx = list(idx)
            r_idx = [i for i in day_idx if bool(range_mask.loc[i])]
            if not r_idx:
                continue
            rh = float(high.loc[r_idx].max())
            rl = float(low.loc[r_idx].min())
            range_high.loc[day_idx] = rh
            range_low.loc[day_idx] = rl
            range_bars.loc[day_idx] = len(r_idx)

        atr_series = atr(out, int(p["atr_period"]))

        buffer_price = float(p["buffer_price"])
        require_close = bool(p["require_close_break"])
        one_per_day = bool(p["one_trade_per_day"])
        allow_long = bool(p["allow_long"])
        allow_short = bool(p["allow_short"])
        min_range = float(p["min_range_price"])
        max_range_atr = float(p["max_range_atr_mult"])
        sl_mult = float(p["sl_atr_mult"])
        tp_mult = float(p["tp_atr_mult"])
        fallback_rr = float(p["fallback_rr"])
        min_bars = int(p["min_range_bars"])

        signals = np.zeros(len(out), dtype=int)
        sl = np.full(len(out), np.nan)
        tp = np.full(len(out), np.nan)

        traded_days = set()
        day_values = days.values
        trade_values = trade_mask.values
        rh_values = range_high.values
        rl_values = range_low.values
        rb_values = range_bars.values
        atr_values = atr_series.values
        high_values = high.values
        low_values = low.values
        close_values = close.values

        for i in range(len(out)):
            if not trade_values[i]:
                continue
            day = day_values[i]
            if one_per_day and day in traded_days:
                continue
            if rb_values[i] < min_bars:
                continue
            rh, rl = rh_values[i], rl_values[i]
            if not (np.isfinite(rh) and np.isfinite(rl)) or rh <= rl:
                continue
            range_size = rh - rl
            if min_range > 0 and range_size < min_range:
                continue
            a = atr_values[i]
            atr_ok = a is not None and np.isfinite(a) and a > 0
            if max_range_atr > 0 and atr_ok and range_size > max_range_atr * a:
                continue  # abnormally wide range (news day) -> stand aside

            c = close_values[i]
            direction = 0
            if require_close:
                if c > rh + buffer_price:
                    direction = 1
                elif c < rl - buffer_price:
                    direction = -1
            else:
                if high_values[i] > rh + buffer_price:
                    direction = 1
                elif low_values[i] < rl - buffer_price:
                    direction = -1

            if direction == 1 and not allow_long:
                direction = 0
            elif direction == -1 and not allow_short:
                direction = 0
            if direction == 0:
                continue

            # --- hard SL / TP ------------------------------------------
            if atr_ok:
                s, t = self.sl_tp_from_atr(c, float(a), direction,
                                           sl_mult=sl_mult, tp_mult=tp_mult)
            else:
                # Fallback: SL just beyond the opposite range edge,
                # TP at fallback_rr times the resulting risk.
                if direction > 0:
                    s = rl - buffer_price
                    t = c + fallback_rr * (c - s) if c > s else np.nan
                else:
                    s = rh + buffer_price
                    t = c - fallback_rr * (s - c) if s > c else np.nan
            if not (np.isfinite(s) and s > 0):
                continue  # safety: never emit a signal without a hard SL
            if not np.isfinite(t):
                t = np.nan

            signals[i] = direction
            sl[i] = float(s)
            tp[i] = float(t) if np.isfinite(t) else np.nan
            traded_days.add(day)

        out["signal"] = signals
        out["sl_price"] = sl
        out["tp_price"] = tp
        return self.finalize_signals(out)

    # ------------------------------------------------------------------
    def on_tick(self, tick: dict, open_positions: list) -> List[dict]:
        """No trailing behaviour: exits are the fixed SL/TP set at entry.

        Kept explicit so the AutoTrader's manage_positions() pass is a
        well-defined no-op for this strategy.
        """
        return []
