"""Strategy contract tests for gold-quant-app (package #23).

Covers every strategy registered in
``backend/app/strategies/registry.py`` (STRATEGIES):

* registry shape: keys, unique magic numbers >= 51001, cls is a
  BaseStrategy subclass, default_params / param_grid / description present;
* generate_signals(df) contract on synthetic OHLC bars:
    - returns a COPY (input frame is never mutated),
    - adds columns signal / sl_price / tp_price,
    - keeps every input row and every original column,
    - signal values are always in {-1, 0, 1} (never NaN),
    - every non-zero signal carries a valid HARD stop-loss
      (sl_price present and > 0) and a take-profit,
    - no-signal rows carry NaN sl_price / tp_price,
    - SL/TP sit on the correct side of the entry close
      (long: sl < close < tp; short: tp < close < sl);
* robustness: empty and very short frames do not crash;
* determinism: same input -> identical signals on a second run;
* on_tick contract: returns a list, [] for no positions, and never emits
  actions for positions owned by a different magic number (magic
  isolation);
* BaseStrategy safety net: finalize_signals() drops any signal that has
  no valid hard SL.

Run either way:
    python3 -m pytest tests/test_strategies.py -v
    python3 tests/test_strategies.py          # standalone fallback runner

Only pandas / numpy / stdlib are used. No orders are placed and nothing
is imported from ~/workspace/mt5-trader.
"""
from __future__ import annotations

import json
import os
import sys

