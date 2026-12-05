"""Risk-based XAUUSD position sizing, using only the Python standard library.

``risk_pct`` is in percentage points: 0.5 means 0.5%, not 50%.
With the default contract, stop loss = abs(entry - stop) * 100 * lots.
The model excludes commissions, spread, slippage, and currency conversion;
equity and risk amounts must be denominated in USD for XAUUSD.
"""

from fractions import Fraction
from math import isfinite

__all__ = ["lot_for_risk", "kelly_lite", "explain"]


def _number(name, value):
    """Validate finite numeric inputs and retain their decimal precision."""
    if isinstance(value, (bool, str, bytes)):
        raise ValueError(f"{name} must be a finite number")
    try:
        if not isfinite(value):
            raise ValueError
        return Fraction(str(value))
    except (TypeError, ValueError, OverflowError, ZeroDivisionError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc


def _finite_float(name, value):
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} is too large") from exc
    if not isfinite(result) or (value != 0 and result == 0):
        raise ValueError(f"{name} cannot be represented as a finite float")
    return result


def lot_for_risk(equity, risk_pct, entry_price, sl_price,
                 contract_size=100.0, min_lot=0.01, step=0.01,
                 hard_max_lot=0.03) -> dict:
    """Return ``lot, risk_amount, price_distance, capped, reason``.

    ``risk_amount`` is the requested USD risk budget, not the final lot's
    stop-loss amount. Positive prices work for either long or short trades.
    All inputs must be finite and positive, with 0 < risk_pct <= 100.

    Lots are multiples of ``step`` measured from zero. The risk-based lot
    is floored to that grid, then raised to the smallest grid lot >= min_lot
    if necessary. ``reason`` flags ``min_lot_exceeds_risk_budget`` whenever
    this minimum trade would exceed the budget.

    The effective ceiling is min(hard_max_lot, 0.03); callers can only
    tighten the user's absolute 0.03 safety cap. ``capped`` is true when
    the raw risk-based lot reaches/exceeds that ceiling or the final lot
    equals it. An off-grid ceiling is rounded down. Impossible minimum,
    step, or ceiling combinations raise ValueError rather than violate
    the cap. Decimal-string rational arithmetic avoids float floor errors.
    """
    values = {
        name: _number(name, value)
        for name, value in (
            ("equity", equity), ("risk_pct", risk_pct),
            ("entry_price", entry_price), ("sl_price", sl_price),
            ("contract_size", contract_size), ("min_lot", min_lot),
            ("step", step), ("hard_max_lot", hard_max_lot),
        )
    }
    for name, value in values.items():
        if value <= 0:
            raise ValueError(f"{name} must be positive")
    if values["risk_pct"] > 100:
        raise ValueError("risk_pct must be at most 100 percentage points")

    grid = values["step"]
    ceiling = min(values["hard_max_lot"], Fraction("0.03"))
    minimum_units = -(-values["min_lot"] // grid)
    maximum_units = ceiling // grid
    if minimum_units > maximum_units:
        raise ValueError("No step-aligned lot satisfies min_lot and the safety cap")

    distance = abs(values["entry_price"] - values["sl_price"])
    if distance == 0:
        raise ValueError("entry_price and sl_price must differ")
    budget = values["equity"] * values["risk_pct"] / 100
    loss_per_lot = distance * values["contract_size"]
    raw_lot = budget / loss_per_lot
    units = max(minimum_units, min(raw_lot // grid, maximum_units))
    lot = units * grid
    capped = raw_lot >= ceiling or lot == ceiling

    reasons = []
    if capped:
        reasons.append("hard_max_lot_reached")
    if lot * loss_per_lot > budget:
        reasons.append("min_lot_exceeds_risk_budget")
    return {
        "lot": _finite_float("lot", lot),
        "risk_amount": _finite_float("risk_amount", budget),
        "price_distance": _finite_float("price_distance", distance),
        "capped": capped,
        "reason": "; ".join(reasons) if reasons else "risk_sized",
    }


def kelly_lite(win_rate, payoff_ratio, fraction=0.25) -> float:
    """Suggest risk percentage points from fractional Kelly, capped at 1%.

    win_rate is a probability in [0, 1]; payoff_ratio is average win /
    average loss and must be positive. fraction is in [0, 1], defaulting
    to quarter Kelly. Negative or zero estimated edge returns 0.0 (skip
    trading); lot_for_risk deliberately requires a positive risk budget.
    Formula: 100 * fraction * (p - (1-p)/payoff_ratio), clamped to [0, 1].
    """
    probability = _number("win_rate", win_rate)
    payoff = _number("payoff_ratio", payoff_ratio)
    multiplier = _number("fraction", fraction)
    if not 0 <= probability <= 1:
        raise ValueError("win_rate must be between 0 and 1")
    if payoff <= 0:
        raise ValueError("payoff_ratio must be positive")
    if not 0 <= multiplier <= 1:
        raise ValueError("fraction must be between 0 and 1")
    suggested = 100 * multiplier * (probability - (1 - probability) / payoff)
    return float(max(Fraction(0), min(Fraction(1), suggested)))


def explain(result) -> str:
    """Describe a lot_for_risk result in Chinese without changing it."""
    message = (
        f"建议仓位 {result['lot']:.8f}".rstrip("0").rstrip(".")
        + f" 手；风险预算 {result['risk_amount']:.2f} 美元；"
        + f"止损价差 {result['price_distance']:.8f}".rstrip("0").rstrip(".")
        + " 美元/盎司。"
    )
    if result["capped"]:
        message += "已触及硬性仓位上限（最高 0.03 手），按允许步长向下取整。"
    if "min_lot_exceeds_risk_budget" in result["reason"]:
        message += "警告：最低可交易手数的止损金额已超出风险预算。"
    elif not result["capped"]:
        message += "已按手数步长向下取整，并满足最低手数要求。"
    return message


def _self_test():
    """Hand-checkable examples and safety boundary regression checks."""
    capped = lot_for_risk(10000, 0.5, 2650, 2645)
    assert capped.get("lot") == 0.03, capped  # $50 / ($5 * 100) = 0.10
    assert capped["capped"] is True
    assert capped["risk_amount"] == 50.0
    assert capped["price_distance"] == 5.0

    wide = lot_for_risk(10000, 0.5, 2650, 2600)
    assert wide["lot"] == 0.01, wide  # $50 / ($50 * 100) = 0.01
    assert wide["capped"] is False

    minimum = lot_for_risk(10000, 0.5, 2650, 2550)
    assert minimum["lot"] == 0.01
    assert "min_lot_exceeds_risk_budget" in minimum["reason"]
    assert minimum["capped"] is False
    assert lot_for_risk(10000, 0.5, 2645, 2650) == capped
    assert lot_for_risk(10000, 0.5, 2650, 2630)["lot"] == 0.02
    assert lot_for_risk(10000, 0.5, 2650, 2645,
                        hard_max_lot=10)["lot"] == 0.03
    assert lot_for_risk(10000, 0.5, 2650, 2645,
                        hard_max_lot=0.025)["lot"] == 0.02
    assert lot_for_risk(10000, 0.03, 2650, 2649)["capped"] is True
    assert lot_for_risk(10000, 0.029, 2650, 2649)["lot"] == 0.02
    assert lot_for_risk(10000, 0.5, 2650, 2645,
                        min_lot=0.015)["lot"] == 0.03

    assert kelly_lite(0.5, 1) == 0.0
    assert kelly_lite(0.4, 1) == 0.0
    assert abs(kelly_lite(0.51, 1, 0.25) - 0.5) < 1e-12
    assert kelly_lite(0.6, 2) == 1.0
    assert kelly_lite(1, 2, 0) == 0.0
    assert "0.03" in explain(capped)
    assert "超出风险预算" in explain(minimum)

    invalid_calls = [
        lambda: lot_for_risk(10000, 0.5, 2650, 2650),
        lambda: lot_for_risk(float("nan"), 0.5, 2650, 2645),
        lambda: lot_for_risk(10000, -1, 2650, 2645),
        lambda: lot_for_risk(10000, 0.5, 2650, 2645, step=0),
        lambda: lot_for_risk(10000, 0.5, 2650, 2645, min_lot=0.04),
        lambda: lot_for_risk(10000, 0.5, 2650, 2645, step=0.04),
        lambda: kelly_lite(1.1, 2),
        lambda: kelly_lite(0.5, 0),
        lambda: kelly_lite(0.5, 2, float("inf")),
    ]
    for call in invalid_calls:
        try:
            call()
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid input was accepted")

    print("All position sizing self-tests passed.")
    print(explain(capped))
    print(explain(wide))
    print(explain(minimum))


if __name__ == "__main__":
    _self_test()
