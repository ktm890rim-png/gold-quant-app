"""Backtest engine tests for gold-quant-app.

Covers backend/app/backtest/engine.py ``run_backtest``:

* the EMA/ATR trend strategy runs end-to-end on synthetic trending data
  and produces at least one completed trade;
* the metrics dict carries every key promised by the shared contract;
* the equity curve has exactly one mark-to-market point per input bar
  (the engine's documented behaviour) and its final point reconciles
  with the metrics;
* every trade record carries ``pnl`` and ``exit_reason`` (plus the rest
  of the contract fields);
* PnL arithmetic matches the contract formula
  ``price_diff * contract_size * lot - cost_per_trade`` on a fully
  deterministic hand-built scenario;
* the conservative intrabar rule holds: when one bar touches both SL
  and TP, the stop-loss wins;
* the hard-SL safety rule holds in backtests too: a signal without a
  valid stop-loss never becomes a trade;
* empty input returns the sane empty result instead of raising.

Runnable both ways:

    python3 -m pytest tests/test_backtest.py
    python3 tests/test_backtest.py        # plain-python fallback runner

Only pandas / numpy / stdlib are used.
"""
from __future__ import annotations

import os
import sys

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Import bootstrap: make ``app`` importable no matter where pytest/python
# is invoked from (project root, tests/ dir, anywhere else).
# ---------------------------------------------------------------------------
_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(_HERE)
_BACKEND = os.path.join(_PROJECT_ROOT, "backend")
for _p in (_BACKEND, _PROJECT_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.backtest.engine import run_backtest  # noqa: E402
from app.strategies.ema_atr_trend import EmaAtrTrendStrategy  # noqa: E402

METRIC_KEYS = {
    "initial_balance",
    "final_equity",
    "total_return_pct",
    "max_drawdown_pct",
    "win_rate_pct",
    "profit_factor",
    "sharpe",
    "trades",
    "avg_win",
    "avg_loss",
}

TRADE_KEYS = {
    "entry_time",
    "exit_time",
    "action",
    "entry_price",
    "exit_price",
    "lot",
    "pnl",
    "exit_reason",
}

VALID_EXIT_REASONS = {"sl", "tp", "signal_reverse", "end_of_data"}


# ---------------------------------------------------------------------------
# Synthetic data
# ---------------------------------------------------------------------------

def make_trending_bars(n: int = 400, seed: int = 42) -> pd.DataFrame:
    """Deterministic synthetic XAUUSD bars with real trend regimes.

    An up-trend, a down-trend and a second up-trend are concatenated so
    the EMA fast/slow pair crosses in both directions; small seeded
    noise keeps highs/lows realistic (high >= max(o, c), low <= min(o, c)).
    """
    rng = np.random.default_rng(seed)
    trend = np.concatenate(
        [
            np.linspace(0, 60, 200),
            np.linspace(60, 10, 100),
            np.linspace(10, 80, 100),
        ]
    )[:n]
    close = 2300.0 + trend + np.cumsum(rng.normal(0, 1.5, n)) * 0.3
    close = np.maximum(close, 1.0)
    open_ = np.roll(close, 1)
    open_[0] = close[0]
    high = np.maximum(open_, close) + rng.uniform(0.2, 1.2, n)
    low = np.minimum(open_, close) - rng.uniform(0.2, 1.2, n)
    return pd.DataFrame(
        {
            "time": pd.date_range("2026-01-01", periods=n, freq="5min"),
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": rng.integers(100, 1000, n).astype(float),
        }
    )


def make_ema_strategy() -> EmaAtrTrendStrategy:
    """EMA strategy with shortened periods so 400 bars give crossovers."""
    return EmaAtrTrendStrategy(
        magic_number=51002,
        symbol="XAUUSD",
        params={"ema_fast": 10, "ema_slow": 30},
    )


class _FixedSignalStrategy:
    """Minimal contract-shaped strategy emitting one preset signal.

    Used for the deterministic PnL / SL-before-TP scenarios where the
    EMA strategy's data-dependent signals would make exact arithmetic
    assertions impossible.
    """

    def __init__(self, signal_bar: int, direction: int, sl: float, tp: float):
        self._signal_bar = signal_bar
        self._direction = direction
        self._sl = sl
        self._tp = tp

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        out["signal"] = 0
        out["sl_price"] = np.nan
        out["tp_price"] = np.nan
        if 0 <= self._signal_bar < len(out):
            out.iloc[self._signal_bar, out.columns.get_loc("signal")] = self._direction
            out.iloc[self._signal_bar, out.columns.get_loc("sl_price")] = self._sl
            out.iloc[self._signal_bar, out.columns.get_loc("tp_price")] = self._tp
        return out


class _RequestedLotSignalStrategy(_FixedSignalStrategy):
    """Fixed signal with a per-row requested-lot sizing hint."""

    def __init__(self, signal_bar: int, direction: int, sl: float, tp: float,
                 requested_lot: float):
        super().__init__(signal_bar, direction, sl, tp)
        self._requested_lot = requested_lot

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        out = super().generate_signals(df)
        out["requested_lot"] = np.nan
        if 0 <= self._signal_bar < len(out):
            out.iloc[self._signal_bar, out.columns.get_loc("requested_lot")] = \
                self._requested_lot
        return out


def _flat_bars(ohlc) -> pd.DataFrame:
    """Build a bars DataFrame from (open, high, low, close) tuples."""
    n = len(ohlc)
    return pd.DataFrame(
        {
            "time": pd.date_range("2026-01-01", periods=n, freq="5min"),
            "open": [r[0] for r in ohlc],
            "high": [r[1] for r in ohlc],
            "low": [r[2] for r in ohlc],
            "close": [r[3] for r in ohlc],
            "volume": [100.0] * n,
        }
    )


# ---------------------------------------------------------------------------
# End-to-end: EMA strategy on synthetic trending data
# ---------------------------------------------------------------------------

def test_engine_runs_ema_strategy_end_to_end():
    df = make_trending_bars()
    result = run_backtest(df, make_ema_strategy())

    assert set(result.keys()) == {"metrics", "trades", "equity_curve"}
    # The trending regimes must produce real trading activity.
    assert result["metrics"]["trades"] >= 1
    assert len(result["trades"]) == result["metrics"]["trades"]


def test_metrics_keys_present_and_sane():
    df = make_trending_bars()
    result = run_backtest(df, make_ema_strategy(), initial_balance=10000.0)
    metrics = result["metrics"]

    assert METRIC_KEYS.issubset(set(metrics.keys()))
    assert metrics["initial_balance"] == 10000.0
    assert metrics["trades"] == len(result["trades"])
    assert 0.0 <= metrics["win_rate_pct"] <= 100.0
    assert metrics["max_drawdown_pct"] >= 0.0
    assert metrics["profit_factor"] >= 0.0

    # Bookkeeping identity: final equity = initial + sum of trade PnL.
    total_pnl = sum(t["pnl"] for t in result["trades"])
    assert abs(metrics["final_equity"] - (10000.0 + total_pnl)) < 0.05
    expected_return = total_pnl / 10000.0 * 100.0
    assert abs(metrics["total_return_pct"] - expected_return) < 0.01


def test_equity_curve_one_point_per_bar():
    df = make_trending_bars()
    result = run_backtest(df, make_ema_strategy())

    curve = result["equity_curve"]
    # Engine contract: one mark-to-market equity value per bar.
    assert len(curve) == len(df)
    assert all(isinstance(v, float) for v in curve)
    assert all(np.isfinite(v) for v in curve)
    # Once every position is closed, the last curve point is the final
    # equity reported in the metrics.
    assert abs(curve[-1] - result["metrics"]["final_equity"]) < 0.05


def test_trades_have_pnl_and_exit_reason():
    df = make_trending_bars()
    result = run_backtest(df, make_ema_strategy())

    assert result["trades"], "expected at least one trade on trending data"
    for trade in result["trades"]:
        assert TRADE_KEYS.issubset(set(trade.keys()))
        assert isinstance(trade["pnl"], float)
        assert np.isfinite(trade["pnl"])
        assert trade["exit_reason"] in VALID_EXIT_REASONS
        assert trade["action"] in ("buy", "sell")
        assert trade["lot"] == 0.01
        assert trade["entry_price"] > 0
        assert trade["exit_price"] > 0
        assert trade["entry_time"] is not None
        assert trade["exit_time"] is not None


def test_input_dataframe_not_mutated():
    df = make_trending_bars()
    before = list(df.columns)
    run_backtest(df, make_ema_strategy())
    assert list(df.columns) == before


# ---------------------------------------------------------------------------
# Deterministic execution / PnL arithmetic
# ---------------------------------------------------------------------------

def test_pnl_matches_contract_formula_on_tp_exit():
    # Signal on bar 0 (long, SL 99 / TP 110). Execution at bar 1 open:
    # entry = 100 + spread/2 (0.15) + slippage (0.05) = 100.20.
    # Bar 1 high reaches TP but low stays above SL -> TP exit at
    # 110 - 0.15 - 0.05 = 109.80.
    # pnl = (109.80 - 100.20) * 100 * 0.01 - 0.36 = 9.60 - 0.36 = 9.24.
    df = _flat_bars(
        [
            (100.0, 100.5, 99.5, 100.0),
            (100.0, 111.0, 99.5, 105.0),
            (105.0, 105.5, 104.5, 105.0),
        ]
    )
    strat = _FixedSignalStrategy(signal_bar=0, direction=1, sl=99.0, tp=110.0)
    result = run_backtest(df, strat)

    assert len(result["trades"]) == 1
    trade = result["trades"][0]
    assert trade["action"] == "buy"
    assert trade["exit_reason"] == "tp"
    assert abs(trade["entry_price"] - 100.20) < 1e-4
    assert abs(trade["exit_price"] - 109.80) < 1e-4
    assert abs(trade["pnl"] - 9.24) < 0.011
    assert result["metrics"]["win_rate_pct"] == 100.0
    assert abs(result["metrics"]["final_equity"] - 10009.24) < 0.011


def test_requested_lot_is_respected_and_clamped():
    df = _flat_bars(
        [
            (100.0, 100.5, 99.5, 100.0),
            (100.0, 101.0, 99.5, 100.5),
            (100.5, 101.2, 100.3, 101.0),
        ]
    )

    def run(requested_lot):
        strategy = _RequestedLotSignalStrategy(
            signal_bar=0, direction=1, sl=99.0, tp=float("nan"),
            requested_lot=requested_lot)
        return run_backtest(df, strategy, lot=0.02, cost_per_trade=0.36)["trades"][0]

    regular = run(0.02)
    high = run(0.03)
    above_cap = run(0.5)
    below_floor = run(0.005)

    assert regular["lot"] == 0.02
    assert high["lot"] == 0.03
    assert above_cap["lot"] == 0.03
    assert below_floor["lot"] == 0.01
    assert abs(regular["pnl"] - 0.84) < 0.011
    assert abs(high["pnl"] - 1.26) < 0.011
    assert abs(below_floor["pnl"] - 0.42) < 0.011


def test_missing_per_signal_lot_keeps_fixed_lot_commission():
    df = _flat_bars(
        [
            (100.0, 100.5, 99.5, 100.0),
            (100.0, 101.0, 99.5, 100.5),
            (100.5, 101.2, 100.3, 101.0),
        ]
    )
    strategy = _RequestedLotSignalStrategy(
        signal_bar=0, direction=1, sl=99.0, tp=float("nan"),
        requested_lot=float("nan"))

    trade = run_backtest(
        df, strategy, lot=0.01, cost_per_trade=0.36)["trades"][0]

    assert trade["lot"] == 0.01
    # 0.60 price move * 100 oz * 0.01 lot, less the unchanged 0.36U fee.
    assert abs(trade["pnl"] - 0.24) < 0.011


def test_sl_checked_before_tp_on_same_bar():
    # Bar 1 range touches BOTH the SL (99) and the TP (110); the
    # conservative engine rule must resolve it as a stop-loss exit.
    # SL exit price = 99 - 0.15 - 0.05 = 98.80;
    # pnl = (98.80 - 100.20) * 100 * 0.01 - 0.36 = -1.40 - 0.36 = -1.76.
    df = _flat_bars(
        [
            (100.0, 100.5, 99.5, 100.0),
            (100.0, 111.0, 98.0, 100.0),
            (100.0, 100.5, 99.5, 100.0),
        ]
    )
    strat = _FixedSignalStrategy(signal_bar=0, direction=1, sl=99.0, tp=110.0)
    result = run_backtest(df, strat)

    assert len(result["trades"]) == 1
    trade = result["trades"][0]
    assert trade["exit_reason"] == "sl"
    assert abs(trade["pnl"] - (-1.76)) < 0.011
    assert result["metrics"]["win_rate_pct"] == 0.0


def test_signal_without_hard_sl_is_never_traded():
    # Safety rule: no hard stop-loss -> no order, even in a backtest.
    df = _flat_bars(
        [
            (100.0, 100.5, 99.5, 100.0),
            (100.0, 120.0, 99.5, 115.0),
            (115.0, 116.0, 114.0, 115.0),
        ]
    )
    strat = _FixedSignalStrategy(signal_bar=0, direction=1, sl=float("nan"), tp=110.0)
    result = run_backtest(df, strat)

    assert result["trades"] == []
    assert result["metrics"]["trades"] == 0
    assert result["metrics"]["final_equity"] == result["metrics"]["initial_balance"]


def test_open_position_force_closed_at_end_of_data():
    # Long signal, price drifts up but never reaches SL or TP: the
    # engine must force-close at the last bar (exit_reason=end_of_data)
    # so no trade is left dangling.
    df = _flat_bars(
        [
            (100.0, 100.5, 99.5, 100.0),
            (100.0, 101.0, 99.8, 100.8),
            (100.8, 101.5, 100.4, 101.2),
        ]
    )
    strat = _FixedSignalStrategy(signal_bar=0, direction=1, sl=95.0, tp=120.0)
    result = run_backtest(df, strat)

    assert len(result["trades"]) == 1
    assert result["trades"][0]["exit_reason"] == "end_of_data"
    assert abs(result["equity_curve"][-1] - result["metrics"]["final_equity"]) < 1e-6


# ---------------------------------------------------------------------------
# Degenerate inputs
# ---------------------------------------------------------------------------

def test_empty_dataframe_returns_sane_empty_result():
    empty = pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])
    result = run_backtest(empty, make_ema_strategy())

    assert result["trades"] == []
    assert result["equity_curve"] == []
    assert METRIC_KEYS.issubset(set(result["metrics"].keys()))
    assert result["metrics"]["trades"] == 0
    assert result["metrics"]["final_equity"] == result["metrics"]["initial_balance"]
    assert result["metrics"]["total_return_pct"] == 0.0


