"""Tests for backend/app/core/risk_manager.py (RiskManager / RiskConfig).

Covered, per the shared project contract and CODEX_TASK.md:
- an order without a hard stop-loss is rejected (None / 0 / negative SL,
  and an SL on the wrong side of the entry price)
- a lot above the hard cap (hard_max_lot = 0.03) is rejected
- the daily-loss circuit breaker halts trading at the limit (default 3%)
  and a halted manager rejects further orders
- the panic switch blocks orders until reset_panic()
- a valid order (hard SL, lot within caps, sane spread) passes
- extras: spread filter, max-positions cap, max-total-lot cap,
  consecutive-loss breaker, panic close plan, RiskConfig defaults

Runnable both ways:
    python3 -m pytest tests/test_risk.py
    python3 tests/test_risk.py        # plain-python fallback runner
"""

from __future__ import annotations

import os
import sys

# Make ``app`` importable when run from the project root (backend/ holds it).
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BACKEND_DIR = os.path.join(_PROJECT_ROOT, "backend")
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from app.core.risk_manager import RiskConfig, RiskManager  # noqa: E402

PRICE = 2000.0          # reference XAUUSD entry price
BUY_SL = 1995.0         # 5.00 below entry: risk = 5 * 100 * 0.01 = 5.0 (0.05% of 10k)
SELL_SL = 2005.0        # 5.00 above entry


def _fresh_manager(equity: float = 10000.0, **config_kwargs) -> RiskManager:
    """A RiskManager whose trading day has started at ``equity``."""
    rm = RiskManager(config=RiskConfig(**config_kwargs))
    rm.start_day(equity)
    return rm


# ---------------------------------------------------------------------------
# Config defaults (shared contract)
# ---------------------------------------------------------------------------

def test_risk_config_defaults_match_contract():
    cfg = RiskConfig()
    assert cfg.daily_loss_limit_pct == 3.0
    assert cfg.max_positions == 3
    assert cfg.max_total_lot == 0.03
    assert cfg.default_lot == 0.01
    assert cfg.hard_max_lot == 0.03
    assert cfg.max_spread_points == 350
    assert cfg.point == 0.01


# ---------------------------------------------------------------------------
# Valid orders pass
# ---------------------------------------------------------------------------

def test_valid_buy_order_passes():
    rm = _fresh_manager()
    ok, reason = rm.check_order("buy", 0.01, BUY_SL, PRICE)
    assert ok is True, reason
    assert reason == "ok"


def test_valid_sell_order_passes():
    rm = _fresh_manager()
    ok, reason = rm.check_order("sell", 0.01, SELL_SL, PRICE)
    assert ok is True, reason


def test_valid_order_with_numeric_action_passes():
    rm = _fresh_manager()
    ok, reason = rm.check_order(1, 0.01, BUY_SL, PRICE)
    assert ok is True, reason
    ok, reason = rm.check_order(-1, 0.01, SELL_SL, PRICE)
    assert ok is True, reason


def test_lot_exactly_at_hard_cap_passes():
    rm = _fresh_manager()
    ok, reason = rm.check_order("buy", 0.03, BUY_SL, PRICE)
    assert ok is True, reason


# ---------------------------------------------------------------------------
# Hard stop-loss is mandatory
# ---------------------------------------------------------------------------

def test_order_without_sl_rejected_none():
    rm = _fresh_manager()
    ok, reason = rm.check_order("buy", 0.01, None, PRICE)
    assert ok is False
    assert "stop-loss" in reason


def test_order_without_sl_rejected_zero():
    rm = _fresh_manager()
    for bad_sl in (0, 0.0):
        ok, reason = rm.check_order("buy", 0.01, bad_sl, PRICE)
        assert ok is False, bad_sl
        assert "stop-loss" in reason


def test_order_without_sl_rejected_negative_and_sell_side():
    rm = _fresh_manager()
    ok, reason = rm.check_order("sell", 0.01, None, PRICE)
    assert ok is False
    assert "stop-loss" in reason
    ok, reason = rm.check_order("buy", 0.01, -10.0, PRICE)
    assert ok is False
    assert "stop-loss" in reason


