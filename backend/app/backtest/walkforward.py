"""Fixed-parameter sequential window evaluation (no fitting or optimisation).

Each nonoverlapping window starts with the same capital and a private copy
of the supplied strategy. Indicators warm up inside that window only; no
signals, positions, state or future bars carry across window boundaries.
The consistency score is the percentage of strictly profitable windows.
"""
from __future__ import annotations

from copy import deepcopy
from numbers import Integral

import pandas as pd

from .data_validation import validate_dataframe
from .engine import run_backtest


def run_walk_forward(df: pd.DataFrame, strategy, windows: int = 5,
                     **backtest_settings) -> dict:
    """Split all bars in order into N nearly equal windows, then backtest.

    Require at least two bars per window so next-bar execution is possible.
    First windows receive any remainder. Start/end indices are positional,
    with end exclusive. ``net`` is USD; PF/DD use the standard metric names
    ``profit_factor``/``max_drawdown_pct``. Score uses unrounded net equity.
    """
    if isinstance(windows, bool) or not isinstance(windows, Integral) or windows < 1:
        raise ValueError('windows must be a positive integer')
    if df is None or len(df) < windows * 2:
        raise ValueError('need at least two bars per window')
    # Validate the whole series first: a time reversal exactly on a split
    # boundary would otherwise be missed by independent window validation.
    report = validate_dataframe(df, price_precision=None)
    if not report['ok']:
        raise ValueError('invalid bars: ' + '; '.join(report['errors']))

    size, remainder = divmod(len(df), windows)
    summaries = []
    start = 0
    positive = 0
    for index in range(windows):
        end = start + size + (index < remainder)
        frame = df.iloc[start:end].copy(deep=True)
        result = run_backtest(frame, deepcopy(strategy), **backtest_settings)
        metrics = result['metrics']
        net = result['equity_curve'][-1] - metrics['initial_balance']
        positive += net > 0
        summaries.append({
            'window': index + 1, 'start_index': start, 'end_index': end,
            'start': str(frame['time'].iloc[0]), 'end': str(frame['time'].iloc[-1]),
            'bars': len(frame), 'trades': metrics['trades'], 'net': round(net, 2),
            'profit_factor': metrics['profit_factor'],
            'max_drawdown_pct': metrics['max_drawdown_pct'],
        })
        start = end
    return {'windows': summaries, 'consistency_score': positive / windows * 100.0}
