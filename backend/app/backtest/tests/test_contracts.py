"""Regression checks kept inside the backtest module's ownership boundary.

Run from the repository root:
    PYTHONPATH=backend python3 -m unittest discover -s backend/app/backtest/tests -v
"""
import unittest

import numpy as np
import pandas as pd

from app.backtest.data_validation import validate_dataframe
from app.backtest.engine import run_backtest
from app.backtest.mining import (
    expand_param_grid, grid_search, rank_results, recommendation, score_metrics,
)
from app.indicators import library
from app.indicators.combos import COMBOS, build_combo


def bars(n=180):
    close = 2300 + np.sin(np.arange(n) / 7) * 15 + np.arange(n) * 0.02
    return pd.DataFrame({
        'time': pd.date_range('2026-11-02', periods=n, freq='5min'),
        'open': close, 'high': close + 2, 'low': close - 2,
        'close': close, 'volume': np.full(n, 100.0),
    })


class FixedSignals:
    def __init__(self, signal=1, mutate=False, magic_number=1, symbol='XAUUSD', params=None):
        self.signal = signal
        self.mutate = mutate

    def generate_signals(self, df):
        if self.mutate:
            df['close'] = 99999.0
        out = df.copy()
        out['signal'] = 0.0
        out['sl_price'] = 2200.0
        out['tp_price'] = 2400.0
        out.iloc[0, out.columns.get_loc('signal')] = self.signal
        return out


