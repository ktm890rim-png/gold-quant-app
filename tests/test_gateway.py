"""Tests for mt5-gateway/order_executor.py (GoldOrderExecutor).

Covered, per the shared project contract and CODEX_TASK.md:
- a fake ``MetaTrader5`` module is injected into ``sys.modules`` and the
  executor (loaded via importlib file loading, because the gateway
  folder name ``mt5-gateway`` contains a hyphen) honours it
- spread protection: a spread wider than ``max_spread_points`` (350)
  makes ``check_spread_safe()`` return False and rejects the order
- dry-run: a valid order returns a simulated success and
  ``order_send`` on the (fake) broker is NEVER called
- hard stop-loss: an order with no SL (None / 0) is rejected, always
- extras: lot above the hard cap (0.03) rejected, live sends refused
  while ``GOLDQUANT_LIVE != '1'``, and a live send through the fake
  broker succeeds only when both live and master gates are open

Runnable both ways:
    python3 -m pytest tests/test_gateway.py
    python3 tests/test_gateway.py        # plain-python fallback runner
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
from unittest.mock import patch
from types import SimpleNamespace

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_EXECUTOR_PATH = os.path.join(_PROJECT_ROOT, "mt5-gateway", "order_executor.py")


# ---------------------------------------------------------------------------
# Fake MetaTrader5 module
# ---------------------------------------------------------------------------

class FakeMT5(types.ModuleType):
    """Minimal stand-in for the MetaTrader5 package.

    Prices are driven by the mutable ``bid`` / ``ask`` attributes so a
    test can widen or narrow the spread at will. Every ``order_send``
    call is recorded in ``sent_requests`` so tests can prove dry-run
    never touches the broker.
    """

    def __init__(self, bid: float = 2000.00, ask: float = 2000.30):
        super().__init__("MetaTrader5")
        self.bid = bid
        self.ask = ask
        self.point = 0.01
        self.sent_requests = []
        # MT5 enum constants the executor reads.
        self.ORDER_TYPE_BUY = 0
        self.ORDER_TYPE_SELL = 1
        self.TRADE_ACTION_DEAL = 1
        self.TRADE_ACTION_SLTP = 6
        self.ORDER_TIME_GTC = 0
        self.ORDER_FILLING_FOK = 0
        self.ORDER_FILLING_IOC = 1
        self.ORDER_FILLING_RETURN = 2
        self.TRADE_RETCODE_DONE = 10009

    # -- market data ----------------------------------------------------
    def symbol_info(self, symbol):
        return SimpleNamespace(
            point=self.point,
            trade_tick_size=self.point,
            trade_filling_mode=1,  # FOK flag set
            volume_min=0.01,
            volume_max=100.0,
        )

    def symbol_info_tick(self, symbol):
        return SimpleNamespace(bid=self.bid, ask=self.ask, last=self.bid)

    # -- trading ----------------------------------------------------------
    def order_send(self, request):
        self.sent_requests.append(dict(request))
        return SimpleNamespace(
            retcode=10009,  # TRADE_RETCODE_DONE
            order=123456,
            deal=123457,
            price=request.get("price", 0.0),
            volume=request.get("volume", 0.0),
            comment="fake fill",
        )


def _install_fake(bid: float = 2000.00, ask: float = 2000.30) -> FakeMT5:
    """Put a fresh fake MetaTrader5 into sys.modules and return it."""
    fake = FakeMT5(bid=bid, ask=ask)
    sys.modules["MetaTrader5"] = fake
    return fake


def _load_executor_module():
    """Load order_executor.py by file path (hyphenated folder name)."""
    spec = importlib.util.spec_from_file_location(
        "goldquant_order_executor", _EXECUTOR_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_executor_mod = _load_executor_module()
GoldOrderExecutor = _executor_mod.GoldOrderExecutor

MAGIC = 51001


def _executor(bid: float = 2000.00, ask: float = 2000.30, **kwargs):
    """Fresh executor wired to a fresh fake MT5; returns (executor, fake)."""
    fake = _install_fake(bid=bid, ask=ask)
    kwargs.setdefault("dry_run", True)
    return GoldOrderExecutor(**kwargs), fake


# ---------------------------------------------------------------------------
# Constructor defaults (shared contract)
# ---------------------------------------------------------------------------

def test_executor_defaults_match_contract():
    ex, _fake = _executor()
    assert ex.symbol == "XAUUSD"
    assert ex.max_spread_points == 350
    assert ex.dry_run is True


# ---------------------------------------------------------------------------
# Spread protection
# ---------------------------------------------------------------------------

def test_spread_wide_rejected_by_check_spread_safe():
    # ask - bid = 4.00 with point 0.01 -> 400 points > 350 max.
    ex, _fake = _executor(bid=2000.00, ask=2004.00)
    assert ex.check_spread_safe() is False
    # Explicit bid/ask form must agree.
    assert ex.check_spread_safe(2000.00, 2004.00) is False
    safe, reason = ex.check_spread()
    assert safe is False
    assert "spread" in reason


def test_spread_narrow_is_safe():
    # ask - bid = 0.30 with point 0.01 -> 30 points, well inside 350.
    ex, _fake = _executor(bid=2000.00, ask=2000.30)
    assert ex.check_spread_safe() is True
    assert ex.check_spread_safe(2000.00, 2000.30) is True
    assert abs(ex.current_spread_points() - 30.0) < 1e-9


def test_spread_exactly_at_limit_is_safe():
    # 3.50 / 0.01 = exactly 350 points: at the limit, not above it.
    ex, _fake = _executor(bid=2000.00, ask=2003.50)
    assert ex.check_spread_safe() is True


def test_order_rejected_when_spread_too_wide():
    ex, fake = _executor(bid=2000.00, ask=2004.00)
    result = ex.send_market_order("buy", 0.01, 1995.0, 2010.0, MAGIC)
    assert result["ok"] is False
    assert "spread" in result["reason"]
    assert fake.sent_requests == []  # nothing reached the broker


# ---------------------------------------------------------------------------
# Dry-run orders
# ---------------------------------------------------------------------------

def test_dry_run_buy_order_ok_and_never_sent():
    ex, fake = _executor()  # bid 2000.00 / ask 2000.30, dry_run=True
    result = ex.send_market_order("buy", 0.01, 1995.0, 2010.0, MAGIC)
    assert result["ok"] is True, result
    assert result["simulated"] is True
    assert result["status"] == "dry_run_filled"
    assert result["magic"] == MAGIC
    # The request echoes the validated order, magic-isolated.
    request = result["request"]
    assert request["symbol"] == "XAUUSD"
    assert request["volume"] == 0.01
    assert request["sl"] == 1995.0
    assert request["tp"] == 2010.0
    assert request["magic"] == MAGIC
    # Dry-run must NEVER call the broker.
    assert fake.sent_requests == []


def test_dry_run_sell_order_ok():
    ex, fake = _executor()
    # Sell entry is the bid (2000.00); SL above, TP below.
    result = ex.send_market_order("sell", 0.01, 2005.0, 1990.0, MAGIC)
    assert result["ok"] is True, result
    assert result["action"] == "sell"
    assert fake.sent_requests == []


def test_dry_run_keyword_aliases_ok():
    # AutoTrader-style keyword call: sl_price / tp_price / magic_number.
    ex, fake = _executor()
    result = ex.send_market_order(
        1, lot=0.01, sl_price=1995.0, tp_price=2010.0, magic_number=MAGIC
    )
    assert result["ok"] is True, result
    assert result["request"]["magic"] == MAGIC
    assert fake.sent_requests == []


# ---------------------------------------------------------------------------
# Hard stop-loss is mandatory
# ---------------------------------------------------------------------------

def test_no_sl_rejected_none():
    ex, fake = _executor()
    result = ex.send_market_order("buy", 0.01, None, 2010.0, MAGIC)
    assert result["ok"] is False
    assert "stop-loss" in result["reason"]
    assert fake.sent_requests == []


def test_no_sl_rejected_zero_and_empty():
    ex, fake = _executor()
    for bad_sl in (0, 0.0, ""):
        result = ex.send_market_order("buy", 0.01, bad_sl, 2010.0, MAGIC)
        assert result["ok"] is False, bad_sl
        assert "stop-loss" in result["reason"] or "invalid" in result["reason"]
    assert fake.sent_requests == []


def test_no_sl_rejected_for_sell_too():
    ex, fake = _executor()
    result = ex.send_market_order("sell", 0.01, None, 1990.0, MAGIC)
    assert result["ok"] is False
    assert "stop-loss" in result["reason"]
    assert fake.sent_requests == []


# ---------------------------------------------------------------------------
# Lot cap
# ---------------------------------------------------------------------------

def test_lot_above_hard_cap_rejected():
    ex, fake = _executor()
    for bad_lot in (0.031, 0.04, 0.10, 1.0):
        result = ex.send_market_order("buy", bad_lot, 1995.0, 2010.0, MAGIC)
        assert result["ok"] is False, bad_lot
        assert "lot" in result["reason"]
    assert fake.sent_requests == []


def test_lot_exactly_at_hard_cap_ok_in_dry_run():
    ex, fake = _executor()
    result = ex.send_market_order("buy", 0.03, 1995.0, 2010.0, MAGIC)
    assert result["ok"] is True, result
    assert fake.sent_requests == []


# ---------------------------------------------------------------------------
# Live gate: GOLDQUANT_LIVE
# ---------------------------------------------------------------------------

def test_live_send_refused_without_env_flag():
    ex, fake = _executor(dry_run=False)
    saved = os.environ.pop("GOLDQUANT_LIVE", None)
    try:
        result = ex.send_market_order("buy", 0.01, 1995.0, 2010.0, MAGIC)
    finally:
        if saved is not None:
            os.environ["GOLDQUANT_LIVE"] = saved
    assert result["ok"] is False
    assert "GOLDQUANT_LIVE" in result["reason"]
    assert fake.sent_requests == []  # refused before any broker call


def test_live_send_goes_through_fake_broker_when_env_set():
    ex, fake = _executor(dry_run=False)
    with patch.dict(os.environ, {
        "GOLDQUANT_LIVE": "1",
        "GOLDQUANT_MASTER_LIVE_ENABLED": "1",
    }):
        result = ex.send_market_order("buy", 0.01, 1995.0, 2010.0, MAGIC)
    assert result["ok"] is True, result
    assert result["simulated"] is False
    assert result["status"] == "filled"
    assert len(fake.sent_requests) == 1
    sent = fake.sent_requests[0]
    assert sent["magic"] == MAGIC
    assert sent["sl"] == 1995.0
    assert sent["volume"] == 0.01


def test_live_send_refused_without_master_switch():
    ex, fake = _executor(dry_run=False)
    with patch.dict(os.environ, {
        "GOLDQUANT_LIVE": "1",
        "GOLDQUANT_MASTER_LIVE_ENABLED": "0",
    }):
        result = ex.send_market_order("buy", 0.01, 1995.0, 2010.0, MAGIC)
    assert result["ok"] is False
    assert "master switch" in result["reason"]
    assert fake.sent_requests == []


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
        except Exception as exc:  # noqa: BLE001 - report and continue
            _failed += 1
            print(f"FAIL {_name}: {exc!r}")
        else:
            print(f"PASS {_name}")
    print(f"\n{len(_tests) - _failed}/{len(_tests)} tests passed")
    sys.exit(1 if _failed else 0)
