"""Framework-free strategy-hunter handlers and optional FastAPI adapter.

Only owner-triggered intake/research operations are exposed here. There is no
strategy registration, backtest execution, auto-adoption or live-trading route.
Handler results follow sibling modules: {ok, candidate/candidates/...} on
success, {ok: False, error, reason} on refusal. Wiring into main is separate.
"""
from __future__ import annotations

import re
from typing import Any

try:
    from ..ai.strategy_hunter import get_hunter
except Exception:
    try:
        from app.ai.strategy_hunter import get_hunter
    except Exception:
        get_hunter = None

UNAVAILABLE_REASON = 'strategy hunter unavailable / 策略猎手不可用'
_STATE = {'hunter': None}


def set_hunter(hunter: Any) -> None:
    _STATE['hunter'] = hunter


def reset_state() -> None:
    _STATE['hunter'] = None


def get_hunter_instance():
    if _STATE['hunter'] is not None:
        return _STATE['hunter']
    return get_hunter() if get_hunter is not None else None


def _error(reason: str) -> dict:
    return {'ok': False, 'error': reason, 'reason': reason}


def _invoke(operation: str, payload: dict | None = None, candidate_id: str | None = None) -> dict:
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        return _error('payload must be a JSON object')
    try:
        hunter = get_hunter_instance()
        if hunter is None:
            return _error(UNAVAILABLE_REASON)
        if operation == 'list':
            candidates = hunter.list_candidates(stage=payload.get('stage'))
            return {'ok': True, 'candidates': candidates, 'count': len(candidates)}
        if operation == 'add':
            # Deliberately whitelist fields: clients cannot inject stage/spec/
            # backtest_metrics/recommendation through candidate creation.
            candidate = hunter.add_candidate(**{k: payload[k] for k in (
                'title', 'source_url', 'source_type', 'license_note', 'raw_text', 'notes') if k in payload})
        elif operation == 'fetch':
            result = hunter.fetch_from_url(payload.get('url'))
            return {'ok': True, **result}
        elif operation in ('extract_spec', 'queue_for_intake', 'recommend'):
            candidate = getattr(hunter, operation)(candidate_id)
        elif operation in ('record_backtest', 'record_optimization'):
            key = 'backtest_ref' if operation == 'record_backtest' else 'optimization_ref'
            candidate = getattr(hunter, operation)(candidate_id, payload.get(key), payload.get('metrics'))
        else:
            return _error('Unknown strategy hunter operation')
        return {'ok': True, 'candidate': candidate}
    except (ValueError, TypeError) as exc:
        return _error(str(exc))
    except Exception as exc:
        # Avoid leaking provider transport messages, source contents or secrets.
        return _error(f'Strategy hunter operation failed ({type(exc).__name__})')


def list_candidates(payload: dict | None = None) -> dict:
    return _invoke('list', payload)


def add_candidate(payload: dict | None = None) -> dict:
    return _invoke('add', payload)


def fetch_source(payload: dict | None = None) -> dict:
    return _invoke('fetch', payload)


def extract_spec(candidate_id: str, payload: dict | None = None) -> dict:
    return _invoke('extract_spec', payload, candidate_id)


def queue_intake(candidate_id: str, payload: dict | None = None) -> dict:
    return _invoke('queue_for_intake', payload, candidate_id)


def record_backtest(candidate_id: str, payload: dict | None = None) -> dict:
    return _invoke('record_backtest', payload, candidate_id)


def record_optimization(candidate_id: str, payload: dict | None = None) -> dict:
    return _invoke('record_optimization', payload, candidate_id)


def recommend(candidate_id: str, payload: dict | None = None) -> dict:
    return _invoke('recommend', payload, candidate_id)


HANDLERS = {
    ('GET', '/strategy-hunter/candidates'): list_candidates,
    ('POST', '/strategy-hunter/candidates'): add_candidate,
    ('POST', '/strategy-hunter/fetch'): fetch_source,
    ('POST', '/strategy-hunter/{id}/extract-spec'): extract_spec,
    ('POST', '/strategy-hunter/{id}/queue-intake'): queue_intake,
    ('POST', '/strategy-hunter/{id}/record-backtest'): record_backtest,
    ('POST', '/strategy-hunter/{id}/record-optimization'): record_optimization,
    ('POST', '/strategy-hunter/{id}/recommend'): recommend,
}


def dispatch(method: str, path: str, payload: dict | None = None) -> dict:
    method = method.upper()
    path = '/' + path.strip('/')
    handler = HANDLERS.get((method, path))
    if handler is not None and '{id}' not in path:
        return handler(payload)
    match = re.fullmatch(r'/strategy-hunter/([^/]+)/([^/]+)', path)
    if match:
        candidate_id, action = match.groups()
        handler = HANDLERS.get((method, '/strategy-hunter/{id}/' + action))
        if handler is not None:
            return handler(candidate_id, payload)
    return _error(f'No route for {method} {path}')


router = None
try:
    from fastapi import APIRouter, Body

    router = APIRouter()

    @router.get('/strategy-hunter/candidates')
    def _api_list(stage: str | None = None):
        return list_candidates({'stage': stage})

    @router.post('/strategy-hunter/candidates')
    def _api_add(payload: dict = Body(default=None)):
        return add_candidate(payload)

    @router.post('/strategy-hunter/fetch')
    def _api_fetch(payload: dict = Body(default=None)):
        return fetch_source(payload)

    @router.post('/strategy-hunter/{id}/extract-spec')
    def _api_extract(id: str):
        return extract_spec(id)

    @router.post('/strategy-hunter/{id}/queue-intake')
    def _api_queue(id: str):
        return queue_intake(id)

    @router.post('/strategy-hunter/{id}/record-backtest')
    def _api_backtest(id: str, payload: dict = Body(default=None)):
        return record_backtest(id, payload)

    @router.post('/strategy-hunter/{id}/record-optimization')
    def _api_optimization(id: str, payload: dict = Body(default=None)):
        return record_optimization(id, payload)

    @router.post('/strategy-hunter/{id}/recommend')
    def _api_recommend(id: str):
        return recommend(id)
except Exception:
    router = None


def register_routes(app: Any) -> Any:
    if router is not None and app is not None:
        app.include_router(router)
    return app


__all__ = ['router', 'register_routes', 'dispatch', 'HANDLERS', 'set_hunter',
           'reset_state', 'get_hunter_instance', 'list_candidates', 'add_candidate',
           'fetch_source', 'extract_spec', 'queue_intake', 'record_backtest',
           'record_optimization', 'recommend']
