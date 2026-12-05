"""MA Cross (双均线交叉) — faithful port of the owner's existing strategy.

Source (read-only reference, NOT imported):
    ~/workspace/mt5-trader/strategies/ma_cross.py  ->  class MACrossStrategy

Old logic, transcribed unchanged:
    - SMA(fast) / SMA(slow) on close. Old defaults: fast=10, slow=30.
    - fast crosses UP through slow   -> buy signal.
    - fast crosses DOWN through slow -> sell signal.
    - Crossover test is exactly the old one: previous bar fast <= slow
      (resp. >=) and current bar fast > slow (resp. <). The "previous"
      SMAs are computed on closes[:-1], which is identical to shifting the
      rolling SMA series by one bar.
    - Warm-up: the old on_bar() required len(history) >= slow + 2 before
      it could signal, i.e. the first possible signal bar (0-based) is
      index slow + 1. Preserved here as an explicit mask.
    - The old on_bar_close_check() returned [] (no active closing; exits
      were left to SL/TP). Same here: on_tick stays the base no-op.

DEVIATIONS FROM THE OLD FILE (new-app contract — flagged, not silent):
    1. The old Signal carried volume=0.1. NOT carried over: in this app
       lot sizing belongs to RiskManager / the executor, and the project
       hard cap is 0.03 lots, so a 0.1 default would contradict the
       safety rules. DEFAULT_PARAMS therefore contains fast/slow only
       (plus the SL/TP additions below).
    2. The old strategy emitted NO stop-loss / take-profit (sl_pips=0,
       i.e. "use the old risk manager's defaults"). This app's contract
       requires a hard SL on every signal, so ATR-based levels are added:
       SL = close -/+ sl_atr_mult * ATR(atr_period),
       TP = close +/- tp_atr_mult * ATR(atr_period),
       with sl_atr_mult=2.0 / tp_atr_mult=3.0 / atr_period=14 — the same
       defaults as the sibling ema_atr_trend strategy. THESE NUMBERS ARE
       NOT FROM THE OLD FILE; the old file has no SL/TP values at all.

This module only computes signals. It never places orders and never
imports anything from ~/workspace/mt5-trader.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

try:  # package import (normal use inside backend/app)
    from .base import BaseStrategy, atr as _atr
except ImportError:  # pragma: no cover - direct file loading in tests
    from base import BaseStrategy, atr as _atr  # type: ignore

__all__ = ["MACrossStrategy", "DEFAULT_PARAMS", "PARAM_GRID"]


# Defaults from the old file: fast=10, slow=30 (its p("fast", 10) /
# p("slow", 30)). sl/tp/atr entries are new-app additions — see docstring.
DEFAULT_PARAMS: dict = {
    "fast": 10,
    "slow": 30,
    # --- new-app additions (NOT in the old file) -------------------------
    "atr_period": 14,
    "sl_atr_mult": 2.0,
    "tp_atr_mult": 3.0,
}

# New-app mining grid (the old file had no parameter grid).
PARAM_GRID: dict = {
    "fast": [5, 10, 20],
    "slow": [30, 50, 100],
    "sl_atr_mult": [1.5, 2.0, 2.5],
    "tp_atr_mult": [2.0, 3.0, 4.0],
}


class MACrossStrategy(BaseStrategy):
    """Dual simple-moving-average crossover (port of the old MACross)."""

    name = "ma_cross"
    description = ("双均线交叉（移植自旧 Luna 体系 ma_cross）："
                   "SMA 快线下/上穿慢线出信号，ATR 硬止损。")
    default_params = DEFAULT_PARAMS

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        if df is None or len(df) == 0:
            return super().generate_signals(df)

        fast = int(self.get_param("fast", DEFAULT_PARAMS["fast"]))
        slow = int(self.get_param("slow", DEFAULT_PARAMS["slow"]))
        atr_period = int(self.get_param("atr_period",
                                        DEFAULT_PARAMS["atr_period"]))
        sl_mult = float(self.get_param("sl_atr_mult",
                                       DEFAULT_PARAMS["sl_atr_mult"]))
        tp_mult = float(self.get_param("tp_atr_mult",
                                       DEFAULT_PARAMS["tp_atr_mult"]))
        if fast < 1 or slow < 2:
            return self.finalize_signals(self.empty_signals(df))

        out = self.empty_signals(df)
        close = df["close"].astype(float)

        # Rolling SMA == the old _sma(closes, n) / _sma(closes[:-1], n)
        # pair once shifted by one bar.
        sma_fast = close.rolling(window=fast, min_periods=fast).mean()
        sma_slow = close.rolling(window=slow, min_periods=slow).mean()
        prev_fast = sma_fast.shift(1)
        prev_slow = sma_slow.shift(1)

        cross_up = (prev_fast <= prev_slow) & (sma_fast > sma_slow)
        cross_dn = (prev_fast >= prev_slow) & (sma_fast < sma_slow)

        # Old warm-up: len(history) >= slow + 2  <=>  bar index >= slow + 1.
        warm = pd.Series(np.arange(len(df)) >= slow + 1, index=df.index)

        signal = pd.Series(0, index=df.index, dtype=int)
        signal[cross_up & warm] = 1
        signal[cross_dn & warm] = -1
        out["signal"] = signal

        atr_s = _atr(df, atr_period)
        long_sig = out["signal"] == 1
        short_sig = out["signal"] == -1
        out.loc[long_sig, "sl_price"] = close - sl_mult * atr_s
        out.loc[long_sig, "tp_price"] = close + tp_mult * atr_s
        out.loc[short_sig, "sl_price"] = close + sl_mult * atr_s
        out.loc[short_sig, "tp_price"] = close - tp_mult * atr_s

        # finalize_signals zeroes any signal whose SL came out NaN
        # (e.g. ATR not yet available) — hard-SL safety rule.
        return self.finalize_signals(out)
