"""Pandas backtest engine for XAUUSD strategies.

Contract (shared across the whole gold-quant-app project):

    run_backtest(df, strategy, initial_balance=10000.0, lot=0.01,
                 spread_price=0.30, slippage_price=0.05,
                 cost_per_trade=0.36, contract_size=100.0)
        -> {
            "metrics": {
                initial_balance, final_equity, total_return_pct,
                max_drawdown_pct, win_rate_pct, profit_factor, sharpe,
                annualized_return_pct, calmar, trades, avg_win, avg_loss,
            },
            "trades": [
                {entry_time, exit_time, action, entry_price, exit_price,
                 lot, pnl, exit_reason},
                ...
            ],
            "equity_curve": [float, ...],   # one mark-to-market value per bar
        }

Execution model
---------------
* ``strategy.generate_signals(df)`` must return a copy of ``df`` with
  ``signal`` (1 / -1 / 0), ``sl_price`` and ``tp_price`` columns.
* A signal on bar *i* is executed at the OPEN of bar *i+1* (next-bar
  execution — no look-ahead).
* One position at a time. Signals arriving while a position is open are
  ignored, except an opposite-direction signal, which closes the position
  at the next bar open (``exit_reason="signal_reverse"``) without
  immediately opening the reverse trade.
* SAFETY: an entry is only taken when the signal bar carries a valid hard
  stop-loss (``sl_price`` present, > 0, and on the correct side of the
  entry). Entries without a hard SL are skipped — the project's
  "no SL, no order" rule applies to backtests too.
* Intrabar exits are CONSERVATIVE: within a bar the stop-loss is checked
  BEFORE the take-profit, so if both are touched by the same bar the SL
  wins. If a bar gaps open beyond the SL/TP, the fill is the bar open
  (the worse, realistic price).
* Costs: half the spread plus slippage is applied adversely on entry and
  on SL/TP/signal exits; ``cost_per_trade`` (flat commission, USD) is
  deducted once per completed trade.
* PnL: ``price_diff * contract_size * lot - cost_per_trade``
  (XAUUSD: 1.0 lot = 100 oz, so 0.01 lot = 1 oz -> $1 per $1 move).

Only pandas / numpy / stdlib are used.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .results import equity_metrics

__all__ = ["run_backtest"]


def _fmt_time(value: Any) -> Any:
    """Return a JSON-friendly representation of a bar timestamp."""
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:
            pass
    return str(value)


def _valid_price(value: Any) -> Optional[float]:
    """Return float(value) if it is a finite number > 0, else None."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f <= 0:
        return None
    return f


def _requested_lot_bounds() -> tuple[float, float]:
    """Return the permitted lower and upper size for signal lot hints."""
    try:
        from ..core.risk_manager import RiskConfig

        config = RiskConfig()
        upper = min(0.03, float(config.hard_max_lot),
                    float(config.max_total_lot))
    except Exception:  # pragma: no cover - risk module has a safe fallback
        upper = 0.03
    return 0.01, upper


