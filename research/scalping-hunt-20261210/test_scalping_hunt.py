"""Causal scalping replay and safety contracts, discovered by run_tests.py."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


def module():
    path = ROOT / 'backend/research/scalping_hunt.py'
    assert path.exists(), 'scalping research replay is not implemented'
    spec = importlib.util.spec_from_file_location('scalping_hunt', path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def market(n=8):
    return pd.DataFrame(dict(time=pd.date_range('2026-06-01 08:00', periods=n, freq='5min', tz='UTC'),
                             open=100., high=100.1, low=99.9, close=100., volume=100.), index=range(n))


def replay(df, **kwargs):
    m = module()
    sig = np.zeros(len(df), dtype=int)
    sig[0] = 1
    return m.replay(df, sig, np.ones(len(df)), start=0, end=len(df), **kwargs)


def test_next_open_and_round_trip_costs():
    d = market(); d.loc[0, ['high', 'low']] = [110, 90]
    r = replay(d, max_minutes=60)
    t = r['trades'][0]
    assert t['entry_bar'] == 1 and t['exit_bar'] == len(d)-1
    assert abs(t['pnl'] + .76) < 1e-8
    assert abs(r['equity'][-1] - (500 + t['pnl'])) < 1e-8


def test_entry_bar_ambiguity_stops_first_and_adverse_gap():
    d = market(); d.loc[1, ['high', 'low']] = [103, 98]
    t = replay(d)['trades'][0]
    assert t['reason'] == 'sl' and t['exit_bar'] == 1
    assert abs(t['pnl'] + 1.76) < 1e-8
    d = market(); d.loc[2, ['open', 'high', 'low', 'close']] = [97, 97.1, 96.9, 97]
    t = replay(d)['trades'][0]
    assert t['exit_quote'] == 97 and abs(t['pnl'] + 3.76) < 1e-8


def test_spread_gate_and_nonpositive_stop_fail_closed():
    assert not replay(market(), spread=.51)['trades']
    m = module(); d = market()
    assert not m.replay(d, np.ones(8), np.zeros(8), 0, 8)['trades']


def test_daily_breaker_and_fold_boundaries():
    m = module(); d = market(30); d['low'] = 98
    r = m.replay(d, np.ones(30), np.ones(30), 0, 30, daily_limit=3)
    assert len(r['trades']) == 2
    r = m.replay(market(), np.ones(8), np.ones(8), 3, 6)
    assert r['trades'][0]['entry_bar'] == 4 and r['trades'][-1]['exit_bar'] == 5


def test_signals_prefix_invariance_and_volume_fail_closed():
    m = module(); d = market(200)
    d['close'] += np.sin(np.arange(200)/5)
    d['open'] = d.close; d['high'] = d.close+.5; d['low'] = d.close-.5
    f = m.features(d)
    for family in m.FAMILIES:
        full = m.signals(d, f, family)
        prefix = m.signals(d.iloc[:151], m.features(d.iloc[:151]), family)
        assert np.array_equal(full[:151], prefix), family
    d['volume'] = 0
    for family in ('vwap_revert', 'vwap_breakout', 'tick_spike'):
        assert not m.signals(d, m.features(d), family).any()


def test_cost_stress_and_mtm_drawdown():
    d = market(); d.loc[2, 'low'] = 99.2
    base = replay(d); stress = replay(d, slip_multiple=3)
    assert abs(base['trades'][0]['pnl'] - stress['trades'][0]['pnl'] - .20) < 1e-8
    assert base['metrics']['dd'] >= .8


def test_qualification_rejects_fragile_or_missing_evidence():
    m = module()
    good = dict(pf=1.5, net=20, trades=50, dd=10, opening_trough=-2,
                positive_week_fraction=.8, worst_week=-3)
    assert not m.rejection_reasons([good, good], good, good)
    fragile = dict(good, pf=.99)
    assert '3x slippage' in ' '.join(m.rejection_reasons([good, good], good, fragile))
    assert m.rejection_reasons([good, good], dict(good, trades=0), good)


def test_expired_position_exits_at_first_post_gap_open_before_new_bar_extremes():
    d = market(4)
    d.loc[2:, 'time'] += pd.Timedelta(hours=2)
    d.loc[2, ['high', 'low', 'close']] = [103., 99.9, 102.]
    t = replay(d)['trades'][0]
    assert t['reason'] == 'timeout_gap' and t['exit_quote'] == 100.
    assert abs(t['pnl'] + .76) < 1e-8


def test_required_m5_snapshot_missing_fails_instead_of_reporting_complete():
    m = module()
    with tempfile.TemporaryDirectory() as directory:
        m.DATA = Path(directory)
        m.REPORTS = Path(directory)
        try:
            m.run_hunt()
        except FileNotFoundError:
            return
    raise AssertionError('required M5 snapshot must fail closed')
