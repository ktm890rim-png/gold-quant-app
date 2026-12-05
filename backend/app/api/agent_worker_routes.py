"""Crew roster/activity/outbox APIs, optional FastAPI and plain dispatch.

The application owner must register_routes(app) and drive the injected runtime
from a bar feed or scheduler. This module does not launch background work or
consume/execute outbox proposals. POST with key forces that job; omitted key
runs all currently due jobs. GET endpoints only read snapshots.
"""
from __future__ import annotations

import importlib
import threading
from typing import Any
from urllib.parse import parse_qs

_STATE = {'runtime': None}
_LOCK = threading.RLock()


def set_runtime(runtime: Any) -> Any:
    with _LOCK:
        _STATE['runtime'] = runtime
    return runtime


def reset_state() -> None:
    set_runtime(None)


def get_runtime_instance():
    with _LOCK:
        if _STATE['runtime'] is None:
            package = __package__.rsplit('.api', 1)[0] if __package__ else 'app'
            module = importlib.import_module(f'{package}.ai.agent_workers')
            _STATE['runtime'] = module.WorkerRuntime()
        return _STATE['runtime']


get_runtime = get_runtime_instance


def _error(reason):
    return {'ok': False, 'error': reason, 'reason': reason}


def list_workers(payload=None):
    try:
        roster = get_runtime_instance().roster()
        return dict(ok=True, workers=roster, count=len(roster),
                    scheduling='host-driven tick/bar/event; no background scheduler started')
    except Exception as exc:
        return _error(f'worker roster unavailable ({type(exc).__name__})')


def run_workers(payload=None):
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        return _error('payload must be a JSON object')
    key = payload.get('key')
    if key is not None and (not isinstance(key, str) or not key.strip()):
        return _error('key must be a non-empty worker key')
    try:
        runtime = get_runtime_instance()
        if key is not None and key not in runtime.registry:
            return _error(f'unknown worker: {key}')
        result = runtime.run(key)
        results = result if isinstance(result, list) else [result]
        return dict(ok=all(r.get('kind') not in ('error', 'blocked') for r in results),
                    results=results, count=len(results), proposal_only=True)
    except Exception as exc:
        return _error(f'worker run failed ({type(exc).__name__})')


def worker_activity(payload=None):
    try:
        limit = int((payload or {}).get('limit', 100))
        if not 1 <= limit <= 500:
            return _error('limit must be between 1 and 500')
        entries = get_runtime_instance().activity_snapshot(limit)
        return dict(ok=True, activity=entries, count=len(entries))
    except (ValueError, TypeError):
        return _error('limit must be an integer between 1 and 500')
    except Exception as exc:
        return _error(f'worker activity unavailable ({type(exc).__name__})')


def worker_outbox(payload=None):
    try:
        proposals = get_runtime_instance().outbox_snapshot()
        return dict(ok=True, outbox=proposals, count=len(proposals), proposal_only=True,
                    consumer='not wired here; host must enforce trading-mode approval and risk checks')
    except Exception as exc:
        return _error(f'worker outbox unavailable ({type(exc).__name__})')


HANDLERS = {
    ('GET', '/agent-workers'): list_workers,
    ('POST', '/agent-workers/run'): run_workers,
    ('GET', '/agent-workers/activity'): worker_activity,
    ('GET', '/agent-workers/outbox'): worker_outbox,
}


def dispatch(method, path, payload=None):
    raw_path, _, query = str(path or '').partition('?')
    normalized = '/' + raw_path.strip('/')
    method = str(method).upper()
    handler = HANDLERS.get((method, normalized))
    if handler is None:
        return _error(f'no route for {method} {normalized}')
    if payload is not None and not isinstance(payload, dict):
        return _error('payload must be a JSON object')
    merged = {key: values[-1] for key, values in parse_qs(query).items() if values}
    # A URL query is never an instruction to force a job on POST.
    if method == 'POST':
        merged = {}
    merged.update(payload or {})
    return handler(merged)


router = None
try:
    from fastapi import APIRouter, Body

    router = APIRouter()

    @router.get('/agent-workers')
    def _api_roster():
        return list_workers()

    @router.post('/agent-workers/run')
    def _api_run(payload: dict = Body(default=None)):
        return run_workers(payload)

    @router.get('/agent-workers/activity')
    def _api_activity(limit: int = 100):
        return worker_activity({'limit': limit})

    @router.get('/agent-workers/outbox')
    def _api_outbox():
        return worker_outbox()
except ImportError:
    router = None


def register_routes(app: Any) -> bool:
    if router is None or app is None:
        return False
    app.include_router(router)
    return True


__all__ = ['router', 'register_routes', 'dispatch', 'HANDLERS', 'set_runtime',
           'reset_state', 'get_runtime', 'get_runtime_instance', 'list_workers',
           'run_workers', 'worker_activity', 'worker_outbox']