def test_flat_market_produces_no_trades_and_flat_equity():
    # Perfectly flat bars: no EMA crossover can fire, equity never moves.
    n = 120
    df = pd.DataFrame(
        {
            "time": pd.date_range("2026-01-01", periods=n, freq="5min"),
            "open": [2300.0] * n,
            "high": [2300.0] * n,
            "low": [2300.0] * n,
            "close": [2300.0] * n,
            "volume": [100.0] * n,
        }
    )
    result = run_backtest(df, make_ema_strategy())

    assert result["trades"] == []
    assert len(result["equity_curve"]) == n
    assert all(v == 10000.0 for v in result["equity_curve"])
    assert result["metrics"]["max_drawdown_pct"] == 0.0


# ---------------------------------------------------------------------------
# Plain-python fallback runner (pytest not required)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    _tests = [
        (name, fn)
        for name, fn in sorted(globals().items())
        if name.startswith("test_") and callable(fn)
    ]
    _failed = 0
    for _name, _fn in _tests:
        try:
            _fn()
        except Exception as _exc:  # noqa: BLE001 - report and continue
            _failed += 1
            print(f"FAIL {_name}: {type(_exc).__name__}: {_exc}")
        else:
            print(f"PASS {_name}")
    print(f"\n{len(_tests) - _failed}/{len(_tests)} tests passed")
    sys.exit(1 if _failed else 0)
