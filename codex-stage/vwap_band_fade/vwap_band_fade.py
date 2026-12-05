"""Fade close-price re-entry into daily VWAP +/- k * ATR bands.

Signals are known at the re-entry bar's close. A previous close strictly
outside its band followed by a close inside the current bands triggers a
fade, only while VWAP is still ahead of the trade. TP is fixed at that
bar's VWAP; SL is close - direction * sl_atr_mult * ATR. Daily VWAP and
ATR come from the app's shared indicator library, with no future data.

Inputs must be chronologically ordered bars with datetime-compatible
``time`` values. Calendar sessions follow the time column's timezone.
Run ``python3 vwap_band_fade.py`` for the synthetic-data self-test.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

try:
    from app.strategies.base import BaseStrategy
except ModuleNotFoundError as exc:
    if exc.name != "app":
        raise
    # Permit direct execution from codex-stage without copying app code.
    # Normal deployment under backend/app needs no path adjustment.
    import sys
    from pathlib import Path

    for parent in Path(__file__).resolve().parents:
        backend = parent / "backend"
        if (backend / "app" / "strategies" / "base.py").is_file():
            sys.path.insert(0, str(backend))
            break
    else:
        raise ImportError("Put the gold-quant-app backend directory on PYTHONPATH") from exc
    from app.strategies.base import BaseStrategy

from app.indicators.library import atr, vwap

__all__ = ["VwapBandFadeStrategy", "DEFAULT_PARAMS", "PARAM_GRID"]

DEFAULT_PARAMS = {
    "atr_period": 14,
    "k": 2.0,
    "sl_atr_mult": 1.5,
}

PARAM_GRID = {
    "atr_period": [10, 14, 20],
    "k": [1.5, 2.0, 2.5],
    "sl_atr_mult": [1.0, 1.5, 2.0],
}


class VwapBandFadeStrategy(BaseStrategy):
    """Daily VWAP band fade with an ATR hard stop on every signal.

    Constructor matches BaseStrategy: (magic_number, symbol='XAUUSD',
    params=None). Parameters override DEFAULT_PARAMS; ``k`` is the band
    width in ATR units. No position or trailing-stop state is maintained.
    """

    name = "vwap_band_fade"
    description = "Fade ATR-band re-entry toward daily VWAP with an ATR hard stop."
    default_params = DEFAULT_PARAMS
    param_grid = PARAM_GRID

    def __init__(self, magic_number: int, symbol: str = "XAUUSD",
                 params: dict | None = None):
        super().__init__(magic_number=magic_number, symbol=symbol, params=params)
        period = self.params["atr_period"]
        if (isinstance(period, (bool, np.bool_))
                or not isinstance(period, (int, np.integer)) or period < 1):
            raise ValueError("atr_period must be a positive integer")
        for key in ("k", "sl_atr_mult"):
            value = float(self.params[key])
            if not np.isfinite(value) or value <= 0:
                raise ValueError(f"{key} must be finite and positive")
            self.params[key] = value

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        """Return a copy with integer signal and fixed sl_price/tp_price.

        Long: previous close < previous lower band, then lower <= close
        < VWAP. Short is symmetric. An excursion cannot carry across a
        calendar-date boundary. Warm-up and invalid indicator values do
        not produce signals; inactive SL/TP values remain NaN.
        """
        if df is None or len(df) == 0:
            return super().generate_signals(df)
        required = ("time", "open", "high", "low", "close", "volume")
        missing = [column for column in required if column not in df.columns]
        if missing:
            raise ValueError(f"bars DataFrame missing columns: {missing}")
        times = pd.to_datetime(df["time"])
        if times.isna().any() or not times.is_monotonic_increasing:
            raise ValueError("time must contain valid, chronologically ordered timestamps")

        out = self.empty_signals(df)
        # Convert a separate frame so the caller's columns and dtypes survive.
        bars = df.loc[:, required].copy()
        bars["time"] = times
        for column in required[1:]:
            bars[column] = bars[column].astype(float)
        close = bars["close"]
        volatility = atr(bars, period=self.params["atr_period"])
        target = vwap(bars)
        lower = target - self.params["k"] * volatility
        upper = target + self.params["k"] * volatility
        session = times.dt.date
        same_session = session.eq(session.shift(1))
        valid = (np.isfinite(close) & np.isfinite(target)
                 & np.isfinite(volatility) & (volatility > 0)
                 & (close > 0) & (target > 0))
        ready = valid & valid.shift(1, fill_value=False) & same_session
        long = (ready & (close.shift(1) < lower.shift(1))
                & (close >= lower) & (close < target))
        short = (ready & (close.shift(1) > upper.shift(1))
                 & (close <= upper) & (close > target))
        out.loc[long, "signal"] = 1
        out.loc[short, "signal"] = -1
        stop = close - out["signal"] * self.params["sl_atr_mult"] * volatility
        active = (out["signal"] != 0) & np.isfinite(stop) & (stop > 0)
        out.loc[~active, "signal"] = 0
        out.loc[active, "sl_price"] = stop[active]
        out.loc[active, "tp_price"] = target[active]
        return self.finalize_signals(out)


if __name__ == "__main__":
    # Deterministic excursions in both directions after ATR warm-up.
    close = np.array([2000.0] * 40 + [1994, 1999, 2000, 2006, 2001, 2000])
    bars = pd.DataFrame({
        "time": pd.date_range("2026-01-05 08:00", periods=len(close), freq="min"),
        "open": close,
        "high": close + 0.5,
        "low": close - 0.5,
        "close": close,
        "volume": np.full(len(close), 100.0),
    }, index=pd.Index(np.arange(len(close)) * 3, name="bar"))
    original = bars.copy(deep=True)
    strategy = VwapBandFadeStrategy(magic_number=91005)
    result = strategy.generate_signals(bars)
    pd.testing.assert_frame_equal(bars, original)
    assert result is not bars
    assert set(result["signal"].unique()) == {-1, 0, 1}
    assert pd.api.types.is_integer_dtype(result["signal"])
    assert result["signal"].iloc[41] == 1
    assert result["signal"].iloc[44] == -1
    assert (result["signal"].iloc[[40, 43]] == 0).all()
    active = result["signal"] != 0
    direction = result.loc[active, "signal"]
    entry = result.loc[active, "close"]
    assert np.isfinite(result.loc[active, ["sl_price", "tp_price"]]).all().all()
    assert (result.loc[active, "sl_price"] > 0).all()
    assert ((entry - result.loc[active, "sl_price"]) * direction > 0).all()
    assert ((result.loc[active, "tp_price"] - entry) * direction > 0).all()
    np.testing.assert_allclose(result.loc[active, "tp_price"], vwap(bars)[active])
    np.testing.assert_allclose(
        (entry - result.loc[active, "sl_price"]) * direction,
        strategy.params["sl_atr_mult"] * atr(
            bars, period=strategy.params["atr_period"])[active],
    )
    assert result.loc[~active, ["sl_price", "tp_price"]].isna().all().all()
    pd.testing.assert_frame_equal(
        strategy.generate_signals(bars.iloc[:43]), result.iloc[:43])
    zero_volume = bars.assign(volume=0.0)
    pd.testing.assert_frame_equal(
        strategy.generate_signals(zero_volume)[["signal", "sl_price", "tp_price"]],
        result[["signal", "sl_price", "tp_price"]],
    )
    next_day = bars.copy()
    next_day.loc[next_day.index[41:], "time"] += pd.Timedelta(days=1)
    assert strategy.generate_signals(next_day)["signal"].iloc[41] == 0
    assert strategy.generate_signals(bars.iloc[:0]).empty
    assert strategy.generate_signals(None).empty
    assert strategy.on_tick({}, []) == []
    print(f"Self-test passed: {len(result)} bars, {active.sum()} signals (long and short).")