# --- import bootstrap: make `backend.app...` importable from any CWD ----
_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(_HERE)
for _p in (_PROJECT_ROOT, os.path.join(_PROJECT_ROOT, "backend")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from backend.app.strategies.base import BaseStrategy  # noqa: E402
from backend.app.strategies.registry import (  # noqa: E402
    REGISTRY_LOAD_NOTES,
    STRATEGIES,
    create_strategy,
    get_strategy,
    list_strategies,
)

BAR_COLUMNS = ["time", "open", "high", "low", "close", "volume"]
SIGNAL_COLUMNS = ["signal", "sl_price", "tp_price"]
VALID_SIGNALS = {-1, 0, 1}

#: The five strategies the project ships (see registry docstring).
EXPECTED_KEYS = {
    "orb_breakout",
    "ema_atr_trend",
    "bollinger_reversion",
    "session_breakout",
    "atr_trailing",
}


# ---------------------------------------------------------------------------
# Synthetic OHLC fixtures (deterministic; no external data files)
# ---------------------------------------------------------------------------

def make_bars(n: int = 600, seed: int = 7) -> pd.DataFrame:
    """Volatile random-walk XAUUSD M5 bars spanning several sessions.

    Starts Monday 00:00 UTC so session-based strategies see full
    Asia -> London -> New York rotations. Volatility is high enough that
    the signal-generating strategies reliably fire on this fixture.
    """
    rng = np.random.default_rng(seed)
    times = pd.date_range("2026-01-05 00:00", periods=n, freq="5min")
    close = 2650.0 + np.cumsum(rng.normal(0.0, 4.0, n))
    open_ = close + rng.normal(0.0, 0.3, n)
    high = np.maximum(open_, close) + np.abs(rng.normal(0.6, 0.3, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0.6, 0.3, n))
    volume = rng.integers(100, 1000, n).astype(float)
    return pd.DataFrame({
        "time": times, "open": open_, "high": high, "low": low,
        "close": close, "volume": volume,
    })


def make_trending_bars(n: int = 400, seed: int = 3,
                       drift: float = 0.8) -> pd.DataFrame:
    """Steadily trending bars (drift > 0 up, drift < 0 down)."""
    rng = np.random.default_rng(seed)
    times = pd.date_range("2026-01-05 00:00", periods=n, freq="5min")
    close = 2650.0 + np.arange(n) * drift + np.cumsum(rng.normal(0.0, 0.5, n))
    open_ = close + rng.normal(0.0, 0.2, n)
    high = np.maximum(open_, close) + np.abs(rng.normal(0.4, 0.2, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0.4, 0.2, n))
    volume = rng.integers(100, 1000, n).astype(float)
    return pd.DataFrame({
        "time": times, "open": open_, "high": high, "low": low,
        "close": close, "volume": volume,
    })


def assert_valid_signals_frame(out: pd.DataFrame, n_rows: int) -> None:
    """Shared contract assertions for any generate_signals() output."""
    assert isinstance(out, pd.DataFrame), f"expected DataFrame, got {type(out)}"
    for col in BAR_COLUMNS + SIGNAL_COLUMNS:
        assert col in out.columns, f"missing column {col!r} in {list(out.columns)}"
    assert len(out) == n_rows, f"row count changed: {len(out)} != {n_rows}"

    signals = out["signal"]
    assert signals.notna().all(), "signal column contains NaN"
    values = set(pd.unique(signals.dropna()).tolist())
    assert values <= VALID_SIGNALS, f"signal values outside {{-1,0,1}}: {values}"

    active = out[out["signal"] != 0]
    if len(active):
        # Safety rule: every order MUST have a hard stop-loss.
        assert active["sl_price"].notna().all(), \
            "signal row without sl_price (hard SL is mandatory)"
        assert (active["sl_price"] > 0).all(), "sl_price must be > 0"
        assert active["tp_price"].notna().all(), "signal row without tp_price"
        assert (active["tp_price"] > 0).all(), "tp_price must be > 0"
        longs = active[active["signal"] == 1]
        shorts = active[active["signal"] == -1]
        if len(longs):
            assert (longs["sl_price"] < longs["close"]).all(), \
                "long signal with sl_price >= close"
            assert (longs["tp_price"] > longs["close"]).all(), \
                "long signal with tp_price <= close"
        if len(shorts):
            assert (shorts["sl_price"] > shorts["close"]).all(), \
                "short signal with sl_price <= close"
            assert (shorts["tp_price"] < shorts["close"]).all(), \
                "short signal with tp_price >= close"

    idle = out[out["signal"] == 0]
    if len(idle):
        assert idle["sl_price"].isna().all(), \
            "no-signal row carries an sl_price (must be NaN)"
        assert idle["tp_price"].isna().all(), \
            "no-signal row carries a tp_price (must be NaN)"


# ---------------------------------------------------------------------------
# Registry shape
# ---------------------------------------------------------------------------

def test_registry_is_populated():
    assert STRATEGIES, f"STRATEGIES is empty; load notes: {REGISTRY_LOAD_NOTES}"
    missing = EXPECTED_KEYS - set(STRATEGIES)
    assert not missing, (
        f"strategies missing from registry: {sorted(missing)}; "
        f"load notes: {REGISTRY_LOAD_NOTES}"
    )


def test_registry_entries_well_formed():
    for key, entry in STRATEGIES.items():
        for field in ("name", "cls", "magic", "default_params",
                      "param_grid", "description"):
            assert field in entry, f"{key}: registry entry missing {field!r}"
        assert isinstance(entry["name"], str) and entry["name"].strip(), \
            f"{key}: empty display name"
        assert isinstance(entry["cls"], type), f"{key}: cls is not a class"
        assert issubclass(entry["cls"], BaseStrategy), \
            f"{key}: {entry['cls']!r} is not a BaseStrategy subclass"
        assert isinstance(entry["magic"], int) and entry["magic"] >= 51001, \
            f"{key}: magic {entry['magic']!r} must be an int >= 51001"
        assert isinstance(entry["default_params"], dict) \
            and entry["default_params"], f"{key}: default_params empty/not a dict"
        assert isinstance(entry["param_grid"], dict) and entry["param_grid"], \
            f"{key}: param_grid empty/not a dict"
        for pname, values in entry["param_grid"].items():
            assert isinstance(values, (list, tuple)) and len(values) > 0, \
                f"{key}: param_grid[{pname!r}] must be a non-empty list"
        assert isinstance(entry["description"], str) \
            and len(entry["description"]) > 10, f"{key}: description too short"


def test_registry_magics_are_unique():
    magics = [entry["magic"] for entry in STRATEGIES.values()]
    assert len(magics) == len(set(magics)), \
        f"duplicate magic numbers in registry: {sorted(magics)}"


def test_create_strategy_uses_registry_magic_and_defaults():
    for key, entry in STRATEGIES.items():
        strat = create_strategy(key)
        assert isinstance(strat, entry["cls"]), f"{key}: wrong class built"
        assert strat.magic_number == entry["magic"], \
            f"{key}: magic {strat.magic_number} != registry {entry['magic']}"
        assert strat.symbol == "XAUUSD"
        for pname, pval in entry["default_params"].items():
            assert strat.params.get(pname) == pval, \
                f"{key}: default param {pname!r} not applied"


def test_create_strategy_param_override_merges():
    for key, entry in STRATEGIES.items():
        grid_key = sorted(entry["param_grid"])[0]
        override = entry["param_grid"][grid_key][0]
        strat = create_strategy(key, {grid_key: override})
        assert strat.params.get(grid_key) == override, \
            f"{key}: override of {grid_key!r} not applied"
        # Untouched defaults survive the merge.
        for pname, pval in entry["default_params"].items():
            if pname != grid_key:
                assert strat.params.get(pname) == pval, \
                    f"{key}: default {pname!r} lost after override"


def test_get_strategy_unknown_key_raises():
    try:
        get_strategy("__no_such_strategy__")
    except KeyError:
        return
    raise AssertionError("get_strategy must raise KeyError for unknown keys")


def test_list_strategies_is_json_serializable():
    summary = list_strategies()
    assert {row["key"] for row in summary} == set(STRATEGIES)
    json.dumps(summary)  # must not raise (no class objects leak out)
    for row in summary:
        assert "cls" not in row, "list_strategies must not expose the class"


# ---------------------------------------------------------------------------
# generate_signals contract — every registered strategy
# ---------------------------------------------------------------------------

def test_every_strategy_returns_required_columns():
    df = make_bars()
    for key in STRATEGIES:
        out = create_strategy(key).generate_signals(df.copy())
        for col in SIGNAL_COLUMNS:
            assert col in out.columns, f"{key}: output missing column {col!r}"
        assert_valid_signals_frame(out, len(df))


def test_every_strategy_signal_values_valid_on_multiple_regimes():
    fixtures = {
        "volatile": make_bars(),
        "trend_up": make_trending_bars(drift=0.8),
        "trend_down": make_trending_bars(drift=-0.8),
    }
    for regime, df in fixtures.items():
        for key in STRATEGIES:
            out = create_strategy(key).generate_signals(df.copy())
            try:
                assert_valid_signals_frame(out, len(df))
            except AssertionError as exc:
                raise AssertionError(f"{key} on {regime}: {exc}") from exc


def test_generate_signals_does_not_mutate_input():
    df = make_bars()
    snapshot = df.copy(deep=True)
    for key in STRATEGIES:
        out = create_strategy(key).generate_signals(df)
        assert out is not df, f"{key}: returned the input object, not a copy"
        assert "signal" not in df.columns, f"{key}: mutated the input frame"
        pd.testing.assert_frame_equal(df, snapshot)


def test_generate_signals_is_deterministic():
    df = make_bars()
    for key in STRATEGIES:
        strat = create_strategy(key)
        first = strat.generate_signals(df.copy())
        second = strat.generate_signals(df.copy())
        pd.testing.assert_series_equal(first["signal"], second["signal"])
        pd.testing.assert_series_equal(first["sl_price"], second["sl_price"])
        pd.testing.assert_series_equal(first["tp_price"], second["tp_price"])


def test_signal_generating_strategies_fire_on_volatile_data():
    """The fixture must actually exercise the signal path.

    atr_trailing is exempt: it is primarily a trailing-stop component
    (its standalone generate_signals may legitimately emit no entries —
    its behaviour is covered via on_tick below).
    """
    df = make_bars()
    total = 0
    for key in ("orb_breakout", "ema_atr_trend", "bollinger_reversion",
                "session_breakout"):
        out = create_strategy(key).generate_signals(df.copy())
        count = int((out["signal"] != 0).sum())
        assert count > 0, f"{key}: no signals at all on volatile fixture"
        total += count
    assert total > 0


def test_strategies_handle_empty_dataframe():
    empty = make_bars(n=0)
    assert len(empty) == 0
    for key in STRATEGIES:
        out = create_strategy(key).generate_signals(empty.copy())
        assert_valid_signals_frame(out, 0)


def test_strategies_handle_short_dataframes():
    for n in (1, 3, 5):
        df = make_bars(n=n, seed=11)
        for key in STRATEGIES:
            out = create_strategy(key).generate_signals(df.copy())
            assert_valid_signals_frame(out, n)


def test_custom_params_keep_contract():
    """Non-default params (first grid value of every grid key) stay valid."""
    df = make_bars()
    for key, entry in STRATEGIES.items():
        params = {pname: values[0]
                  for pname, values in entry["param_grid"].items()}
        out = create_strategy(key, params).generate_signals(df.copy())
        assert_valid_signals_frame(out, len(df))


# ---------------------------------------------------------------------------
# on_tick contract
# ---------------------------------------------------------------------------

_TICK = {"bid": 2700.0, "ask": 2700.3, "last": 2700.1,
         "time": "2026-01-05T10:00:00"}


def _position(magic: int, ticket: int = 1) -> dict:
    return {
        "ticket": ticket, "position_id": ticket, "magic": magic,
        "symbol": "XAUUSD", "type": "buy", "direction": 1,
        "open_price": 2650.0, "entry_price": 2650.0,
        "sl": 2640.0, "tp": 2680.0,
        "sl_price": 2640.0, "tp_price": 2680.0, "volume": 0.01,
    }


def test_on_tick_returns_empty_list_without_positions():
    for key, entry in STRATEGIES.items():
        strat = create_strategy(key)
        actions = strat.on_tick(dict(_TICK), [])
        assert isinstance(actions, list), f"{key}: on_tick must return a list"
        assert actions == [], f"{key}: on_tick acted with no open positions"


def test_on_tick_ignores_foreign_magic_positions():
    """Magic isolation: a strategy must never touch another magic's trades."""
    for key, entry in STRATEGIES.items():
        strat = create_strategy(key)
        foreign = [_position(magic=entry["magic"] + 9000, ticket=99)]
        actions = strat.on_tick(dict(_TICK), foreign)
        assert actions == [], \
            f"{key}: emitted actions for a foreign-magic position: {actions}"


def test_on_tick_actions_are_well_formed():
    for key, entry in STRATEGIES.items():
        strat = create_strategy(key)
        own = [_position(magic=entry["magic"], ticket=7)]
        actions = strat.on_tick(dict(_TICK), own)
        assert isinstance(actions, list), f"{key}: on_tick must return a list"
        for action in actions:
            assert isinstance(action, dict), f"{key}: action is not a dict"
            assert action.get("action") == "modify_sl", \
                f"{key}: unexpected on_tick action {action!r}"
            ticket = action.get("ticket", action.get("position_id"))
            assert ticket == 7, \
                f"{key}: action targets ticket {ticket}, expected own ticket 7"
            new_sl = action.get("new_sl", action.get("sl_price"))
            assert new_sl is not None and float(new_sl) > 0, \
                f"{key}: modify_sl action without a valid new stop: {action!r}"


# ---------------------------------------------------------------------------
# BaseStrategy safety net
# ---------------------------------------------------------------------------

def test_base_strategy_emits_no_signals():
    strat = BaseStrategy(magic_number=51999)
    out = strat.generate_signals(make_bars(n=50))
    assert_valid_signals_frame(out, 50)
    assert int((out["signal"] != 0).sum()) == 0
    assert strat.on_tick(dict(_TICK), [_position(magic=51999)]) == []


def test_finalize_signals_drops_signals_without_hard_sl():
    """A signal with a missing/invalid SL must be zeroed out, never traded."""
    df = make_bars(n=10)
    raw = df.copy()
    raw["signal"] = 0
    raw["sl_price"] = np.nan
    raw["tp_price"] = np.nan
    raw.loc[raw.index[3], "signal"] = 1  # long but NO stop-loss
    raw.loc[raw.index[4], "signal"] = -1
    raw.loc[raw.index[4], "sl_price"] = -5.0  # invalid (<= 0) stop-loss
    fixed = BaseStrategy.finalize_signals(raw)
    assert int(fixed.loc[fixed.index[3], "signal"]) == 0
    assert int(fixed.loc[fixed.index[4], "signal"]) == 0
    assert_valid_signals_frame(fixed, 10)


# ---------------------------------------------------------------------------
# Standalone runner (python3 tests/test_strategies.py)
# ---------------------------------------------------------------------------

def _run_standalone() -> int:
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    failures = 0
    for name, fn in tests:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - report and continue
            failures += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        else:
            print(f"PASS {name}")
    print(f"\n{len(tests) - failures}/{len(tests)} tests passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run_standalone())
