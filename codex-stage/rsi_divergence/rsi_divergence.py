"""Regular RSI divergence with confirmed price pivots and hard ATR stops.

Bars must be in chronological order and represent closed candles. A strict
pivot at position p is evaluated only at p + pivot_right, using pivot_left
bars before it and pivot_right bars after it. RSI is sampled at the price
pivot, not at a separately detected oscillator pivot. Consecutive same-kind
pivots must be at most lookback bars apart (inclusive).

Bullish: a lower price low and higher RSI; bearish: a higher price high and
lower RSI. Signals belong to the confirmation bar, never the pivot bar.
The entry reference is that bar's close; an executor can act after it closes.
SL is sl_atr_mult * current ATR beyond the newer pivot's low/high. TP uses
risk_reward times entry-to-stop risk, or tp_atr_mult * current ATR when
tp_mode='atr'. Simultaneous opposing divergences are suppressed.

Normal app imports use the shared BaseStrategy and indicator library.
Standalone execution locates this project's backend without writing there.
Run ``python3 -B rsi_divergence.py`` for deterministic synthetic checks.
This module computes signals only; it never places orders.
"""
from __future__ import annotations

import sys
from numbers import Integral, Real
from pathlib import Path

import numpy as np
import pandas as pd

if __package__:
    from .base import BaseStrategy
    from ..indicators.library import atr, rsi
else:
    # Allow execution/import from this staging directory as well as backend.
    # Suppress bytecode writes while importing the read-only backend sources.
    _backend = next((p / "backend" for p in Path(__file__).resolve().parents
                     if (p / "backend/app/strategies/base.py").is_file()), None)
    _old_path = sys.path[:]
    _old_bytecode = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        if _backend is not None:
            sys.path.insert(0, str(_backend))
        from app.strategies.base import BaseStrategy
        from app.indicators.library import atr, rsi
    finally:
        sys.path[:] = _old_path
        sys.dont_write_bytecode = _old_bytecode


__all__ = ["RsiDivergenceStrategy", "DEFAULT_PARAMS", "PARAM_GRID"]

DEFAULT_PARAMS = {
    "rsi_period": 14,
    "pivot_left": 3,
    "pivot_right": 3,
    "lookback": 60,
    "atr_period": 14,
    "sl_atr_mult": 0.5,
    "tp_mode": "risk_reward",  # 'risk_reward' or 'atr'
    "risk_reward": 2.0,
    "tp_atr_mult": 3.0,
}

PARAM_GRID = {
    "rsi_period": [7, 14, 21],
    "pivot_left": [2, 3, 5],
    "pivot_right": [2, 3, 5],
    "lookback": [30, 60, 90],
    "atr_period": [14, 21],
    "sl_atr_mult": [0.5, 1.0, 1.5],
    "tp_mode": ["risk_reward", "atr"],
    "risk_reward": [1.5, 2.0, 3.0],
    "tp_atr_mult": [2.0, 3.0, 4.0],
}