def run_backtest(
    df: pd.DataFrame,
    strategy,
    initial_balance: float = 10000.0,
    lot: float = 0.01,
    spread_price: float = 0.30,
    slippage_price: float = 0.05,
    cost_per_trade: float = 0.36,
    contract_size: float = 100.0,
) -> Dict[str, Any]:
    """Run ``strategy`` over OHLC ``df`` and return metrics/trades/equity.

    Parameters
    ----------
    df : DataFrame with columns time, open, high, low, close, volume.
    strategy : object with ``generate_signals(df)`` (see module docstring).
    initial_balance : starting equity in account currency (USD).
    lot : fixed position size in lots (XAUUSD contract = 100 oz per 1.0 lot).
    spread_price : full bid/ask spread in price units (half applied per side).
    slippage_price : adverse slippage applied to market fills, price units.
    cost_per_trade : flat commission per completed trade, account currency.
    contract_size : ounces per 1.0 lot (100 for XAUUSD).
    """
    settings = {
        "initial_balance": initial_balance, "lot": lot,
        "spread_price": spread_price, "slippage_price": slippage_price,
        "cost_per_trade": cost_per_trade, "contract_size": contract_size,
    }
    for name, value in settings.items():
        try:
            number = float(value)
        except (ValueError, TypeError):
            raise ValueError(f"{name} must be numeric") from None
        minimum_ok = number >= 0 if name in ("spread_price", "slippage_price", "cost_per_trade") else number > 0
        if not math.isfinite(number) or not minimum_ok:
            raise ValueError(f"{name} is outside its finite valid range")
        settings[name] = number
    initial_balance, lot = settings["initial_balance"], settings["lot"]
    spread_price, slippage_price = settings["spread_price"], settings["slippage_price"]
    cost_per_trade, contract_size = settings["cost_per_trade"], settings["contract_size"]
    if lot > 0.03:
        raise ValueError("lot exceeds the hard maximum of 0.03")

    empty_metrics = {
        "initial_balance": float(initial_balance),
        "final_equity": float(initial_balance),
        "total_return_pct": 0.0,
        "max_drawdown_pct": 0.0,
        "win_rate_pct": 0.0,
        "profit_factor": 0.0,
        "sharpe": 0.0,
        "annualized_return_pct": 0.0,
        "calmar": None,
        "trades": 0,
        "avg_win": 0.0,
        "avg_loss": 0.0,
    }

    if df is None or len(df) == 0:
        return {"metrics": dict(empty_metrics), "trades": [], "equity_curve": []}

    from .data_validation import validate_dataframe

    validation = validate_dataframe(df, price_precision=None)
    if not validation["ok"]:
        raise ValueError("invalid bars: " + "; ".join(validation["errors"]))
    # Strategies receive a private copy. Their output supplies decisions,
    # never replacement market prices or timestamps for simulated fills.
    sig_df = strategy.generate_signals(df.copy(deep=True))
    if not isinstance(sig_df, pd.DataFrame) or len(sig_df) != len(df) or not sig_df.index.equals(df.index):
        raise ValueError("strategy signals must preserve the bars length and index")

    sig_df = sig_df.reset_index(drop=True)
    bars = df.reset_index(drop=True)
    n = len(bars)

    opens = bars["open"].to_numpy(dtype=float)
    highs = bars["high"].to_numpy(dtype=float)
    lows = bars["low"].to_numpy(dtype=float)
    closes = bars["close"].to_numpy(dtype=float)
    signals = (
        pd.to_numeric(sig_df["signal"], errors="coerce").fillna(0).to_numpy(dtype=float)
        if "signal" in sig_df.columns
        else np.zeros(n)
    )
    sl_col = (
        pd.to_numeric(sig_df["sl_price"], errors="coerce").to_numpy(dtype=float)
        if "sl_price" in sig_df.columns
        else np.full(n, np.nan)
    )
    tp_col = (
        pd.to_numeric(sig_df["tp_price"], errors="coerce").to_numpy(dtype=float)
        if "tp_price" in sig_df.columns
        else np.full(n, np.nan)
    )
    lot_hint_columns = [
        name for name in ("requested_lot", "intended_lot")
        if name in sig_df.columns
    ]
    requested_lots = {
        name: pd.to_numeric(sig_df[name], errors="coerce").to_numpy(dtype=float)
        for name in lot_hint_columns
    }
    has_lot_hint_column = bool(lot_hint_columns)
    if has_lot_hint_column:
        requested_lot_min, requested_lot_max = _requested_lot_bounds()
    signals = np.where(np.isin(signals, (-1, 1)), signals, 0)
    times = bars["time"].tolist()

    half_spread = spread_price / 2.0
    balance = float(initial_balance)
    equity_curve: List[float] = []
    trades: List[Dict[str, Any]] = []
    realised_pnls: List[float] = []

    # Open position state (None when flat).
    pos: Optional[Dict[str, Any]] = None
    # Pending order decided on bar i, executed at open of bar i+1:
    # ("open", direction, sl, tp) or ("close",).
    pending: Optional[tuple] = None

    def close_position(exit_price: float, exit_time: Any, reason: str) -> None:
        nonlocal balance, pos
        assert pos is not None
        direction = pos["direction"]
        diff = (exit_price - pos["entry_price"]) * direction
        trade_lot = pos.get("lot", lot)
        trade_cost = pos.get("cost_per_trade", cost_per_trade)
        pnl = diff * contract_size * trade_lot - trade_cost
        balance += pnl
        realised_pnls.append(float(pnl))
        trades.append(
            {
                "entry_time": pos["entry_time"],
                "exit_time": _fmt_time(exit_time),
                "action": "buy" if direction > 0 else "sell",
                "entry_price": round(float(pos["entry_price"]), 5),
                "exit_price": round(float(exit_price), 5),
                "lot": float(trade_lot),
                "pnl": round(float(pnl), 2),
                "exit_reason": reason,
            }
        )
        pos = None

    for i in range(n):
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]

        # ---- 1. Execute pending order at this bar's open ----------------
        if pending is not None:
            kind = pending[0]
            if kind == "open" and pos is None:
                _, direction, sl, tp, trade_lot, trade_cost = pending
                if direction > 0:  # buy at ask
                    entry = o + half_spread + slippage_price
                else:  # sell at bid
                    entry = o - half_spread - slippage_price
                # Re-validate the hard SL against the actual fill price.
                sl_ok = sl is not None and (
                    (direction > 0 and sl < entry) or (direction < 0 and sl > entry)
                )
                tp_ok = tp is None or (tp - entry) * direction > 0
                if sl_ok and tp_ok:
                    pos = {
                        "direction": direction,
                        "entry_price": entry,
                        "entry_time": _fmt_time(times[i]),
                        "sl": sl,
                        "tp": tp,
                        "lot": trade_lot,
                        "cost_per_trade": trade_cost,
                    }
            elif kind == "close" and pos is not None:
                direction = pos["direction"]
                if direction > 0:  # sell to close at bid
                    exit_price = o - half_spread - slippage_price
                else:  # buy to close at ask
                    exit_price = o + half_spread + slippage_price
                close_position(exit_price, times[i], "signal_reverse")
            pending = None

        # ---- 2. Intrabar SL/TP check (SL strictly before TP) ------------
        if pos is not None:
            direction = pos["direction"]
            sl, tp = pos["sl"], pos["tp"]
            exit_price: Optional[float] = None
            reason: Optional[str] = None
            if direction > 0:  # long
                if o <= sl:  # gapped through the stop
                    exit_price, reason = o - half_spread - slippage_price, "sl"
                elif l <= sl:
                    exit_price, reason = sl - half_spread - slippage_price, "sl"
                elif tp is not None and o >= tp:  # gapped past target
                    exit_price, reason = o - half_spread - slippage_price, "tp"
                elif tp is not None and h >= tp:
                    exit_price, reason = tp - half_spread - slippage_price, "tp"
            else:  # short
                if o >= sl:  # gapped through the stop
                    exit_price, reason = o + half_spread + slippage_price, "sl"
                elif h >= sl:
                    exit_price, reason = sl + half_spread + slippage_price, "sl"
                elif tp is not None and o <= tp:  # gapped past target
                    exit_price, reason = o + half_spread + slippage_price, "tp"
                elif tp is not None and l <= tp:
                    exit_price, reason = tp + half_spread + slippage_price, "tp"
            if exit_price is not None:
                close_position(exit_price, times[i], reason)

        # ---- 3. Read this bar's signal -> schedule next-bar action ------
        if i < n - 1:  # a signal on the last bar can never be executed
            s = signals[i]
            if pos is None and pending is None and s != 0:
                direction = 1 if s > 0 else -1
                sl = _valid_price(sl_col[i])
                tp = _valid_price(tp_col[i])
                # Hard-SL rule: no valid stop on the signal bar -> no trade.
                if sl is not None:
                    if tp is not None and (
                        (direction > 0 and tp <= sl) or (direction < 0 and tp >= sl)
                    ):
                        tp = None  # nonsensical TP; drop it, keep the trade
                    trade_lot, trade_cost = lot, cost_per_trade
                    requested = None
                    for name in lot_hint_columns:
                        candidate = requested_lots[name][i]
                        if math.isfinite(candidate):
                            requested = float(candidate)
                            break
                    if requested is not None:
                        trade_lot = min(
                            requested_lot_max,
                            max(requested_lot_min, requested),
                        )
                        trade_cost = 0.36 * (trade_lot / 0.02)
                    # If account configuration cannot fit the required
                    # minimum size, no hinted-size order can be placed.
                    if requested is None or requested_lot_max >= requested_lot_min:
                        pending = ("open", direction, sl, tp, trade_lot, trade_cost)
            elif pos is not None and s != 0 and (1 if s > 0 else -1) != pos["direction"]:
                pending = ("close",)

        # ---- 4. Mark-to-market equity at this bar's close ---------------
        equity = balance
        if pos is not None:
            liquidation = c - pos["direction"] * (half_spread + slippage_price)
            unrealised = (liquidation - pos["entry_price"]) * pos["direction"] * contract_size * pos.get("lot", lot)
            equity = balance + unrealised - pos.get("cost_per_trade", cost_per_trade)
        equity_curve.append(float(equity))

    # ---- End of data: force-close any open position at the last close ---
    if pos is not None:
        direction = pos["direction"]
        last_close = closes[-1]
        if direction > 0:
            exit_price = last_close - half_spread - slippage_price
        else:
            exit_price = last_close + half_spread + slippage_price
        close_position(exit_price, times[-1], "end_of_data")
        if equity_curve:
            equity_curve[-1] = float(balance)

    equity_arr = np.asarray(equity_curve, dtype=float)
    final_equity = float(balance)
    # XAUUSD M5 annualisation and zero risk-free convention: see results.py.
    curve_metrics = equity_metrics(equity_arr, initial_balance)

    # Classify and aggregate using exact cashflows, not display-rounded PnL.
    pnls = np.asarray(realised_pnls, dtype=float)
    wins = pnls[pnls > 0]
    losses = pnls[pnls < 0]
    gross_profit = float(wins.sum()) if wins.size else 0.0
    gross_loss = float(-losses.sum()) if losses.size else 0.0
    if gross_loss > 0:
        profit_factor = gross_profit / gross_loss
    elif gross_profit > 0:
        profit_factor = float("inf")
    else:
        profit_factor = 0.0

    metrics = {
        "initial_balance": float(initial_balance),
        "final_equity": round(final_equity, 2),
        "total_return_pct": round(
            (final_equity - initial_balance) / initial_balance * 100.0, 4
        )
        if initial_balance
        else 0.0,
        **{key: round(value, 4) if value is not None else None
           for key, value in curve_metrics.items()},
        "win_rate_pct": round(float(wins.size) / pnls.size * 100.0, 4) if pnls.size else 0.0,
        "profit_factor": round(profit_factor, 4) if math.isfinite(profit_factor) else profit_factor,
        "trades": int(pnls.size),
        "avg_win": round(float(wins.mean()), 2) if wins.size else 0.0,
        "avg_loss": round(float(losses.mean()), 2) if losses.size else 0.0,
    }

    return {"metrics": metrics, "trades": trades, "equity_curve": equity_curve}
