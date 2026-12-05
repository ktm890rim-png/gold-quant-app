"""Pure margin/exposure estimates, without broker calls or order execution.

Margin = lots * registry contract_size * price / leverage, in the symbol's
QUOTE currency (USD for metals/indices, JPY for JPY crosses). No implicit
currency conversion is performed. Mixed-currency portfolios expose separate
currency totals and total_margin=None rather than add incompatible amounts.
These are linear paper estimates: broker tiers, hedging discounts, exchange
margin rules, spread, fees and slippage are excluded. Index contracts MUST be
confirmed with the broker before live use.

Positions are mappings with symbol, volume (or lot), and action (+1/-1),
side/direction (buy/sell/long/short), or MT5 type (0 buy / 1 sell). Prices
must be current positive numeric marks keyed by registered symbol name.
Existing positions are valued gross without imposing an order lot cap.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from fractions import Fraction
from itertools import combinations
from math import isfinite
import warnings

from .position_sizing import lot_for_risk
from .symbols import get_symbol, normalize_symbol

__all__ = [
    "HARD_MAX_LOT", "margin_required", "portfolio_margin",
    "same_direction_correlation_warnings", "free_margin_projection",
    "max_lot_by_risk",
]

HARD_MAX_LOT = 0.03
_INDEX_SYMBOLS = frozenset(("US30", "NAS100"))
# Qualitative concentration hints, not estimated correlation coefficients.
_CORRELATED_GROUPS = (("XAUUSD", "XAGUSD"), ("EURUSD", "GBPUSD"),
                      ("US30", "NAS100"))


def _number(name, value, *, positive=True):
    if isinstance(value, (bool, str, bytes)):
        raise ValueError(f"{name} must be a finite number")
    try:
        if not isfinite(value):
            raise ValueError
        result = Fraction(str(value))
    except (TypeError, ValueError, OverflowError, ZeroDivisionError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if positive and result <= 0:
        raise ValueError(f"{name} must be positive")
    return result


def _float(value):
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError("calculated amount is too large") from exc
    if not isfinite(result) or (value and not result):
        raise ValueError("calculated amount cannot be represented as a finite float")
    return result


def _currency(symbol):
    return "JPY" if symbol.endswith("JPY") else "USD"


def _broker_warning(symbol):
    return (f"{symbol}: broker-dependent index contract; registry size is a "
            "paper estimate. Confirm contract size and margin rules with broker.")


def _direction(position):
    directions = []
    for field in ("action", "side", "direction", "type"):
        if field not in position:
            continue
        value = position[field]
        if isinstance(value, bool):
            raise ValueError(f"invalid {field}: {value!r}")
        if field == "type":
            direction = 1 if value == 0 else -1 if value == 1 else None
        elif isinstance(value, str):
            direction = {"buy": 1, "long": 1, "sell": -1, "short": -1}.get(
                value.strip().lower())
        else:
            direction = value if value in (-1, 1) else None
        if direction is None:
            raise ValueError(f"invalid {field}: {value!r}")
        directions.append(direction)
    if not directions or len(set(directions)) != 1:
        raise ValueError("position requires an unambiguous buy/long or sell/short direction")
    return directions[0]


def _positions(positions):
    for position in positions:
        if not isinstance(position, Mapping):
            raise ValueError("each position must be a mapping")
        info = get_symbol(position["symbol"])
        lot = _number("volume", position.get("volume", position.get("lot")))
        if "volume" in position and "lot" in position:
            if lot != _number("lot", position["lot"]):
                raise ValueError("position lot and volume disagree")
        yield info, lot, _direction(position)


def margin_required(symbol, lot, price, leverage) -> float:
    """Return gross linear margin in quote currency, without rounding cents.

    All numeric inputs must be finite and positive. Unknown symbols raise
    KeyError. Indices emit UserWarning because their contract is provisional.
    This values existing exposure too, so lots above 0.03 are allowed here;
    order projections and risk sizing enforce the per-order safety cap.
    """
    info = get_symbol(symbol)
    amount = (_number("lot", lot) * _number("contract_size", info["contract_size"])
              * _number("price", price) / _number("leverage", leverage))
    if info["symbol"] in _INDEX_SYMBOLS:
        warnings.warn(_broker_warning(info["symbol"]), UserWarning, stacklevel=2)
    return _float(amount)


def same_direction_correlation_warnings(positions: Iterable[Mapping]) -> list[dict]:
    """Return advisory pair/direction hints for the portfolio agent.

    Examine gross directional holdings, so an opposite hedge does not hide
    a same-direction leg. These static groups suggest concentration only;
    they are not measured correlations, trading signals or a risk veto.
    """
    holdings = set()
    for info, lot, direction in _positions(positions):
        holdings.add((info["symbol"], direction))
    result = []
    for group in _CORRELATED_GROUPS:
        for first, second in combinations(group, 2):
            for direction in (1, -1):
                if (first, direction) in holdings and (second, direction) in holdings:
                    result.append({
                        "code": "same_direction_correlation",
                        "symbols": [first, second],
                        "direction": "long" if direction == 1 else "short",
                        "message": "Potential correlated exposure; qualitative heuristic only.",
                    })
    return result


def portfolio_margin(positions, prices, leverage) -> dict:
    """Aggregate gross margin and gross/net marked exposure by symbol.

    No hedge offsets are assumed. Returns by_symbol, margin_by_currency,
    exposure_by_currency, total_margin, currency, and structured warnings.
    total_margin is 0 for an empty book and None for mixed quote currencies.
    Input mappings are never mutated; a positions generator is consumed once.
    Missing current marks raise KeyError; no entry-price fallback is used.
    """
    leverage = _number("leverage", leverage)
    marks = {}
    for symbol, price in prices.items():
        key = normalize_symbol(symbol)
        if key in marks:
            raise ValueError(f"duplicate normalized price key: {key}")
        marks[key] = price
    grouped = {}
    normalized = []
    for info, lot, direction in _positions(positions):
        symbol = info["symbol"]
        if symbol not in grouped:
            grouped[symbol] = {"long": Fraction(0), "short": Fraction(0)}
        grouped[symbol]["long" if direction == 1 else "short"] += lot
        normalized.append({"symbol": symbol, "lot": lot, "action": direction})
    by_symbol, margins, exposures = {}, {}, {}
    notices = same_direction_correlation_warnings(normalized)
    for symbol, sides in grouped.items():
        info = get_symbol(symbol)
        price = _number(f"price[{symbol}]", marks[symbol])
        contract = _number("contract_size", info["contract_size"])
        gross = sides["long"] + sides["short"]
        net = sides["long"] - sides["short"]
        gross_exposure, net_exposure = gross * contract * price, net * contract * price
        margin = gross_exposure / leverage
        currency = _currency(symbol)
        margins[currency] = margins.get(currency, Fraction(0)) + margin
        totals = exposures.setdefault(currency, {"gross": Fraction(0), "net": Fraction(0)})
        totals["gross"] += gross_exposure
        totals["net"] += net_exposure
        by_symbol[symbol] = {
            "long_lot": _float(sides["long"]), "short_lot": _float(sides["short"]),
            "gross_lot": _float(gross), "net_lot": _float(net),
            "gross_exposure": _float(gross_exposure), "net_exposure": _float(net_exposure),
            "margin_required": _float(margin), "currency": currency,
            "broker_dependent": symbol in _INDEX_SYMBOLS,
        }
        if symbol in _INDEX_SYMBOLS:
            notices.append({"code": "broker_dependent_contract", "symbols": [symbol],
                            "message": _broker_warning(symbol)})
    if len(margins) > 1:
        notices.append({"code": "currency_conversion_required",
                        "message": "Convert quote currencies before computing account-wide margin."})
    return {
        "by_symbol": by_symbol,
        "margin_by_currency": {key: _float(value) for key, value in margins.items()},
        "exposure_by_currency": {key: {k: _float(v) for k, v in values.items()}
                                 for key, values in exposures.items()},
        "total_margin": _float(sum(margins.values())) if len(margins) <= 1 else None,
        "currency": next(iter(margins)) if len(margins) == 1 else None,
        "warnings": notices,
    }


def free_margin_projection(equity, used_margin, symbol, lot, price, leverage,
                           *, currency="USD") -> dict:
    """Project equity - used_margin - new order margin (no hedge offsets).

    equity/used_margin must be in the specified account currency, which must
    equal the symbol's quote currency. Convert externally for other accounts.
    Equity may be negative; used_margin must be nonnegative. New lots above
    0.03 raise ValueError. Sufficient margin is advisory, not order approval:
    the caller must still enforce stop-loss, lot grid and other risk gates.
    """
    info = get_symbol(symbol)
    equity = _number("equity", equity, positive=False)
    used = _number("used_margin", used_margin, positive=False)
    if used < 0:
        raise ValueError("used_margin must be nonnegative")
    lot = _number("lot", lot)
    if lot > Fraction(str(HARD_MAX_LOT)):
        raise ValueError("order exceeds hard_max_lot=0.03")
    currency = str(currency).strip().upper()
    if currency != _currency(info["symbol"]):
        raise ValueError("account and quote currencies differ; explicit conversion is required")
    additional = (_number("contract_size", info["contract_size"]) * lot
                  * _number("price", price) / _number("leverage", leverage))
    free = equity - used - additional
    notices = [_broker_warning(info["symbol"])] if info["symbol"] in _INDEX_SYMBOLS else []
    return {
        "currency": currency, "additional_margin": _float(additional),
        "projected_margin_used": _float(used + additional),
        "projected_free_margin": _float(free), "sufficient_margin": free >= 0,
        "hard_max_lot": HARD_MAX_LOT, "warnings": notices,
    }


def max_lot_by_risk(equity, risk_pct, sl_distance_price, symbol) -> dict:
    """Return position_sizing's result plus explicit symbol/currency/cap.

    risk_pct is percentage points (0.5 means 0.5%). Equity/risk are in the
    quote currency. Delegates grid rounding, minimum-lot budget warnings and
    the immutable 0.03 ceiling to lot_for_risk. A minimum lot can exceed the
    risk budget: reason explicitly flags that case for the caller to reject.
    No currency conversion, commissions, slippage or spread are included.
    """
    info = get_symbol(symbol)
    distance = _number("sl_distance_price", sl_distance_price)
    # Synthetic positive prices preserve the exact distance without float
    # subtraction, including for very small FX stop distances.
    result = lot_for_risk(equity, risk_pct, distance + 1, 1,
                          contract_size=info["contract_size"],
                          min_lot=info["min_lot"], step=info["lot_step"],
                          hard_max_lot=HARD_MAX_LOT)
    result.update(symbol=info["symbol"], currency=_currency(info["symbol"]),
                  hard_max_lot=HARD_MAX_LOT,
                  broker_dependent=info["symbol"] in _INDEX_SYMBOLS)
    return result
