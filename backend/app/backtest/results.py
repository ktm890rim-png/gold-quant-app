"""Equity-curve metrics shared by standard backtests and lab results.

Annualisation assumes XAUUSD M5: 252 trading days/year, 23 tradable
hours/day (one daily maintenance hour), 12 five-minute bars/hour.
This is a fixed trading-bar convention, not elapsed calendar time; missing
bars and broker-specific holidays are not inferred. Risk-free rate is zero.
Undefined ratios and annualisation overflow are None (JSON null), never NaN.
"""
from __future__ import annotations

import math
from typing import Optional

import numpy as np

M5_BARS_PER_YEAR = 252 * 23 * 12


def equity_metrics(equity, initial_balance: float,
                   bars_per_year: float = M5_BARS_PER_YEAR) -> dict:
    """Return annualised sample Sharpe, CAGR (%), max DD (%) and Calmar.

    Equity contains one mark per input bar, excluding starting capital.
    Include the initial capital in returns and drawdown calculations.
    Sharpe uses sample standard deviation (ddof=1), and is zero for fewer
    than two returns or zero variance. Calmar is CAGR/max DD, both in %;
    no drawdown makes it undefined. Nonpositive prior equity makes Sharpe
    undefined; negative equity makes CAGR undefined (zero ends at -100%).
    """
    initial_balance = float(initial_balance)
    bars_per_year = float(bars_per_year)
    if not math.isfinite(initial_balance) or initial_balance <= 0:
        raise ValueError('initial_balance must be finite and positive')
    if not math.isfinite(bars_per_year) or bars_per_year <= 0:
        raise ValueError('bars_per_year must be finite and positive')
    equity = np.asarray(equity, dtype=float)
    if equity.ndim != 1 or not np.isfinite(equity).all():
        raise ValueError('equity must be a finite one-dimensional curve')

    curve = np.concatenate(([initial_balance], equity))
    peaks = np.maximum.accumulate(curve)
    with np.errstate(over='ignore', divide='ignore', invalid='ignore'):
        drawdown = float(np.max((peaks - curve) / peaks) * 100)

    sharpe: Optional[float] = 0.0
    if np.any(curve[:-1] <= 0):
        sharpe = None
    elif equity.size >= 2:
        with np.errstate(over='ignore', divide='ignore', invalid='ignore'):
            returns = np.diff(curve) / curve[:-1]
            std = float(np.std(returns, ddof=1))
            sharpe = float(np.mean(returns) / std * math.sqrt(bars_per_year)) if std else 0.0

    annualized: Optional[float] = 0.0
    if np.any(equity < 0):
        annualized = None
    elif equity.size and equity[-1] == 0:
        annualized = -100.0
    elif equity.size:
        try:
            annualized = math.expm1(
                (math.log(float(equity[-1])) - math.log(initial_balance))
                * bars_per_year / equity.size) * 100
        except OverflowError:
            annualized = None

    calmar = annualized / drawdown if annualized is not None and drawdown > 0 else None
    values = dict(sharpe=sharpe, annualized_return_pct=annualized,
                  max_drawdown_pct=drawdown, calmar=calmar)
    return {key: value if value is None or math.isfinite(value) else None
            for key, value in values.items()}
