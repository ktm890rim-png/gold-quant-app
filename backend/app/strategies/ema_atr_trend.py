"""EMA trend-tracking strategy with ATR stop / take-profit (XAUUSD).

Logic
-----
Trend-following entries on an EMA(fast) / EMA(slow) crossover, confirmed by
price position and (optionally) the slow-EMA slope:

- LONG  (signal =  1): EMA_fast crosses ABOVE EMA_slow on this bar,
  close > EMA_slow, and EMA_slow is not falling (slope filter).
- SHORT (signal = -1): EMA_fast crosses BELOW EMA_slow on this bar,
  close < EMA_slow, and EMA_slow is not rising (slope filter).

Risk levels are volatility-scaled with ATR at the signal bar's close:

- Long : SL = close - sl_atr_mult * ATR,  TP = close + tp_atr_mult * ATR
- Short: SL = close + sl_atr_mult * ATR,  TP = close - tp_atr_mult * ATR

Every signal therefore always carries a hard stop-loss (project safety
rule); ``BaseStrategy.finalize_signals`` additionally zeroes any signal row
whose SL is missing/invalid, so a signalless-SL order can never escape.

Position management (``on_tick``)
---------------------------------
For this strategy's own positions only (magic isolation), ``on_tick``
implements breakeven + ATR trailing:

- Once unrealised profit reaches ``breakeven_atr_mult * ATR``, the stop is
  moved to entry +/- a small buffer (``breakeven_buffer_atr * ATR``).
- Once profit reaches ``trail_activation_atr * ATR``, the stop trails the
  current price at ``trail_atr_mult * ATR`` distance.
- Stops only ever move in the favourable direction, and only when the
  improvement exceeds a minimum step, to avoid modify-spam.

The ATR used by ``on_tick`` comes from, in order: ``tick['atr']`` if the
caller supplies it, the last ATR computed by ``generate_signals`` on this
instance, or nothing (trailing is then skipped for that tick — fail-safe,
never a guessed stop).

This module only computes signals / stop-modify intents. It never places
orders and never imports anything from ~/workspace/mt5-trader.
"""
from __future__ import annotations

from typing import Any, List, Optional

import numpy as np
import pandas as pd

try:  # package import (normal use inside backend/app)
    from .base import BaseStrategy, atr as _atr, ema as _ema
except ImportError:  # pragma: no cover - direct file loading in tests
    from base import BaseStrategy, atr as _atr, ema as _ema  # type: ignore

__all__ = ["EmaAtrTrendStrategy", "DEFAULT_PARAMS", "PARAM_GRID"]


DEFAULT_PARAMS: dict = {
    # EMA periods (bars). fast < slow is enforced at runtime.
    "ema_fast": 20,
    "ema_slow": 50,
    # ATR period (bars) for stop / take-profit / trailing distances.
    "atr_period": 14,
    # Stop-loss distance = sl_atr_mult * ATR (hard SL, always set).
    "sl_atr_mult": 2.0,
    # Take-profit distance = tp_atr_mult * ATR (default R:R = 1 : 1.5).
    "tp_atr_mult": 3.0,
    # Require close on the trend side of EMA_slow (True) or accept a bare
    # crossover (False).
    "require_trend_filter": True,
    # Require EMA_slow slope to agree with the trade direction.
    "use_slope_filter": True,
    # Bars over which the EMA_slow slope is measured.
    "slope_lookback": 3,
    # Skip signals when ATR is below this (dead / illiquid market guard).
    # 0.0 disables the guard. Units are price (XAUUSD dollars).
    "min_atr": 0.0,
    # --- on_tick trailing / breakeven -------------------------------------
    # Trailing distance = trail_atr_mult * ATR behind the current price.
    "trail_atr_mult": 2.0,
    # Profit (in ATR multiples) required before trailing activates.
    "trail_activation_atr": 1.0,
    # Profit (in ATR multiples) required before breakeven engages.
    # 0.0 disables breakeven.
    "breakeven_atr": 1.0,
    # Breakeven stop offset beyond entry, in ATR multiples.
    "breakeven_buffer_atr": 0.1,
    # Minimum favourable SL improvement (price units) before a modify
    # action is emitted; avoids spamming the executor with dust moves.
    "trail_min_step": 0.05,
}

