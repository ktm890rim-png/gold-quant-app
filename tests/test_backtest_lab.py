"""Backtest lab behaviour; also discovered by tests/run_tests.py (no pytest)."""
import csv
import importlib
import io
import json
import math
from pathlib import Path
import sys
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app.api import routes
from app.backtest.engine import run_backtest
from app.core.signal_engine import SignalEngine, apply_mtf_resonance
from app.strategies.registry import STRATEGIES


def bars(n=23):
    close = np.arange(n, dtype=float) + 2300
    return pd.DataFrame({
        'time': pd.date_range('2026-11-02', periods=n, freq='5min'),
        'open': close, 'high': close + 0.5, 'low': close - 0.5,
        'close': close, 'volume': 100,
    })


class FirstBarBuy:
    """A stateful strategy: sharing an instance across windows loses signals."""
    def __init__(self, magic_number=1, symbol='XAUUSD', params=None):
        self.params = dict(params or {})
        self.used = False

    def generate_signals(self, df):
        out = df.copy()
        out['signal'] = 0
        out['sl_price'] = out['close'] - self.params.get('stop', 50)
        out['tp_price'] = out['close'] + 100
        if not self.used and len(out):
            out.iloc[0, out.columns.get_loc('signal')] = 1
        self.used = True
        return out


ENTRY = {'cls': FirstBarBuy, 'magic': 1, 'default_params': {'stop': 50}}


def payload(n=23):
    df = bars(n)
    df['time'] = df['time'].astype(str)
    return dict(strategy_key='lab_test', bars=df.to_dict('records'),
                spread_price=0, slippage_price=0, cost_per_trade=0)


def lab_module():
    return importlib.import_module('app.api.backtest_routes')


def equity_metrics(curve, initial=100, **kwargs):
    return importlib.import_module('app.backtest.results').equity_metrics(
        np.asarray(curve, dtype=float), initial, **kwargs)


def walk_forward(df, strategy=None, **kwargs):
    return importlib.import_module('app.backtest.walkforward').run_walk_forward(
        df, strategy or FirstBarBuy(), spread_price=0, slippage_price=0,
        cost_per_trade=0, **kwargs)


