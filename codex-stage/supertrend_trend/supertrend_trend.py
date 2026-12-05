"""Supertrend flip entries and line-based hard stops for XAUUSD.

Pass completed bars in chronological order to ``generate_signals``. Entries
are evaluated at each bar's close; a warm-up-to-trend transition is not an
entry. The hard SL is the shared Supertrend line, and TP is ``rr`` times
the distance from close to SL. The optional EMA filter requires close above
the EMA for buys and below it for sells; blocked flips are not deferred.

``on_tick`` uses the latest bar from ``tick['bars']`` (or ``tick['df']``),
otherwise the last line calculated by this instance. Supply completed bars
regularly to keep that cache current. Only stops aligned with the current
trend and strictly behind bid (long) / ask (short) are proposed. No orders
are placed here; the executor remains responsible for broker constraints.

Run ``python3 supertrend_trend.py`` for the deterministic self-test.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

# Normal package imports also work when this file is installed in strategies.
# The standalone staging script discovers the backend without copying its
# implementation or writing bytecode outside this directory.
import sys
from pathlib import Path

_saved_bytecode = sys.dont_write_bytecode
sys.dont_write_bytecode = True
_backend_path = None
try:
    if __package__:
        from .base import BaseStrategy
        from ..indicators.library import supertrend
    else:
        for _parent in Path(__file__).resolve().parents:
            _candidate = _parent / "backend"
            if (_candidate / "app" / "strategies" / "base.py").is_file():
                _backend_path = str(_candidate)
                sys.path.insert(0, _backend_path)
                break
        from app.strategies.base import BaseStrategy
        from app.indicators.library import supertrend
finally:
    if _backend_path is not None:
        sys.path.remove(_backend_path)
    sys.dont_write_bytecode = _saved_bytecode

__all__ = ["SupertrendTrendStrategy", "DEFAULT_PARAMS", "PARAM_GRID"]

DEFAULT_PARAMS = {
    "period": 10,              # Supertrend ATR lookback in bars.
    "multiplier": 3.0,         # Supertrend ATR band multiplier.
    "rr": 2.0,                 # TP distance / hard-SL distance.
    "use_ema_filter": False,
    "ema_period": 200,
    "trail_min_step": 0.0,     # Minimum SL improvement in price units.
}

PARAM_GRID = {
    "period": [7, 10, 14],
    "multiplier": [2.0, 3.0, 4.0],
    "rr": [1.5, 2.0, 3.0],
    "use_ema_filter": [False, True],
    "ema_period": [50, 100, 200],
}


class SupertrendTrendStrategy(BaseStrategy):
    """Trade real direction flips; trail own positions along Supertrend."""

    name = "supertrend_trend"
    description = "Supertrend flips with hard line stops, RR targets and optional EMA filter."
    default_params = DEFAULT_PARAMS
    param_grid = PARAM_GRID

    def __init__(self, magic_number: int, symbol: str = "XAUUSD",
                 params: dict | None = None):
        super().__init__(magic_number, symbol, params)
        for key in ("period", "ema_period"):
            value = self.params[key]
            try:
                valid = not isinstance(value, bool) and int(value) == float(value) and int(value) >= 1
            except (TypeError, ValueError, OverflowError):
                valid = False
            if not valid:
                raise ValueError(f"{key} must be an integer >= 1")
            self.params[key] = int(value)
        for key in ("multiplier", "rr", "trail_min_step"):
            value = self._number(self.params[key])
            if value is None or value < 0 or (key != "trail_min_step" and value == 0):
                raise ValueError(f"{key} must be finite and {'nonnegative' if key == 'trail_min_step' else 'positive'}")
            self.params[key] = value
        if not isinstance(self.params["use_ema_filter"], (bool, np.bool_)):
            raise ValueError("use_ema_filter must be boolean")
        self._last_line: float | None = None
        self._last_direction = 0

    @staticmethod
    def _number(value) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if np.isfinite(number) else None

    def _indicator(self, df: pd.DataFrame) -> pd.DataFrame:
        # Clear first: empty/invalid latest history must not reuse an older line.
        self._last_line, self._last_direction = None, 0
        indicator = supertrend(df, period=self.params["period"],
                               multiplier=self.params["multiplier"])
        if len(indicator):
            line = self._number(indicator["supertrend"].iloc[-1])
            direction = int(indicator["direction"].iloc[-1])
            if line is not None and line > 0 and direction in (-1, 1):
                self._last_line, self._last_direction = line, direction
        return indicator

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        if df is None or df.empty:
            self._last_line, self._last_direction = None, 0
            return super().generate_signals(df)
        out = self.empty_signals(df)
        indicator = self._indicator(df)
        close = df["close"].astype(float)
        line, direction = indicator["supertrend"], indicator["direction"]
        previous = direction.shift(1)
        long = direction.eq(1) & previous.eq(-1)
        short = direction.eq(-1) & previous.eq(1)
        if self.params["use_ema_filter"]:
            average = self.ema(close, self.params["ema_period"])
            long &= close.gt(average)
            short &= close.lt(average)
        valid = np.isfinite(close) & np.isfinite(line) & close.gt(0) & line.gt(0)
        long &= valid & close.gt(line)
        short &= valid & close.lt(line)
        out.loc[long, "signal"] = 1
        out.loc[short, "signal"] = -1
        active = long | short
        target = close + self.params["rr"] * (close - line)
        active &= np.isfinite(target) & target.gt(0)
        out.loc[~active, "signal"] = 0
        out.loc[active, "sl_price"] = line.loc[active]
        out.loc[active, "tp_price"] = target.loc[active]
        return self.finalize_signals(out)

    @staticmethod
    def _position_direction(position: dict) -> int:
        # Explicit signed direction takes precedence over MT5's 0=buy/1=sell.
        if position.get("direction") is not None:
            raw = position["direction"]
            if raw in (1, -1):
                return int(raw)
        elif position.get("side") is not None:
            raw = position["side"]
        else:
            raw = position.get("type")
            if raw in (0, 1, "0", "1"):
                return 1 if str(raw) == "0" else -1
        if isinstance(raw, str):
            return {"buy": 1, "long": 1, "sell": -1, "short": -1,
                    "1": 1, "-1": -1}.get(raw.lower().strip(), 0)
        return 0

    def on_tick(self, tick: dict, open_positions: list) -> list[dict]:
        """Return stop intents; never loosen a stop or touch another magic."""
        if not isinstance(tick, dict) or not open_positions:
            return []
        if tick.get("symbol", self.symbol) != self.symbol:
            return []
        bars = tick.get("bars", tick.get("df"))
        if isinstance(bars, pd.DataFrame):
            if bars.empty:
                self._last_line, self._last_direction = None, 0
            else:
                self._indicator(bars)
        line, direction = self._last_line, self._last_direction
        if line is None:
            return []
        # A supplied invalid bid/ask is not replaced by a different quote.
        price = self._number(tick.get("bid" if direction == 1 else "ask",
                                      tick.get("last", tick.get("price", tick.get("close")))))
        if price is None or price <= 0 or (price - line) * direction <= 0:
            return []
        actions = []
        for position in open_positions:
            if not isinstance(position, dict):
                continue
            magic = self._number(position.get("magic", position.get("magic_number")))
            if magic != self.magic_number or position.get("symbol", self.symbol) != self.symbol:
                continue
            if self._position_direction(position) != direction:
                continue
            raw_sl = position.get("sl", position.get("sl_price", position.get("stop_loss")))
            old_sl = self._number(raw_sl)
            if old_sl is None and raw_sl is not None:
                continue  # Malformed SL: cannot prove this update tightens it.
            if old_sl is not None and old_sl < 0:
                continue
            if old_sl is not None and old_sl > 0:
                improvement = (line - old_sl) * direction
                if improvement <= 0 or improvement < self.params["trail_min_step"]:
                    continue
            action = self.modify_sl_action(position, line, reason="supertrend_trailing")
            action["magic"] = self.magic_number
            actions.append(action)
        return actions


def _self_test() -> None:
    """Exercise actual shared indicators, signals, and trailing intents."""
    close = np.concatenate([
        np.linspace(2300, 2360, 100), np.linspace(2360, 2220, 120),
        np.linspace(2220, 2400, 140), np.linspace(2400, 2280, 100),
    ])
    bars = pd.DataFrame({
        "time": pd.date_range("2025-01-01", periods=len(close), freq="5min"),
        "open": np.r_[close[0], close[:-1]], "high": close + 1.5,
        "low": close - 1.5, "close": close, "volume": 100,
    }, index=pd.Index(np.arange(len(close)) * 3, name="bar"))
    original = bars.copy(deep=True)
    strategy = SupertrendTrendStrategy(8001)
    out = strategy.generate_signals(bars)
    pd.testing.assert_frame_equal(bars, original)
    assert out is not bars and out.index.equals(bars.index)
    indicator = supertrend(bars, period=10, multiplier=3.0)
    direction = indicator["direction"]
    flips = direction.mul(direction.shift()).eq(-1)
    assert out["signal"].ne(0).equals(flips), "trade only real direction flips"
    assert set(out.loc[flips, "signal"]) == {-1, 1}
    assert pd.api.types.is_integer_dtype(out["signal"])
    assert out.loc[~flips, ["sl_price", "tp_price"]].isna().all().all()
    trades = out.loc[flips]
    np.testing.assert_allclose(trades["sl_price"], indicator.loc[flips, "supertrend"])
    risk = (trades["close"] - trades["sl_price"]) * trades["signal"]
    reward = (trades["tp_price"] - trades["close"]) * trades["signal"]
    assert (risk > 0).all()
    np.testing.assert_allclose(reward / risk, DEFAULT_PARAMS["rr"])
    for length in (1, 9, 100, 130, 250, 400):
        prefix = strategy.generate_signals(bars.iloc[:length])
        pd.testing.assert_frame_equal(prefix, out.iloc[:length])
    filtered_strategy = SupertrendTrendStrategy(
        8001, params={"use_ema_filter": True, "ema_period": 200, "rr": 3.0})
    filtered = filtered_strategy.generate_signals(bars)
    active = filtered["signal"].ne(0)
    assert (active <= flips).all() and active.sum() < flips.sum()
    average = strategy.ema(bars["close"], 200)
    assert ((bars.loc[active, "close"] - average.loc[active])
            * filtered.loc[active, "signal"] > 0).all()
    np.testing.assert_allclose(
        (filtered.loc[active, "tp_price"] - bars.loc[active, "close"])
        / (bars.loc[active, "close"] - filtered.loc[active, "sl_price"]), 3.0)
    for direction_value, length in ((1, 360), (-1, len(bars))):
        strategy.generate_signals(bars.iloc[:length])
        line = float(supertrend(bars.iloc[:length])["supertrend"].iloc[-1])
        price = float(bars["close"].iloc[length - 1])
        position = {"magic": 8001, "symbol": "XAUUSD", "ticket": 42,
                    "type": 0 if direction_value == 1 else 1,
                    "sl": line - direction_value * 5, "tp": 2500.0}
        tick = {"bid": price - .1, "ask": price + .1, "symbol": "XAUUSD"}
        actions = strategy.on_tick(tick, [position, dict(position, magic=99),
                                        dict(position, symbol="EURUSD")])
        assert len(actions) == 1
        assert actions[0]["new_sl"] == line and actions[0]["magic"] == 8001
        assert actions[0]["ticket"] == 42 and actions[0]["new_tp"] == 2500.0
        assert actions[0]["action"] == "modify_sl"
        for fields in ({"direction": direction_value},
                       {"side": "long" if direction_value == 1 else "short"}):
            assert strategy.on_tick(tick, [dict(position, **fields)])
        assert not strategy.on_tick(tick, [dict(position, direction=-direction_value)])
        assert not strategy.on_tick(tick, [dict(position, sl=line)])
        assert not strategy.on_tick(tick, [dict(position, sl=line + direction_value)])
        assert not strategy.on_tick(dict(tick, bid=line, ask=line), [position])
        assert not strategy.on_tick(dict(tick, symbol="EURUSD"), [position])
        assert not strategy.on_tick(dict(tick, bid=np.nan, ask=np.nan), [position])
        assert not strategy.on_tick(tick, [dict(position, magic="invalid")])
        assert not strategy.on_tick(tick, [dict(position, sl=np.nan)])
        fresh = SupertrendTrendStrategy(8001)
        assert not fresh.on_tick(tick, [position])
        assert fresh.on_tick(dict(tick, bars=bars.iloc[:length]), [position])
    assert strategy.generate_signals(bars.iloc[:0]).empty
    assert not strategy.on_tick({"bid": 2300, "ask": 2301}, [position])
    assert strategy.generate_signals(None).empty
    assert not strategy.generate_signals(bars.iloc[:5])["signal"].any()
    for params in ({"period": 0}, {"period": 1.5}, {"multiplier": -1},
                   {"rr": 0}, {"rr": np.inf}, {"ema_period": 0}):
        try:
            SupertrendTrendStrategy(8001, params=params)
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid parameters accepted: {params}")
    print(f"Self-test passed: {len(bars)} bars, {len(trades)} flips; "
          "hard SL, RR, EMA filter, causality, and isolated trailing verified.")


if __name__ == "__main__":
    _self_test()