PARAM_GRID: dict = {
    "ema_fast": [10, 20, 30],
    "ema_slow": [40, 50, 100],
    "atr_period": [14],
    "sl_atr_mult": [1.5, 2.0, 2.5],
    "tp_atr_mult": [2.0, 3.0, 4.0],
}


class EmaAtrTrendStrategy(BaseStrategy):
    """EMA(fast/slow) crossover trend strategy with ATR risk levels."""

    name = "ema_atr_trend"
    description = (
        "EMA trend tracking: long/short on EMA fast/slow crossover "
        "confirmed by price vs slow EMA and slow-EMA slope; stop-loss and "
        "take-profit scaled by ATR; breakeven + ATR trailing on tick."
    )
    default_params = dict(DEFAULT_PARAMS)
    param_grid = dict(PARAM_GRID)

    def __init__(self, magic_number: int, symbol: str = "XAUUSD",
                 params: Optional[dict] = None):
        super().__init__(magic_number, symbol=symbol, params=params)
        # Last ATR seen by generate_signals(); used as the on_tick
        # trailing yardstick when the tick itself carries no ATR.
        self._last_atr: Optional[float] = None

    # ------------------------------------------------------------------
    # Signals
    # ------------------------------------------------------------------
    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """Return a COPY of df with signal / sl_price / tp_price columns.

        signal is 1 / -1 only on the crossover bar itself (event style,
        matching the backtest engine's next-bar-open execution and the
        AutoTrader's last-bar-only rule); 0 everywhere else, including the
        warm-up region where EMA_slow or ATR is not yet defined.
        """
        if df is None or len(df) == 0:
            return super().generate_signals(df)

        out = df.copy()
        out["signal"] = 0
        out["sl_price"] = np.nan
        out["tp_price"] = np.nan

        required = {"open", "high", "low", "close"}
        if not required.issubset(set(out.columns)):
            return self.finalize_signals(out)

        fast = int(self.get_param("ema_fast", DEFAULT_PARAMS["ema_fast"]))
        slow = int(self.get_param("ema_slow", DEFAULT_PARAMS["ema_slow"]))
        atr_period = int(self.get_param("atr_period",
                                        DEFAULT_PARAMS["atr_period"]))
        # Enforce a sane ordering even if a caller/grid passes fast >= slow.
        if fast < 1:
            fast = 1
        if slow <= fast:
            slow = fast + 1
        if atr_period < 1:
            atr_period = 1

        sl_mult = float(self.get_param("sl_atr_mult",
                                       DEFAULT_PARAMS["sl_atr_mult"]))
        tp_mult = float(self.get_param("tp_atr_mult",
                                       DEFAULT_PARAMS["tp_atr_mult"]))
        require_trend = bool(self.get_param(
            "require_trend_filter", DEFAULT_PARAMS["require_trend_filter"]))
        use_slope = bool(self.get_param(
            "use_slope_filter", DEFAULT_PARAMS["use_slope_filter"]))
        slope_lookback = max(1, int(self.get_param(
            "slope_lookback", DEFAULT_PARAMS["slope_lookback"])))
        min_atr = float(self.get_param("min_atr", DEFAULT_PARAMS["min_atr"]))

        close = out["close"].astype(float)
        ema_fast = _ema(close, fast)
        ema_slow = _ema(close, slow)
        atr_series = _atr(out, atr_period)

        if len(out) and atr_series.notna().any():
            last_valid = atr_series.dropna()
            if len(last_valid):
                self._last_atr = float(last_valid.iloc[-1])

        # Crossover events: compare fast/slow relationship bar-over-bar.
        above = ema_fast > ema_slow
        cross_up = above & (~above.shift(1, fill_value=False))
        cross_dn = (~above) & (above.shift(1, fill_value=False))

        # A crossover is only meaningful once both EMAs existed on the
        # previous bar as well (no signals out of the warm-up region).
        warmed = ema_fast.notna() & ema_slow.notna() \
            & ema_fast.shift(1).notna() & ema_slow.shift(1).notna() \
            & atr_series.notna() & (atr_series > 0)
        if min_atr > 0:
            warmed = warmed & (atr_series >= min_atr)

        long_sig = cross_up & warmed
        short_sig = cross_dn & warmed

        if require_trend:
            long_sig = long_sig & (close > ema_slow)
            short_sig = short_sig & (close < ema_slow)

        if use_slope:
            slope = ema_slow - ema_slow.shift(slope_lookback)
            long_sig = long_sig & (slope >= 0)
            short_sig = short_sig & (slope <= 0)

        long_idx = out.index[long_sig.fillna(False)]
        short_idx = out.index[short_sig.fillna(False)]

        for idx in long_idx:
            sl, tp = self.sl_tp_from_atr(float(close.loc[idx]),
                                         float(atr_series.loc[idx]),
                                         direction=1,
                                         sl_mult=sl_mult, tp_mult=tp_mult)
            if np.isfinite(sl):
                out.loc[idx, "signal"] = 1
                out.loc[idx, "sl_price"] = sl
                out.loc[idx, "tp_price"] = tp

        for idx in short_idx:
            sl, tp = self.sl_tp_from_atr(float(close.loc[idx]),
                                         float(atr_series.loc[idx]),
                                         direction=-1,
                                         sl_mult=sl_mult, tp_mult=tp_mult)
            if np.isfinite(sl):
                out.loc[idx, "signal"] = -1
                out.loc[idx, "sl_price"] = sl
                out.loc[idx, "tp_price"] = tp

        return self.finalize_signals(out)

    # ------------------------------------------------------------------
    # Tick-level position management: breakeven + ATR trailing stop
    # ------------------------------------------------------------------
    def _tick_atr(self, tick: dict) -> Optional[float]:
        """Resolve the ATR yardstick for on_tick (see module docstring)."""
        for key in ("atr", "atr_value"):
            val = tick.get(key) if isinstance(tick, dict) else None
            if val is not None:
                try:
                    val = float(val)
                except (TypeError, ValueError):
                    continue
                if np.isfinite(val) and val > 0:
                    return val
        if self._last_atr is not None and np.isfinite(self._last_atr) \
                and self._last_atr > 0:
            return float(self._last_atr)
        return None

    @staticmethod
    def _position_direction(pos: dict) -> int:
        """Normalise a position dict's direction to 1 (long) / -1 (short)."""
        raw = pos.get("direction", pos.get("type", pos.get("side")))
        if isinstance(raw, str):
            r = raw.strip().lower()
            if r in ("buy", "long", "bid", "0"):
                return 1
            if r in ("sell", "short", "ask", "1"):
                return -1
            return 0
        if raw is not None:
            try:
                v = float(raw)
            except (TypeError, ValueError):
                return 0
            # MT5: POSITION_TYPE_BUY = 0, POSITION_TYPE_SELL = 1.
            if "type" in pos and v in (0.0, 1.0):
                return 1 if v == 0.0 else -1
            if v > 0:
                return 1
            if v < 0:
                return -1
        return 0

    @staticmethod
    def _first_float(pos: dict, keys) -> Optional[float]:
        for key in keys:
            val = pos.get(key)
            if val is not None:
                try:
                    val = float(val)
                except (TypeError, ValueError):
                    continue
                if np.isfinite(val):
                    return val
        return None

    def on_tick(self, tick: dict, open_positions: list) -> List[dict]:
        """Breakeven + ATR trailing stop-modify actions for own positions.

        Returns a list of standard modify_sl action dicts (see
        BaseStrategy.modify_sl_action). Positions belonging to other
        magics, positions without a resolvable entry/current price, and
        ticks without a usable ATR produce no actions (fail-safe).
        """
        actions: List[dict] = []
        if not tick or not open_positions:
            return actions

        atr_value = self._tick_atr(tick)
        if atr_value is None:
            return actions

        trail_mult = float(self.get_param(
            "trail_atr_mult", DEFAULT_PARAMS["trail_atr_mult"]))
        activation = float(self.get_param(
            "trail_activation_atr", DEFAULT_PARAMS["trail_activation_atr"]))
        be_mult = float(self.get_param(
            "breakeven_atr", DEFAULT_PARAMS["breakeven_atr"]))
        be_buffer = float(self.get_param(
            "breakeven_buffer_atr", DEFAULT_PARAMS["breakeven_buffer_atr"]))
        min_step = float(self.get_param(
            "trail_min_step", DEFAULT_PARAMS["trail_min_step"]))

        bid = tick.get("bid")
        ask = tick.get("ask")
        last = tick.get("last", tick.get("price", tick.get("close")))
        try:
            bid = float(bid) if bid is not None else None
        except (TypeError, ValueError):
            bid = None
        try:
            ask = float(ask) if ask is not None else None
        except (TypeError, ValueError):
            ask = None
        try:
            last = float(last) if last is not None else None
        except (TypeError, ValueError):
            last = None

        for pos in self.own_positions(open_positions):
            direction = self._position_direction(pos)
            if direction == 0:
                continue
            entry = self._first_float(
                pos, ("open_price", "entry_price", "price_open", "price"))
            if entry is None or entry <= 0:
                continue
            cur_sl = self._first_float(pos, ("sl", "sl_price", "stop_loss"))
            cur_tp = self._first_float(pos, ("tp", "tp_price", "take_profit"))

            # Price the position would be closed at right now.
            if direction > 0:
                price = bid if bid is not None else last
            else:
                price = ask if ask is not None else last
            if price is None or not np.isfinite(price) or price <= 0:
                continue

            profit = (price - entry) * direction
            candidate: Optional[float] = None
            reason_parts: List[str] = []

            # Breakeven: lock in entry +/- buffer once profit qualifies.
            if be_mult > 0 and profit >= be_mult * atr_value:
                be_sl = entry + direction * be_buffer * atr_value
                candidate = be_sl
                reason_parts.append("breakeven")

            # ATR trailing: stop follows price at trail_mult * ATR.
            if profit >= activation * atr_value:
                trail_sl = price - direction * trail_mult * atr_value
                if candidate is None:
                    candidate = trail_sl
                elif direction > 0:
                    candidate = max(candidate, trail_sl)
                else:
                    candidate = min(candidate, trail_sl)
                reason_parts.append("atr_trailing")

            if candidate is None or not np.isfinite(candidate) \
                    or candidate <= 0:
                continue

            # Stops only move favourably, and only by a meaningful step.
            if cur_sl is not None and cur_sl > 0:
                improvement = (candidate - cur_sl) * direction
                if improvement < min_step:
                    continue
            else:
                # No existing SL recorded: setting one is always warranted
                # once breakeven/trailing has a candidate (hard-SL rule).
                if profit < 0:
                    continue

            # Never trail a long stop above the current price (or a short
            # stop below it) — that would close the position immediately
            # for a reason other than the intended exit.
            if direction > 0 and candidate >= price:
                continue
            if direction < 0 and candidate <= price:
                continue

            actions.append(self.modify_sl_action(
                pos, new_sl=float(candidate), new_tp=cur_tp,
                reason=("ema_atr_trend:" + "+".join(reason_parts)
                        + f" atr={atr_value:.2f} profit={profit:.2f}"),
            ))

        return actions