def rejects(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except ValueError:
        return
    raise AssertionError('invalid request should raise ValueError')


def test_equity_metrics_use_bar_returns_sample_sharpe_and_compound_return():
    # Returns [0, +10%, -10%, +10%]; sample std=0.09574271, mean=0.025.
    m = equity_metrics([100, 110, 99, 108.9], bars_per_year=4)
    assert math.isclose(m['sharpe'], 0.5222329678670935)
    assert math.isclose(m['annualized_return_pct'], 8.9)
    assert math.isclose(m['max_drawdown_pct'], 10)
    assert math.isclose(m['calmar'], 0.89)


def test_equity_metrics_m5_annualization_is_independent_of_sample_length():
    # One assumed M5 trading year, with a single 10% loss at its end.
    curve = [100] * (252 * 23 * 12 - 1) + [90]
    m = equity_metrics(curve)
    assert math.isclose(m['annualized_return_pct'], -10)
    assert math.isclose(m['calmar'], -1)
    assert m['sharpe'] < 0


def test_equity_metrics_flat_empty_and_single_point_are_defined():
    for curve in ([], [100], [100, 100]):
        m = equity_metrics(curve)
        assert m['sharpe'] == 0
        assert m['annualized_return_pct'] == 0
        assert m['calmar'] is None  # no drawdown: ratio is undefined
        json.dumps(m, allow_nan=False)


def test_equity_metrics_insolvency_and_overflow_remain_json_safe():
    for curve in ([100, 0, 0], [100, -10, 10], [100, 200]):
        m = equity_metrics(curve)
        json.dumps(m, allow_nan=False)
    assert equity_metrics([100, 0])['annualized_return_pct'] == -100
    assert equity_metrics([100, -10, 10])['sharpe'] is None
    assert equity_metrics([100, 200])['annualized_return_pct'] is None


def test_standard_engine_result_has_annualized_metrics_even_without_trades():
    for df in (bars(), bars(0)):
        result = run_backtest(df, FirstBarBuy())
        assert {'sharpe', 'annualized_return_pct', 'calmar'} <= result['metrics'].keys()


def test_engine_metrics_reconcile_with_equity_curve():
    result = run_backtest(bars(), FirstBarBuy(), spread_price=0,
                          slippage_price=0, cost_per_trade=0)
    expected = equity_metrics(result['equity_curve'], initial=10000)
    for name, value in expected.items():
        actual = result['metrics'][name]
        assert actual == (round(value, 4) if value is not None else None)


def test_walk_forward_covers_every_bar_once_and_resets_strategy_state():
    df = bars()
    original = df.copy(deep=True)
    strategy = FirstBarBuy(params={'stop': 50})
    result = walk_forward(df, strategy)
    windows = result['windows']
    assert [w['bars'] for w in windows] == [5, 5, 5, 4, 4]
    assert [(w['start_index'], w['end_index']) for w in windows] == [
        (0, 5), (5, 10), (10, 15), (15, 19), (19, 23)]
    assert [w['net'] for w in windows] == [3, 3, 3, 2, 2]
    assert all(w['trades'] == 1 for w in windows)
    assert result['consistency_score'] == 100
    assert not strategy.used
    assert strategy.params == {'stop': 50}
    pd.testing.assert_frame_equal(df, original)


def test_walk_forward_summaries_match_independent_engine_runs():
    df = bars(12)
    windows = walk_forward(df, windows=3)['windows']
    for i, window in enumerate(windows):
        result = run_backtest(df.iloc[i * 4:(i + 1) * 4], FirstBarBuy(),
                              spread_price=0, slippage_price=0, cost_per_trade=0)
        assert window['trades'] == result['metrics']['trades']
        assert window['net'] == sum(t['pnl'] for t in result['trades'])
        assert window['profit_factor'] == result['metrics']['profit_factor']
        assert window['max_drawdown_pct'] == result['metrics']['max_drawdown_pct']


def test_walk_forward_consistency_counts_only_strictly_positive_windows():
    df = bars(12)
    df.loc[3, ['open', 'high', 'low', 'close']] = [2300, 2300.5, 2299.5, 2300]
    df.loc[7, ['open', 'high', 'low', 'close']] = [2305, 2305.5, 2304.5, 2305]
    result = walk_forward(df, windows=3)
    assert [w['net'] for w in result['windows']] == [-1, 0, 2]
    assert math.isclose(result['consistency_score'], 100 / 3)


def test_walk_forward_rejects_invalid_or_too_small_windows():
    for windows in (0, -1, 1.5, True, '5', None, 12):
        rejects(walk_forward, bars(20), windows=windows)
    rejects(walk_forward, bars(0))
    rejects(walk_forward, bars(1), windows=1)


def test_walk_forward_rejects_nonsequential_input_before_splitting():
    df = bars(10).iloc[list(range(5, 10)) + list(range(5))]
    rejects(walk_forward, df, windows=2)


def test_walk_forward_route_accepts_default_count_and_fixed_params():
    with patch.dict(STRATEGIES, lab_test=ENTRY):
        request = {**payload(), 'params': {'stop': 0.1}}
        # Unlike the quiet default bars, these lows actually reach the
        # tighter stop after next-bar entry. Ignoring params would win.
        for row in request['bars']:
            row['low'] = row['open'] - 2
        result = lab_module().dispatch('POST', '/backtest/walk-forward', request)
        assert result['ok'], result
        assert result['strategy'] == 'lab_test'
        assert len(result['windows']) == 5
        assert all(w['trades'] == 1 and w['net'] < 0 for w in result['windows'])
        assert result['consistency_score'] == 0
        json.dumps(result, allow_nan=False)


def test_walk_forward_route_rejects_bad_input_and_respects_lot_cap():
    with patch.dict(STRATEGIES, lab_test=ENTRY):
        for change in ({'windows': 0}, {'windows': 99}, {'lot': 0.04},
                       {'strategy_key': 'missing'}, {'bars': []},
                       {'params': []}, {'initial_balance': 'bad'}):
            result = lab_module().dispatch('POST', '/backtest/walk-forward',
                                           {**payload(), **change})
            assert result['ok'] is False, change
            assert result['error']


def test_compare_table_matches_standard_run_metrics_and_preserves_order():
    with patch.dict(STRATEGIES, lab_test=ENTRY, lab_other=ENTRY):
        request = {**payload(), 'strategy_keys': ['lab_other', 'lab_test']}
        result = lab_module().dispatch('POST', '/backtest/compare', request)
        assert result['ok'], result
        assert [row['strategy'] for row in result['rows']] == ['lab_other', 'lab_test']
        standard = routes.run_backtest_handler(payload())['metrics']
        assert {k: v for k, v in result['rows'][0].items() if k != 'strategy'} == standard
        assert set(result['columns']) == set(result['rows'][0])
        json.dumps(result, allow_nan=False)


def test_compare_rejects_invalid_keys_and_reports_engine_errors():
    with patch.dict(STRATEGIES, lab_test=ENTRY):
        for keys in ([], 'lab_test', [1], ['missing'], ['lab_test', 'missing']):
            result = lab_module().dispatch('POST', '/backtest/compare',
                                           {**payload(), 'strategy_keys': keys})
            assert result['ok'] is False, keys
        result = lab_module().dispatch('POST', '/backtest/compare',
            {**payload(), 'strategy_keys': ['lab_test'], 'lot': 0.04})
        assert result['ok'] is False


def test_csv_export_fresh_payload_reconciles_with_standard_trade_records():
    with patch.dict(STRATEGIES, lab_test=ENTRY):
        text = lab_module().dispatch('POST', '/backtest/trades.csv', payload())
        assert isinstance(text, str), text
        exported = list(csv.DictReader(io.StringIO(text)))
        trades = routes.run_backtest_handler(payload())['trades']
        assert len(exported) == len(trades) == 1
        assert exported[0] == {k: str(v) for k, v in trades[0].items()}


def test_csv_export_no_trades_still_includes_header_and_errors_are_not_csv():
    with patch.dict(STRATEGIES, lab_test=ENTRY):
        # Force no valid SL: every entry is skipped.
        text = lab_module().dispatch('POST', '/backtest/trades.csv',
                                     {**payload(), 'params': {'stop': 5000}})
        reader = csv.DictReader(io.StringIO(text))
        assert reader.fieldnames == ['entry_time', 'exit_time', 'action',
            'entry_price', 'exit_price', 'lot', 'pnl', 'exit_reason']
        assert list(reader) == []
        error = lab_module().dispatch('POST', '/backtest/trades.csv', {})
        assert error['ok'] is False


def test_new_endpoints_are_reachable_through_existing_api_dispatch():
    with patch.dict(STRATEGIES, lab_test=ENTRY):
        for path, extra in (('/backtest/walk-forward', {}),
                            ('/backtest/compare', {'strategy_keys': ['lab_test']}),
                            ('/backtest/trades.csv', {})):
            result = routes.dispatch('POST', path, {**payload(), **extra})
            assert isinstance(result, str) or result.get('ok'), result


def test_signal_output_has_strength_and_honest_default_lot():
    signals = SignalEngine({'lab': FirstBarBuy()}).generate(bars())
    assert len(signals) == 1
    signal = signals[0]
    assert 0 <= signal['strength'] <= 1
    assert signal['strength'] == signal['confidence']
    assert signal['suggested_lot'] == 0.01
    assert {'direction', 'confidence', 'reason', 'sl_price', 'tp_price'} <= signal.keys()


def test_blocked_signal_has_zero_strength_and_no_suggested_exposure():
    signals = SignalEngine({'lab': FirstBarBuy(params={'stop': -1})}).generate(
        bars(), include_blocked=True)
    assert len(signals) == 1
    assert signals[0]['blocked']
    assert signals[0]['strength'] == 0
    assert signals[0]['suggested_lot'] == 0


def test_mtf_resonance_keeps_strength_in_sync_without_unblocking_signals():
    raw = SignalEngine({'lab': FirstBarBuy()}).generate(bars())[0]
    for direction in (1, -1):
        adjusted = apply_mtf_resonance([raw], [{'direction': direction}])[0]
        assert adjusted['strength'] == adjusted['confidence']
        assert 0 <= adjusted['strength'] <= 1
        assert adjusted['suggested_lot'] == 0.01
    blocked = {**raw, 'blocked': True, 'confidence': 0, 'strength': 0,
               'suggested_lot': 0}
    adjusted = apply_mtf_resonance([blocked], [{'direction': 1}])[0]
    assert adjusted['confidence'] == adjusted['strength'] == 0
    assert raw['confidence'] == raw['strength']


def test_lab_dispatch_does_not_claim_unknown_routes_exist():
    assert lab_module().dispatch('GET', '/backtest/no-such-route')['ok'] is False