def test_sl_on_wrong_side_of_entry_rejected():
    rm = _fresh_manager()
    # Buy SL must be below entry; sell SL must be above entry.
    ok, reason = rm.check_order("buy", 0.01, 2005.0, PRICE)
    assert ok is False
    assert "below" in reason
    ok, reason = rm.check_order("sell", 0.01, 1995.0, PRICE)
    assert ok is False
    assert "above" in reason


# ---------------------------------------------------------------------------
# Lot caps
# ---------------------------------------------------------------------------

def test_lot_above_hard_cap_rejected():
    rm = _fresh_manager()
    for bad_lot in (0.031, 0.04, 0.10, 1.0):
        ok, reason = rm.check_order("buy", bad_lot, BUY_SL, PRICE)
        assert ok is False, bad_lot
        assert "hard max lot" in reason


def test_non_positive_lot_rejected():
    rm = _fresh_manager()
    for bad_lot in (0, 0.0, -0.01):
        ok, reason = rm.check_order("buy", bad_lot, BUY_SL, PRICE)
        assert ok is False, bad_lot
        assert "lot" in reason


def test_total_lot_cap_rejected():
    rm = _fresh_manager()
    # 0.025 already open + 0.01 new = 0.035 > max_total_lot 0.03.
    ok, reason = rm.check_order(
        "buy", 0.01, BUY_SL, PRICE, open_total_lot=0.025
    )
    assert ok is False
    assert "total lot" in reason


def test_max_positions_cap_rejected():
    rm = _fresh_manager()
    ok, reason = rm.check_order(
        "buy", 0.01, BUY_SL, PRICE, open_positions_count=3
    )
    assert ok is False
    assert "max positions" in reason
    # One slot still free passes.
    ok, reason = rm.check_order(
        "buy", 0.01, BUY_SL, PRICE, open_positions_count=2
    )
    assert ok is True, reason


# ---------------------------------------------------------------------------
# Daily loss circuit breaker
# ---------------------------------------------------------------------------

def test_daily_loss_halt_triggers_at_limit():
    rm = _fresh_manager(equity=10000.0)
    # -2% is still inside the 3% daily limit.
    assert rm.update_equity(9800.0) is False
    assert rm.halted is False
    # Exactly -3% trips the breaker (>= limit).
    assert rm.update_equity(9700.0) is True
    assert rm.halted is True
    assert "daily loss" in rm.halt_reason


def test_daily_loss_halt_triggers_beyond_limit():
    rm = _fresh_manager(equity=10000.0)
    assert rm.update_equity(9600.0) is True  # -4%
    assert rm.halted is True


def test_halted_manager_rejects_orders():
    rm = _fresh_manager(equity=10000.0)
    rm.update_equity(9000.0)  # -10% day: halted
    assert rm.halted is True
    ok, reason = rm.check_order("buy", 0.01, BUY_SL, PRICE)
    assert ok is False
    assert "halted" in reason


def test_small_loss_does_not_halt_and_orders_still_pass():
    rm = _fresh_manager(equity=10000.0)
    assert rm.update_equity(9950.0) is False  # -0.5%
    ok, reason = rm.check_order("buy", 0.01, BUY_SL, PRICE)
    assert ok is True, reason


def test_custom_daily_loss_limit_respected():
    # CODEX_TASK.md specifies a 3% default, not a hard daily-loss cap.
    assert RiskConfig().daily_loss_limit_pct == 3.0
    rm = _fresh_manager(equity=10000.0, daily_loss_limit_pct=5.0)
    assert rm.config.daily_loss_limit_pct == 5.0
    assert rm.update_equity(9600.0) is False  # -4% < 5% custom limit
    assert rm.update_equity(9500.0) is True   # exactly -5% trips custom limit


# ---------------------------------------------------------------------------
# Panic switch
# ---------------------------------------------------------------------------

def test_panic_blocks_orders():
    rm = _fresh_manager()
    ok, _ = rm.check_order("buy", 0.01, BUY_SL, PRICE)
    assert ok is True
    rm.panic()
    assert rm.panicked is True
    assert rm.halted is True
    ok, reason = rm.check_order("buy", 0.01, BUY_SL, PRICE)
    assert ok is False
    assert "panic" in reason