class Contracts(unittest.TestCase):
    def test_indicators_and_combos_are_truncation_safe(self):
        df = bars()
        functions = [getattr(library, name) for name in library.__all__]
        functions += [preset['signal'] for preset in COMBOS.values()]
        functions += [build_combo(['ema', 'rsi', 'atr'])['signal']]
        for fn in functions:
            full = fn(df)
            for cut in (1, 14, 53, 100, 179):
                with self.subTest(function=fn.__name__, cut=cut):
                    actual = fn(df.iloc[:cut])
                    expected = full.iloc[:cut]
                    if isinstance(actual, pd.DataFrame):
                        pd.testing.assert_frame_equal(actual, expected)
                    else:
                        pd.testing.assert_series_equal(actual, expected)

    def test_negative_ichimoku_displacement_is_rejected(self):
        with self.assertRaises(ValueError):
            library.ichimoku(bars(), displacement=-1)

    def test_vwap_zero_volume_has_no_weight_after_first_trade(self):
        df = bars(3)
        df['volume'] = [0, 100, 0]
        typical = (df.high + df.low + df.close) / 3
        self.assertAlmostEqual(library.vwap(df).iloc[-1], typical.iloc[1])

    def test_vwap_all_zero_volume_uses_causal_session_mean(self):
        df = bars(3)
        df['volume'] = 0
        typical = (df.high + df.low + df.close) / 3
        np.testing.assert_allclose(library.vwap(df), typical.expanding().mean())

    def test_combo_supports_duplicate_dataframe_index_labels(self):
        df = bars()
        expected = COMBOS['breakout_combo']['signal'](df)
        self.assertTrue((expected.signal != 0).any())
        df.index = np.zeros(len(df), dtype=int)
        actual = COMBOS['breakout_combo']['signal'](df).reset_index(drop=True)
        pd.testing.assert_frame_equal(actual, expected)

    def test_combo_rejects_nonfinite_or_wrong_side_stop_distance(self):
        for distance in (float('inf'), float('nan'), 0, -2):
            with self.subTest(distance=distance):
                out = COMBOS['breakout_combo']['signal'](bars(), {'sl_atr_mult': distance})
                self.assertFalse((out.signal != 0).any())

    def test_precision_defaults_to_xauusd_two_decimals(self):
        df = bars(4).round(2)
        self.assertTrue(validate_dataframe(df)['ok'])
        df.loc[0, 'close'] = 2300.001
        report = validate_dataframe(df)
        self.assertFalse(report['ok'])
        self.assertTrue(any('precision' in reason for reason in report['errors']))
        self.assertTrue(validate_dataframe(df, price_precision=3)['ok'])
        self.assertTrue(validate_dataframe(df, price_precision=None)['ok'])

    def test_missing_volume_is_rejected(self):
        self.assertFalse(validate_dataframe(bars().drop(columns='volume'))['ok'])

    def test_nonfinite_ohlc_and_volume_are_rejected(self):
        for column in ('open', 'high', 'low', 'close', 'volume'):
            for value in (np.inf, -np.inf, np.nan):
                with self.subTest(column=column, value=value):
                    df = bars().round(2)
                    df.loc[0, column] = value
                    self.assertFalse(validate_dataframe(df)['ok'])

    def test_weekend_closure_is_allowed_even_in_strict_mode(self):
        df = bars(2).round(2)
        df['time'] = pd.to_datetime(['2026-11-06 22:00', '2026-11-09 00:00'])
        report = validate_dataframe(df, timeframe='M5', strict_gaps=True)
        self.assertTrue(report['ok'])
        self.assertTrue(report['gaps'][0]['is_weekend_gap'])

    def test_week_long_outage_is_not_a_weekend_closure(self):
        df = bars(2).round(2)
        df['time'] = pd.to_datetime(['2026-11-06 22:00', '2026-11-16 00:00'])
        report = validate_dataframe(df, timeframe='M5', strict_gaps=True)
        self.assertFalse(report['ok'])
        self.assertFalse(report['gaps'][0]['is_weekend_gap'])

    def test_duplicate_or_decreasing_timestamps_are_rejected(self):
        for order in ([0, 0, 2], [0, 2, 1]):
            df = bars(3).round(2)
            df['time'] = df['time'].iloc[order].to_numpy()
            self.assertFalse(validate_dataframe(df)['ok'])

    def test_invalid_signal_does_not_become_an_order(self):
        for signal in (np.nan, np.inf, -np.inf, 0.5, 2, -2):
            with self.subTest(signal=signal):
                self.assertEqual(run_backtest(bars(3), FixedSignals(signal))['metrics']['trades'], 0)

    def test_invalid_engine_settings_are_rejected(self):
        for settings in ({'lot': -0.01}, {'lot': 0.04}, {'spread_price': -0.1},
                         {'initial_balance': np.nan}, {'contract_size': 0},
                         {'slippage_price': np.inf}, {'cost_per_trade': -1}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                run_backtest(bars(), FixedSignals(), **settings)

    def test_strategy_cannot_mutate_input_or_execution_prices(self):
        df = bars(3)
        before = df.copy(deep=True)
        result = run_backtest(df, FixedSignals(mutate=True))
        pd.testing.assert_frame_equal(df, before)
        self.assertAlmostEqual(result['trades'][0]['entry_price'], df.open.iloc[1] + 0.2, places=5)
        self.assertAlmostEqual(result['trades'][0]['exit_price'], df.close.iloc[-1] - 0.2, places=5)

    def test_equity_includes_liquidation_costs(self):
        df = bars(4)
        df.loc[:, ['open', 'close']] = 2300.0
        df['high'], df['low'] = 2302.0, 2298.0
        result = run_backtest(df, FixedSignals())
        self.assertAlmostEqual(result['equity_curve'][1], 9999.24)
        self.assertAlmostEqual(result['metrics']['final_equity'], 9999.24)

    def test_next_bar_and_conservative_stop_for_both_directions(self):
        for direction in (1, -1):
            class BothTouched(FixedSignals):
                def generate_signals(self, df):
                    out = super().generate_signals(df)
                    out['signal'] = 0
                    out.iloc[0, out.columns.get_loc('signal')] = direction
                    out['sl_price'] = 2300 - direction
                    out['tp_price'] = 2300 + direction
                    return out
            df = bars(2)
            df.loc[:, ['open', 'close']] = 2300.0
            df['high'], df['low'] = 2302.0, 2298.0
            result = run_backtest(df, BothTouched())
            self.assertEqual(len(result['trades']), 1)
            trade = result['trades'][0]
            self.assertEqual(trade['entry_time'], df.time.iloc[1].isoformat())
            self.assertEqual(trade['exit_reason'], 'sl')
            self.assertAlmostEqual(trade['pnl'], -1.76)

    def test_invalid_metrics_are_rejected_with_chinese_reasons(self):
        metrics = dict(trades=40, sharpe=1.0, total_return_pct=2.0,
                       max_drawdown_pct=1.0, profit_factor=1.5)
        for field in metrics:
            for value in (np.nan, -np.inf, np.inf):
                if field == 'profit_factor' and value == np.inf:
                    continue
                with self.subTest(field=field, value=value):
                    result = recommendation(dict(metrics, **{field: value}))
                    self.assertEqual(result['label'], 'REJECT')
                    self.assertTrue(result['reasons'])
                    self.assertTrue(np.isfinite(score_metrics(dict(metrics, **{field: value}))))
        self.assertEqual(recommendation(dict(metrics, profit_factor=np.inf))['label'], 'DEPLOY_PAPER')

    def test_invalid_metrics_cannot_win_ranking_with_a_supplied_score(self):
        metrics = dict(trades=40, sharpe=1.0, total_return_pct=2.0,
                       max_drawdown_pct=1.0, profit_factor=1.5)
        bad = {'metrics': dict(metrics, trades=np.inf), 'score': 100000}
        good = {'metrics': metrics, 'score': 1}
        self.assertIs(rank_results([bad, good])[0], good)

    def test_grid_limits_empty_dimensions_and_endpoint_coverage(self):
        self.assertEqual(expand_param_grid({'x': [1, 2, 3]}, max_combinations=0), [])
        self.assertEqual(expand_param_grid({'x': []}), [])
        self.assertEqual(expand_param_grid({'x': range(100)}, max_combinations=2),
                         [{'x': 0}, {'x': 99}])
        grid = {str(i): range(100) for i in range(12)}
        result = expand_param_grid(grid, max_combinations=2)
        self.assertEqual(result, [dict.fromkeys(sorted(grid), 0), dict.fromkeys(sorted(grid), 99)])

    def test_mining_returns_ranked_top_candidates_with_verdicts_and_reasons(self):
        result = grid_search(bars(), strategy_cls=FixedSignals, magic=1,
                             param_grid={'unused': range(12)}, top_n=10)
        self.assertEqual(len(result), 10)
        self.assertEqual([r['score'] for r in result], sorted([r['score'] for r in result], reverse=True))
        for candidate in result:
            self.assertIn(candidate['recommendation'], ('DEPLOY_PAPER', 'OBSERVE', 'REJECT'))
            self.assertTrue(candidate['reasons'])
            self.assertTrue(any('\u4e00' <= char <= '\u9fff' for reason in candidate['reasons'] for char in reason))


if __name__ == '__main__':
    unittest.main()
