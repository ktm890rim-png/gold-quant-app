"""Tests for the indicator library and preset indicator combos.

Packages covered (TASK_BOARD_40.md,追加包 41-42):
- ``app.indicators.library`` — EMA/SMA/RSI/MACD/Bollinger/ATR/VWAP/Donchian/
  Ichimoku/Supertrend, pure pandas.
- ``app.indicators.combos`` — ``COMBOS`` preset registry (trend / oscillation /
  breakout / SMC / ...). Combo output follows the project strategy contract
  (see strategies/base.py): a DataFrame with ``signal`` in {-1, 0, 1} and
  ``sl_price`` / ``tp_price`` set on signal bars.

What is checked:
- Every library indicator returns a series aligned with the input length,
  with no NaN left in the tail once the warmup period has passed.
- Value invariants: RSI within [0, 100]; Bollinger upper >= mid >= lower;
  ATR >= 0.
- No lookahead: for EMA / RSI / Bollinger / ATR, truncating the frame at
  bar ``i`` must not change the indicator values at bars <= i.
- Every preset in ``combos.COMBOS`` produces a ``signal`` column whose values
  are only in {-1, 0, 1}, and SL/TP prices are present (non-NaN) on every
  bar where signal != 0.

The library/combos APIs are resolved defensively (a few accepted function
names / call shapes per indicator) so the tests describe the documented
behaviour, not one private implementation detail.

Runs under pytest, or standalone:  python3 tests/test_indicators.py
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Import path bootstrap: backend/ on sys.path (same pattern as the other
# test modules in this project).
# ---------------------------------------------------------------------------
_ROOT = Path(__file__).resolve().parents[1]
_BACKEND = _ROOT / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))


def _load_module(candidates, rel_path):
    """Import a module by dotted name, falling back to file loading."""
    errors = []
    for name in candidates:
        try:
            return importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001 - collect and try next
            errors.append(f"{name}: {exc!r}")
    path = _BACKEND / rel_path
    if path.exists():
        spec = importlib.util.spec_from_file_location(path.stem + "_gq", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    raise ImportError(
        f"could not import any of {candidates} and {path} does not exist. "
        f"Errors: {errors}"
    )


library = _load_module(
    ["app.indicators.library", "indicators.library"],
    "app/indicators/library.py",
)
combos = _load_module(
    ["app.indicators.combos", "indicators.combos"],
    "app/indicators/combos.py",
)

N_BARS = 300
TAIL = 10  # bars checked for "no NaN after warmup"


# ---------------------------------------------------------------------------
# Synthetic data
# ---------------------------------------------------------------------------

def make_ohlc(n: int = N_BARS, seed: int = 42) -> pd.DataFrame:
    """Deterministic gold-like OHLCV random walk (M5 bars)."""
    rng = np.random.default_rng(seed)
    steps = rng.normal(0.0, 1.5, n)
    close = 2300.0 + np.cumsum(steps)
    open_ = np.concatenate([[close[0]], close[:-1]])
    spread = np.abs(rng.normal(0.8, 0.4, n))
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    volume = rng.integers(50, 500, n).astype(float)
    times = pd.date_range("2026-01-05 08:00", periods=n, freq="5min", tz="UTC")
    return pd.DataFrame(
        {
            "time": times,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
    )


# ---------------------------------------------------------------------------
# Output normalisation helpers
# ---------------------------------------------------------------------------

def _find_func(mod, names):
    for name in names:
        fn = getattr(mod, name, None)
        if callable(fn):
            return fn
    raise AssertionError(
        f"module {mod.__name__} exposes none of the expected functions {names}"
    )


def _columns_lower(df: pd.DataFrame) -> dict:
    return {str(c).lower(): c for c in df.columns}


def _pick(out, names, index=0):
    """Extract one named series from a Series/DataFrame/dict/tuple output."""
    if isinstance(out, pd.Series):
        return out
    if isinstance(out, pd.DataFrame):
        cols = _columns_lower(out)
        for name in names:
            for low, orig in cols.items():
                if name in low:
                    return out[orig]
        if out.shape[1] > index:
            return out.iloc[:, index]
        raise AssertionError(f"no column matching {names} in {list(out.columns)}")
    if isinstance(out, dict):
        for key, val in out.items():
            if any(name in str(key).lower() for name in names):
                return val if isinstance(val, pd.Series) else pd.Series(val)
        vals = list(out.values())
        return vals[index] if isinstance(vals[index], pd.Series) else pd.Series(vals[index])
    if isinstance(out, (tuple, list)):
        if len(out) > index:
            val = out[index]
            return val if isinstance(val, pd.Series) else pd.Series(val)
        raise AssertionError(f"tuple output too short for index {index}: {out!r}")
    if isinstance(out, (pd.Series, np.ndarray, list)):
        return pd.Series(out)
    raise AssertionError(f"unsupported indicator output type: {type(out)}")


def _call(fn, attempts):
    """Try call shapes in order; return the first that yields a sized output."""
    errors = []
    for attempt in attempts:
        # Attempts are plain arg-tuples like (df, 20) or (df,); also accept
        # the ((args...), {kwargs}) pair form for compatibility.
        if (
            isinstance(attempt, tuple)
            and len(attempt) == 2
            and isinstance(attempt[0], tuple)
            and isinstance(attempt[1], dict)
        ):
            args, kwargs = attempt
        else:
            args, kwargs = attempt, {}
        try:
            out = fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - try the next shape
            errors.append(repr(exc))
            continue
        if out is not None and hasattr(out, "__len__"):
            return out
        errors.append("returned None / unsized")
    raise AssertionError(f"all call shapes failed for {fn}: {errors}")


def _indicator(kind: str, df: pd.DataFrame):
    """Call a library indicator by kind and return its raw output."""
    close = df["close"]
    if kind == "ema":
        fn = _find_func(library, ["ema", "EMA", "ema_series"])
        return _call(fn, [(df["close"], 20), (df, 20), (close,), (df,)])
    if kind == "sma":
        fn = _find_func(library, ["sma", "SMA", "sma_series"])
        return _call(fn, [(close, 20), (df, 20), (close,), (df,)])
    if kind == "rsi":
        fn = _find_func(library, ["rsi", "RSI"])
        return _call(fn, [(close, 14), (df, 14), (close,), (df,)])
    if kind == "macd":
        fn = _find_func(library, ["macd", "MACD"])
        return _call(fn, [(close,), (close, 12, 26, 9), (df,), (df, 12, 26, 9)])
    if kind == "bollinger":
        fn = _find_func(library, ["bollinger", "bollinger_bands", "Bollinger",
                                  "bbands", "BBANDS"])
        return _call(fn, [(close, 20, 2.0), (df, 20, 2.0), (close,), (df,)])
    if kind == "atr":
        fn = _find_func(library, ["atr", "ATR"])
        return _call(fn, [(df, 14), (df,), (df, 20)])
    if kind == "vwap":
        fn = _find_func(library, ["vwap", "VWAP"])
        return _call(fn, [(df,), (df, 20)])
    if kind == "donchian":
        fn = _find_func(library, ["donchian", "donchian_channels", "Donchian",
                                  "donchian_channel"])
        return _call(fn, [(df, 20), (df,), (df, 14)])
    if kind == "ichimoku":
        fn = _find_func(library, ["ichimoku", "Ichimoku", "ichimoku_kinko_hyo"])
        return _call(fn, [(df,), (df, 9, 26, 52)])
    if kind == "supertrend":
        fn = _find_func(library, ["supertrend", "super_trend", "Supertrend",
                                  "SuperTrend"])
        return _call(fn, [(df,), (df, 10, 3.0), (df, 14, 3.0)])
    raise KeyError(kind)


def _primary_series(kind: str, df: pd.DataFrame) -> pd.Series:
    """The main line of an indicator, as a float Series aligned with df."""
    out = _indicator(kind, df)
    if kind == "macd":
        s = _pick(out, ["macd"], index=0)
    elif kind == "bollinger":
        s = _pick(out, ["mid", "middle", "basis", "sma"], index=1)
    elif kind == "donchian":
        s = _pick(out, ["mid", "middle"], index=1) if not isinstance(
            out, pd.Series) else out
    elif kind == "ichimoku":
        s = _pick(out, ["tenkan", "conversion"], index=0)
    elif kind == "supertrend":
        s = _pick(out, ["supertrend", "trend", "line", "st"], index=0)
    else:
        s = _pick(out, [kind], index=0)
    return pd.Series(np.asarray(s, dtype=float), index=df.index)


def _assert_shape_and_tail(kind: str, df: pd.DataFrame) -> pd.Series:
    s = _primary_series(kind, df)
    assert len(s) == len(df), f"{kind}: length {len(s)} != input {len(df)}"
    tail = s.iloc[-TAIL:]
    assert tail.notna().all(), (
        f"{kind}: NaN in last {TAIL} bars after warmup:\n{tail}"
    )
    return s


# ---------------------------------------------------------------------------
# Library indicator tests
# ---------------------------------------------------------------------------

def test_ema_shape_and_tail():
    _assert_shape_and_tail("ema", make_ohlc())


def test_sma_shape_and_tail():
    _assert_shape_and_tail("sma", make_ohlc())


def test_rsi_shape_tail_and_bounds():
    df = make_ohlc()
    s = _assert_shape_and_tail("rsi", df)
    vals = s.dropna()
    assert len(vals) > 0
    assert vals.min() >= 0.0 - 1e-9, f"RSI below 0: {vals.min()}"
    assert vals.max() <= 100.0 + 1e-9, f"RSI above 100: {vals.max()}"


def test_macd_shape_and_tail():
    _assert_shape_and_tail("macd", make_ohlc())


def test_bollinger_shape_tail_and_ordering():
    df = make_ohlc()
    out = _indicator("bollinger", df)
    upper = pd.Series(np.asarray(_pick(out, ["upper"], index=0), dtype=float),
                      index=df.index)
    mid = pd.Series(np.asarray(_pick(out, ["mid", "middle", "basis"],
                                     index=1), dtype=float), index=df.index)
    lower = pd.Series(np.asarray(_pick(out, ["lower"], index=2), dtype=float),
                      index=df.index)
    for name, s in (("upper", upper), ("mid", mid), ("lower", lower)):
        assert len(s) == len(df), f"bollinger {name}: length {len(s)}"
        assert s.iloc[-TAIL:].notna().all(), f"bollinger {name}: NaN in tail"
    both = pd.concat([upper, mid, lower], axis=1).dropna()
    assert len(both) > 0
    assert (both.iloc[:, 0] >= both.iloc[:, 1] - 1e-9).all(), \
        "bollinger upper < mid somewhere"
    assert (both.iloc[:, 1] >= both.iloc[:, 2] - 1e-9).all(), \
        "bollinger mid < lower somewhere"


def test_atr_shape_tail_and_non_negative():
    df = make_ohlc()
    s = _assert_shape_and_tail("atr", df)
    vals = s.dropna()
    assert len(vals) > 0
    assert (vals >= 0.0).all(), f"ATR negative somewhere: min {vals.min()}"


def test_vwap_shape_and_tail():
    _assert_shape_and_tail("vwap", make_ohlc())


def test_donchian_shape_and_tail():
    _assert_shape_and_tail("donchian", make_ohlc())


def test_ichimoku_shape_and_tail():
    # Tenkan/Kijun are not displaced, so their tails must be fully populated
    # (the forward-shifted Senkou spans legitimately end in NaN).
    _assert_shape_and_tail("ichimoku", make_ohlc())


def test_supertrend_shape_and_tail():
    _assert_shape_and_tail("supertrend", make_ohlc())


# ---------------------------------------------------------------------------
# No-lookahead tests: truncating at bar i must not change values at <= i
# ---------------------------------------------------------------------------

def _assert_no_lookahead(kind: str, cuts=(150, 220)):
    df = make_ohlc()
    if kind == "bollinger":
        full_out = _indicator(kind, df)
        full = {
            "upper": np.asarray(_pick(full_out, ["upper"], 0), dtype=float),
            "mid": np.asarray(_pick(full_out, ["mid", "middle"], 1),
                              dtype=float),
            "lower": np.asarray(_pick(full_out, ["lower"], 2), dtype=float),
        }
        for cut in cuts:
            sub_out = _indicator(kind, df.iloc[: cut + 1])
            for band, idx in (("upper", 0), ("mid", 1), ("lower", 2)):
                got = np.asarray(
                    _pick(sub_out, [band] if band != "mid" else
                          ["mid", "middle"], idx), dtype=float)
                want = full[band][: cut + 1]
                assert len(got) == cut + 1
                assert np.allclose(got, want, rtol=1e-9, atol=1e-9,
                                   equal_nan=True), (
                    f"bollinger {band}: lookahead leak at cut {cut}")
        return
    full = _primary_series(kind, df).to_numpy(dtype=float)
    for cut in cuts:
        sub = _primary_series(kind, df.iloc[: cut + 1]).to_numpy(dtype=float)
        assert len(sub) == cut + 1
        assert np.allclose(sub, full[: cut + 1], rtol=1e-9, atol=1e-9,
                           equal_nan=True), (
            f"{kind}: values at bars <= {cut} changed when future bars "
            "were removed (lookahead)")


def test_no_lookahead_ema():
    _assert_no_lookahead("ema")


def test_no_lookahead_rsi():
    _assert_no_lookahead("rsi")


def test_no_lookahead_bollinger():
    _assert_no_lookahead("bollinger")


def test_no_lookahead_atr():
    _assert_no_lookahead("atr")


# ---------------------------------------------------------------------------
# Preset combo tests
# ---------------------------------------------------------------------------

def _instantiate(cls, entry):
    params = {}
    magic = 51999
    if isinstance(entry, dict):
        params = entry.get("default_params") or entry.get("params") or {}
        magic = entry.get("magic", magic)
    attempts = [
        ((), {"magic_number": magic, "symbol": "XAUUSD", "params": params}),
        ((), {"magic_number": magic, "params": params}),
        ((), {"params": params}),
        ((params,), {}),
        ((), {}),
    ]
    errors = []
    for args, kwargs in attempts:
        try:
            return cls(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))
    raise AssertionError(f"could not instantiate {cls}: {errors}")


def _run_combo(key, entry, df):
    """Run one COMBOS entry on df and return the resulting signals frame."""
    target = entry
    if isinstance(entry, dict):
        for field in ("cls", "class", "strategy_cls", "combo_cls"):
            if entry.get(field) is not None:
                target = entry[field]
                break
        else:
            for field in ("func", "function", "fn", "signal_func", "builder",
                          "make", "create", "signal"):
                if callable(entry.get(field)):
                    target = entry[field]
                    break
    # Strategy-like object / class.
    obj = target
    if isinstance(target, type):
        obj = _instantiate(target, entry)
    for method in ("generate_signals", "compute_signals", "signals",
                   "generate", "run"):
        fn = getattr(obj, method, None)
        if callable(fn):
            params = {}
            if isinstance(entry, dict):
                params = entry.get("default_params") or entry.get("params") \
                    or {}
            for args in ((df,), (df, params)):
                try:
                    out = fn(*args)
                except TypeError:
                    continue
                if isinstance(out, pd.DataFrame):
                    return out
    # Plain callable.
    if callable(target):
        params = {}
        if isinstance(entry, dict):
            params = entry.get("default_params") or entry.get("params") or {}
        for args in ((df,), (df, params), (df, key)):
            try:
                out = target(*args)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(out, pd.DataFrame):
                return out
    # Module-level helper taking the combo key.
    for name in ("combo_signals", "generate_combo_signals", "apply_combo",
                 "run_combo", "get_combo_signals"):
        fn = getattr(combos, name, None)
        if callable(fn):
            for args in ((key, df), (entry, df), (df, key)):
                try:
                    out = fn(*args)
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(out, pd.DataFrame):
                    return out
    raise AssertionError(f"combo {key!r}: no runnable entry point found "
                         f"in {entry!r}")


def test_combos_registry_present():
    registry = getattr(combos, "COMBOS", None)
    assert registry is not None, "combos.COMBOS is missing"
    assert isinstance(registry, dict), "combos.COMBOS must be a dict"
    assert len(registry) >= 1, "combos.COMBOS is empty (no presets)"


def test_combos_signals_and_sltp():
    df = make_ohlc()
    registry = combos.COMBOS
    assert registry, "combos.COMBOS is empty"
    for key, entry in registry.items():
        out = _run_combo(key, entry, df)
        assert isinstance(out, pd.DataFrame), f"combo {key}: not a DataFrame"
        assert len(out) == len(df), (
            f"combo {key}: output length {len(out)} != input {len(df)}")
        assert "signal" in out.columns, f"combo {key}: no 'signal' column"
        values = set(pd.unique(out["signal"].dropna()))
        assert values <= {-1, 0, 1}, (
            f"combo {key}: signal values outside {{-1,0,1}}: {values}")
        sl_col = "sl_price" if "sl_price" in out.columns else (
            "sl" if "sl" in out.columns else None)
        tp_col = "tp_price" if "tp_price" in out.columns else (
            "tp" if "tp" in out.columns else None)
        assert sl_col is not None, f"combo {key}: no SL column"
        assert tp_col is not None, f"combo {key}: no TP column"
        signal_bars = out[out["signal"] != 0]
        if len(signal_bars) > 0:
            assert signal_bars[sl_col].notna().all(), (
                f"combo {key}: signal bars missing SL "
                f"({signal_bars[sl_col].isna().sum()} bars)")
            assert signal_bars[tp_col].notna().all(), (
                f"combo {key}: signal bars missing TP "
                f"({signal_bars[tp_col].isna().sum()} bars)")


# ---------------------------------------------------------------------------
# Standalone runner
# ---------------------------------------------------------------------------

def _run_all() -> int:
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    failures = 0
    for name, fn in tests:
        try:
            fn()
        except Exception:  # noqa: BLE001
            failures += 1
            print(f"FAIL {name}")
            traceback.print_exc()
        else:
            print(f"PASS {name}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_run_all())