class RsiDivergenceStrategy(BaseStrategy):
    """Compare consecutive confirmed highs/lows for regular RSI divergence.

    Inherits the constructor's magic/symbol semantics and the no-op on_tick
    hook. Periods, confirmation widths and lookback are positive integers;
    stop/target multiples are finite positive numbers. No RSI threshold is
    required. Equal price or RSI extremes do not qualify as divergence.
    """

    name = "rsi_divergence"
    description = "Confirmed regular RSI divergence with pivot ATR stops."
    default_params = DEFAULT_PARAMS.copy()
    param_grid = {key: values[:] for key, values in PARAM_GRID.items()}

    def __init__(self, magic_number: int, symbol: str = "XAUUSD",
                 params: dict | None = None):
        super().__init__(magic_number, symbol, params)
        for key in ("rsi_period", "pivot_left", "pivot_right", "lookback", "atr_period"):
            value = self.params[key]
            if isinstance(value, bool) or not isinstance(value, Integral) or value < 1:
                raise ValueError(f"{key} must be a positive integer")
        for key in ("sl_atr_mult", "risk_reward", "tp_atr_mult"):
            value = self.params[key]
            if (isinstance(value, bool) or not isinstance(value, Real)
                    or not np.isfinite(value) or value <= 0):
                raise ValueError(f"{key} must be finite and positive")
        if self.params["tp_mode"] not in ("atr", "risk_reward"):
            raise ValueError("tp_mode must be 'atr' or 'risk_reward'")

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """Return an independent signal frame, preserving row order and index.

        Empty/None input follows BaseStrategy. Nonempty frames require the
        six standard bar columns and finite, positive, consistent OHLC.
        Insufficient indicator or pivot history produces no signals.
        All calculations use positions, so duplicate index labels are safe.
        """
        if df is None or len(df) == 0:
            return super().generate_signals(df)
        required = ("time", "open", "high", "low", "close", "volume")
        missing = [key for key in required if key not in df.columns]
        if missing:
            raise ValueError(f"bars DataFrame missing columns: {missing}")
        prices = df.loc[:, ["open", "high", "low", "close"]].astype(float)
        values = prices.to_numpy()
        if not np.isfinite(values).all() or (values <= 0).any():
            raise ValueError("OHLC prices must be finite and positive")
        opens, highs, lows, closes = values.T
        if ((highs < np.maximum(opens, closes)).any()
                or (lows > np.minimum(opens, closes)).any()):
            raise ValueError("OHLC highs/lows must contain open and close")

        p = self.params
        momentum = rsi(prices, period=p["rsi_period"]).to_numpy()
        volatility = atr(prices, period=p["atr_period"]).to_numpy()
        left, right = p["pivot_left"], p["pivot_right"]
        signals = np.zeros(len(df), dtype=int)
        stops = np.full(len(df), np.nan)
        targets = np.full(len(df), np.nan)
        previous = {1: None, -1: None}

        for confirmed in range(left + right, len(df)):
            pivot = confirmed - right
            candidates = []
            for direction, extremes in ((1, lows), (-1, highs)):
                extreme = extremes[pivot]
                neighbors = np.concatenate((extremes[pivot - left:pivot],
                                            extremes[pivot + 1:confirmed + 1]))
                is_pivot = (np.all(extreme < neighbors) if direction == 1
                            else np.all(extreme > neighbors))
                if not is_pivot:
                    continue
                prior = previous[direction]
                previous[direction] = pivot
                if (prior is None or pivot - prior > p["lookback"]
                        or not np.isfinite(momentum[[prior, pivot]]).all()):
                    continue
                if (direction * (extreme - extremes[prior]) < 0
                        and direction * (momentum[pivot] - momentum[prior]) > 0):
                    candidates.append((direction, extreme))

            current_atr = volatility[confirmed]
            if len(candidates) != 1 or not np.isfinite(current_atr) or current_atr <= 0:
                continue
            direction, extreme = candidates[0]
            entry = closes[confirmed]
            stop = extreme - direction * p["sl_atr_mult"] * current_atr
            risk = direction * (entry - stop)
            distance = (risk * p["risk_reward"] if p["tp_mode"] == "risk_reward"
                        else current_atr * p["tp_atr_mult"])
            target = entry + direction * distance
            if (not np.isfinite([stop, risk, target]).all() or stop <= 0
                    or target <= 0 or risk <= 0 or direction * (target - entry) <= 0):
                continue
            signals[confirmed], stops[confirmed], targets[confirmed] = direction, stop, target

        out = self.empty_signals(df)
        out["signal"], out["sl_price"], out["tp_price"] = signals, stops, targets
        return self.finalize_signals(out)