def test_reset_panic_restores_trading():
    rm = _fresh_manager()
    rm.panic()
    ok, _ = rm.check_order("buy", 0.01, BUY_SL, PRICE)
    assert ok is False
    rm.reset_panic()
    assert rm.panicked is False
    assert rm.halted is False
    ok, reason = rm.check_order("buy", 0.01, BUY_SL, PRICE)
    assert ok is True, reason


def test_panic_survives_start_day():
    # A new day must NOT silently clear a manual panic.
    rm = _fresh_manager()
    rm.panic()
    rm.start_day(10000.0)
    assert rm.panicked is True
    ok, reason = rm.check_order("buy", 0.01, BUY_SL, PRICE)
    assert ok is False
    assert "panic" in reason


def test_panic_close_plan_flattens_every_position():
    rm = _fresh_manager()
    positions = [
        {"ticket": 111, "symbol": "XAUUSD", "type": "buy",
         "volume": 0.01, "magic": 51001},
        {"ticket": 222, "symbol": "XAUUSD", "type": "sell",
         "volume": 0.02, "magic": 51002},
    ]
    plan = rm.panic_close_plan(positions)
    assert len(plan) == 2
    by_ticket = {p["ticket"]: p for p in plan}
    assert by_ticket[111]["action"] == "close"
    assert by_ticket[111]["close_action"] == -1  # buy closed by selling
    assert by_ticket[111]["lot"] == 0.01
    assert by_ticket[111]["magic"] == 51001
    assert by_ticket[222]["close_action"] == 1   # sell closed by buying
    assert by_ticket[222]["lot"] == 0.02
    assert rm.panic_close_plan([]) == []


# ---------------------------------------------------------------------------
# Spread filter
# ---------------------------------------------------------------------------

def test_wide_spread_rejected_via_check_order():
    rm = _fresh_manager()
    ok, reason = rm.check_order(
        "buy", 0.01, BUY_SL, PRICE, spread_points=400
    )
    assert ok is False
    assert "spread" in reason
    ok, reason = rm.check_order(
        "buy", 0.01, BUY_SL, PRICE, spread_points=100
    )
    assert ok is True, reason


def test_check_spread_helper():
    rm = _fresh_manager()
    # point = 0.01: ask-bid of 0.50 = 50 points (ok), 4.00 = 400 points (wide).
    ok, _ = rm.check_spread(2000.0, 2000.50)
    assert ok is True
    ok, reason = rm.check_spread(2000.0, 2004.0)
    assert ok is False
    assert "spread" in reason


# ---------------------------------------------------------------------------
# Other breakers / invalid input
# ---------------------------------------------------------------------------

def test_consecutive_losses_halt():
    rm = _fresh_manager(max_consecutive_losses=3)
    assert rm.record_trade_result(-10.0) is False
    assert rm.record_trade_result(-5.0) is False
    assert rm.record_trade_result(-1.0) is True  # 3rd loss in a row
    assert rm.halted is True
    ok, _ = rm.check_order("buy", 0.01, BUY_SL, PRICE)
    assert ok is False


def test_win_resets_consecutive_loss_counter():
    rm = _fresh_manager(max_consecutive_losses=3)
    rm.record_trade_result(-10.0)
    rm.record_trade_result(-10.0)
    rm.record_trade_result(20.0)  # win resets the streak
    assert rm.consecutive_losses == 0
    assert rm.halted is False


def test_invalid_action_rejected():
    rm = _fresh_manager()
    for bad_action in (0, "hold", "", None):
        ok, reason = rm.check_order(bad_action, 0.01, BUY_SL, PRICE)
        assert ok is False, bad_action
        assert "action" in reason


def test_status_snapshot_reports_halt_state():
    rm = _fresh_manager()
    status = rm.status()
    assert status["halted"] is False
    assert status["panicked"] is False
    assert status["day_start_equity"] == 10000.0
    assert status["config"]["hard_max_lot"] == 0.03
    rm.panic()
    assert rm.status()["halted"] is True
    assert rm.status()["panicked"] is True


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
