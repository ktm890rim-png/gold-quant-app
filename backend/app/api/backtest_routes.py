"""Backtest lab endpoints with framework-free handlers and optional FastAPI.

POST /backtest/walk-forward: {strategy_key, windows=5, bars|csv, params?, ...}
POST /backtest/compare: {strategy_keys: [...], bars|csv, params?, ...}
POST /backtest/trades.csv: same fresh-run payload as POST /backtest/run.

There is no persistent run store in the existing API. CSV therefore runs
the supplied payload afresh and returns CSV text, rather than pretending
there is a saved run_id or process-global 'last run'. All endpoints accept
the same bars/csv, fixed params, capital, lot and execution-cost options as
/backtest/run. Strategy selection alone cannot invent a market dataset.
Errors follow sibling modules: {ok: false, error: ...}; HTTP CSV errors are
JSON with status 400. Infinite profit factors are JSON null as in /run.
"""
from __future__ import annotations

import csv
import io
from typing import Optional

from ..backtest.walkforward import run_walk_forward


def _routes():
    # Lazy import: routes.py mounts this sibling router and dispatch table.
    from . import routes
    return routes


def walk_forward(payload: Optional[dict] = None) -> dict:
    routes = _routes()
    payload = dict(payload or {})
    key = payload.get('strategy_key') or payload.get('strategy')
    if not isinstance(key, str) or routes._registry_entry(key) is None:
        return {'ok': False, 'error': 'unknown or missing strategy_key'}
    if not isinstance(payload.get('params', {}), dict):
        return {'ok': False, 'error': 'params must be an object'}
    lot, error = routes._validate_lot(payload.get('lot', 0.01))
    if error:
        return {'ok': False, 'error': error}
    try:
        df = routes.bars_to_df(payload)
        strategy = routes._instantiate_strategy(
            key, payload.get('params'), payload.get('symbol', routes.DEFAULT_SYMBOL))
        settings = {name: float(payload.get(name, default)) for name, default in (
            ('initial_balance', 10000), ('spread_price', 0.30),
            ('slippage_price', 0.05), ('cost_per_trade', 0.36), ('contract_size', 100))}
        result = run_walk_forward(df, strategy, windows=payload.get('windows', 5),
                                  lot=lot, **settings)
        return routes.json_safe({'ok': True, 'strategy': key, 'bars': len(df), **result})
    except Exception as exc:
        return {'ok': False, 'error': 'walk-forward failed: %s' % exc}


def compare(payload: Optional[dict] = None) -> dict:
    """One ordered table, using exactly the existing standard-run metrics."""
    routes = _routes()
    payload = dict(payload or {})
    keys = payload.get('strategy_keys')
    if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
        return {'ok': False, 'error': 'strategy_keys must be a nonempty list of registry keys'}
    unknown = [key for key in keys if routes._registry_entry(key) is None]
    if unknown:
        return {'ok': False, 'error': 'unknown strategies: ' + ', '.join(unknown)}
    if not isinstance(payload.get('params', {}), dict):
        return {'ok': False, 'error': 'params must be an object'}
    rows = []
    for key in keys:
        result = routes.run_backtest_handler({**payload, 'strategy': key, 'strategy_key': key})
        if not result.get('ok'):
            return {'ok': False, 'error': '%s: %s' % (key, result.get('error'))}
        rows.append({'strategy': key, **result['metrics']})
    return {'ok': True, 'columns': list(rows[0]), 'rows': rows}


TRADE_COLUMNS = ('entry_time', 'exit_time', 'action', 'entry_price',
                 'exit_price', 'lot', 'pnl', 'exit_reason')


def trades_csv(payload: Optional[dict] = None):
    """Return fresh-run trade CSV text, or the standard run's error dict."""
    payload = dict(payload or {})
    if not isinstance(payload.get('params', {}), dict):
        return {'ok': False, 'error': 'params must be an object'}
    result = _routes().run_backtest_handler(payload)
    if not result.get('ok'):
        return result
    output = io.StringIO(newline='')
    writer = csv.DictWriter(output, fieldnames=TRADE_COLUMNS)
    writer.writeheader()
    writer.writerows(result['trades'])
    return output.getvalue()


HANDLERS = {
    ('POST', '/backtest/walk-forward'): walk_forward,
    ('POST', '/backtest/compare'): compare,
    ('POST', '/backtest/trades.csv'): trades_csv,
}


def dispatch(method: str, path: str, payload: Optional[dict] = None):
    method, path = method.upper(), '/' + path.strip('/')
    handler = HANDLERS.get((method, path))
    if handler is None:
        return {'ok': False, 'error': 'no route for %s %s' % (method, path)}
    return handler(payload)


router = None
try:  # optional; the plain handlers above never require FastAPI
    from fastapi import APIRouter, Body
    from fastapi.responses import JSONResponse, Response

    router = APIRouter()

    @router.post('/backtest/walk-forward')
    def _api_walk_forward(payload: dict = Body(default={})):
        return walk_forward(payload)

    @router.post('/backtest/compare')
    def _api_compare(payload: dict = Body(default={})):
        return compare(payload)

    @router.post('/backtest/trades.csv')
    def _api_trades_csv(payload: dict = Body(default={})):
        result = trades_csv(payload)
        if isinstance(result, dict):
            return JSONResponse(content=result, status_code=400)
        return Response(content=result, media_type='text/csv', headers={
            'Content-Disposition': 'attachment; filename="trades.csv"'})
except ImportError:  # no fastapi installed
    router = None


def register_routes(app) -> bool:
    if router is None or app is None:
        return False
    app.include_router(router)
    return True