def _self_test() -> None:
    """Exercise actual indicators, crafted divergences and prefix invariance."""
    def bars(close: np.ndarray) -> pd.DataFrame:
        return pd.DataFrame({
            "time": pd.date_range("2026-01-01", periods=len(close), freq="5min"),
            "open": close, "high": close + 0.5, "low": close - 0.5,
            "close": close, "volume": np.full(len(close), 100.0),
        }, index=pd.Index(np.arange(len(close)) * 3 + 10, name="bar"))

    close = np.concatenate([
        2030 + 0.2 * np.sin(np.arange(40)),
        np.linspace(2030, 2000, 16)[1:],
        np.linspace(2000, 2014, 8)[1:],
        np.linspace(2014, 1998, 25)[1:],
        np.linspace(1998, 2010, 8)[1:],
    ])
    params = dict(rsi_period=7, atr_period=7, pivot_left=2, pivot_right=2,
                  lookback=50, sl_atr_mult=0.5, risk_reward=2.0)
    first, second, confirmation = 54, 85, 87
    for direction in (1, -1):
        df = bars(close if direction == 1 else 4060 - close)
        original = df.copy(deep=True)
        momentum = rsi(df, period=7)
        assert direction * (momentum.iloc[second] - momentum.iloc[first]) > 0
        for mode in ("risk_reward", "atr"):
            strategy = RsiDivergenceStrategy(73001, params={**params, "tp_mode": mode})
            out = strategy.generate_signals(df)
            pd.testing.assert_frame_equal(df, original)
            assert out is not df
            assert out["signal"].iloc[confirmation] == direction, "crafted divergence missing"
            assert (out["signal"].iloc[second:confirmation] == 0).all(), "early pivot signal"
            assert out.index.equals(df.index)
            assert pd.api.types.is_integer_dtype(out["signal"])
            assert set(out["signal"].unique()) <= {-1, 0, 1}
            assert out.loc[out.signal == 0, ["sl_price", "tp_price"]].isna().all().all()
            entry = df.close.iloc[confirmation]
            volatility = atr(df, period=7).iloc[confirmation]
            extreme = (df.low if direction == 1 else df.high).iloc[second]
            expected_sl = extreme - direction * params["sl_atr_mult"] * volatility
            np.testing.assert_allclose(out.sl_price.iloc[confirmation], expected_sl)
            distance = (abs(entry - expected_sl) * params["risk_reward"]
                        if mode == "risk_reward" else 3.0 * volatility)
            np.testing.assert_allclose(out.tp_price.iloc[confirmation], entry + direction * distance)
            trades = out.loc[out.signal != 0]
            assert ((trades.close - trades.sl_price) * trades.signal > 0).all()
            assert ((trades.tp_price - trades.close) * trades.signal > 0).all()
            # Every prefix must produce identical history, including SL/TP.
            for end in range(1, len(df) + 1):
                pd.testing.assert_frame_equal(strategy.generate_signals(df.iloc[:end]), out.iloc[:end])
            assert strategy.on_tick({}, []) == []
        expired = RsiDivergenceStrategy(1, params={**params, "lookback": 20})
        assert expired.generate_signals(df).signal.iloc[confirmation] == 0

    strategy = RsiDivergenceStrategy(1)
    for empty in (None, bars(np.array([], dtype=float))):
        out = strategy.generate_signals(empty)
        assert out.empty and {"signal", "sl_price", "tp_price"} <= set(out)
    flat = strategy.generate_signals(bars(np.full(100, 2000.0)))
    assert (flat.signal == 0).all(), "equal/flat pivots must not trade"
    rng = np.random.default_rng(42)
    random_bars = bars(2000 + np.cumsum(rng.normal(0, 2, 250)))
    result = strategy.generate_signals(random_bars)
    for end in (13, 50, 125, 249):
        pd.testing.assert_frame_equal(strategy.generate_signals(random_bars.iloc[:end]), result.iloc[:end])
    duplicate_index = random_bars.copy()
    duplicate_index.index = np.zeros(len(duplicate_index), dtype=int)
    positional = strategy.generate_signals(duplicate_index)
    pd.testing.assert_frame_equal(positional.reset_index(drop=True), result.reset_index(drop=True))
    for bad in ({"pivot_right": 0}, {"lookback": 1.5}, {"sl_atr_mult": -1},
                {"risk_reward": np.nan}, {"tp_mode": "unknown"}):
        try:
            RsiDivergenceStrategy(1, params=bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid params accepted: {bad}")
    print("PASS: bullish/bearish divergence, confirmation timing, ATR stops, both TP modes,")
    print("      prefix invariance, copy/index contract, empty/flat/random data, validation.")


if __name__ == "__main__":
    _self_test()
