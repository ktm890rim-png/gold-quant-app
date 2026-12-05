"""Optional FastAPI + framework-free colleague routes, following sibling APIs.

register_routes(app) mounts the router and attaches always-on runner lifecycle.
Nothing is registered or started merely by importing this module. The host must
supply real worker context/bar events; missing inputs remain visibly blocked.
Trading approval messages never authorize or execute an order here.
"""
from __future__ import annotations

import copy
import importlib
import threading
from urllib.parse import parse_qs

_STATE = {'runtime': None}
_LOCK = threading.RLock()


def _module():
    package = __package__.rsplit('.api', 1)[0] if __package__ else 'app'
    return importlib.import_module(package + '.ai.agent_colleagues')


def set_runtime(runtime):
    with _LOCK:
        previous = _STATE['runtime']
        if previous is not None and previous is not runtime:
            previous.stop()
        _STATE['runtime'] = runtime
    return runtime


def reset_state():
    set_runtime(None)


def get_runtime():
    with _LOCK:
        if _STATE['runtime'] is None:
            _STATE['runtime'] = _module().get_runner()
        return _STATE['runtime']


get_runtime_instance = get_runtime


def _error(reason):
    return dict(ok=False, error=reason, reason=reason)


def _handle(kind, payload=None, key=None):
    if payload is not None and not isinstance(payload, dict):
        return _error('payload must be a JSON object')
    payload = payload or {}
    try:
        module = _module()
        if kind == 'profiles':
            rows = [copy.deepcopy(row) for row in module.PROFILES.values()]
            return dict(ok=True, profiles=rows, count=len(rows), proposal_only=True)
        if kind == 'permissions':
            return dict(ok=True, agent=key, permissions=module.get_permissions(key))
        store = get_runtime().store
        if kind == 'messages':
            rows = store.read_messages(payload.get('channel'), payload.get('limit',100))
            return dict(ok=True, messages=rows, count=len(rows))
        if kind == 'post_message':
            message = store.post_message(payload.get('from_key','user'), payload.get('to_key','team'),
                                         payload.get('kind','chat'), payload.get('text'))
            return dict(ok=True, message=message)
        if kind == 'tasks':
            rows = store.list_tasks(payload.get('to_key',payload.get('agent')), payload.get('status'), payload.get('limit',100))
            return dict(ok=True, tasks=rows, count=len(rows))
        if kind == 'assign_task':
            task = store.assign_task(payload.get('to_key'), payload.get('text'),
                                     payload.get('from_who','user'), payload.get('priority','normal'))
            return dict(ok=True, task=task, proposal_only=True)
        if kind == 'memory':
            return dict(ok=True, agent=key, memory=store.read_memory(key))
        if kind == 'routines':
            rows = store.read_routines(key)
            return dict(ok=True, agent=key, routines=rows, count=len(rows))
        if kind == 'save_routine':
            return dict(ok=True, routine=store.save_routine(key,payload))
        return _error('unknown handler')
    except (ValueError, TypeError, OverflowError) as exc:
        return _error(str(exc))
    except Exception as exc:
        return _error(f'colleague service unavailable ({type(exc).__name__})')


def list_profiles(payload=None):
    return _handle('profiles', payload)


def list_messages(payload=None):
    return _handle('messages', payload)


def post_message(payload=None):
    return _handle('post_message', payload)


def list_tasks(payload=None):
    return _handle('tasks', payload)


def assign_task(payload=None):
    return _handle('assign_task', payload)


HANDLERS = {
    ('GET','/agent-team/profiles'): list_profiles,
    ('GET','/agent-team/messages'): list_messages,
    ('POST','/agent-team/messages'): post_message,
    ('GET','/agent-team/tasks'): list_tasks,
    ('POST','/agent-team/tasks'): assign_task,
}


def dispatch(method, path, payload=None):
    if payload is not None and not isinstance(payload, dict):
        return _error('payload must be a JSON object')
    raw, _, query = str(path or '').partition('?')
    path = '/' + raw.strip('/')
    method = str(method).upper()
    merged = {k:v[-1] for k,v in parse_qs(query).items()} if method=='GET' else {}
    merged.update(payload or {})
    handler = HANDLERS.get((method,path))
    if handler:
        return handler(merged)
    parts = path.strip('/').split('/')
    if len(parts)==3 and parts[0]=='agent-team':
        key, resource = parts[1:]
        if method=='GET' and resource in ('memory','routines','permissions'):
            return _handle(resource, merged, key)
        if method=='POST' and resource=='routines':
            return _handle('save_routine', merged, key)
    return _error(f'no route for {method} {path}')


router = None
try:
    from fastapi import APIRouter, Body
    router = APIRouter()

    @router.get('/agent-team/profiles')
    def _api_profiles():
        return list_profiles()

    @router.get('/agent-team/messages')
    def _api_messages(channel: str = None, limit: int = 100):
        return list_messages(dict(channel=channel,limit=limit))

    @router.post('/agent-team/messages')
    def _api_post_message(payload: dict = Body(default=None)):
        return post_message(payload)

    @router.get('/agent-team/tasks')
    def _api_tasks(to_key: str = None, status: str = None, limit: int = 100):
        return list_tasks(dict(to_key=to_key,status=status,limit=limit))

    @router.post('/agent-team/tasks')
    def _api_assign_task(payload: dict = Body(default=None)):
        return assign_task(payload)

    @router.get('/agent-team/{key}/memory')
    def _api_memory(key: str):
        return _handle('memory',key=key)

    @router.get('/agent-team/{key}/permissions')
    def _api_permissions(key: str):
        return _handle('permissions',key=key)

    @router.get('/agent-team/{key}/routines')
    def _api_routines(key: str):
        return _handle('routines',key=key)

    @router.post('/agent-team/{key}/routines')
    def _api_save_routine(key: str, payload: dict = Body(default=None)):
        return _handle('save_routine',payload,key)
except ImportError:
    router = None


def _start_runtime():
    get_runtime().start()


def _stop_runtime():
    with _LOCK:
        runtime = _STATE['runtime']
    if runtime is not None:
        runtime.stop()


def register_routes(app):
    if router is None or app is None:
        return False
    app.include_router(router)
    app.add_event_handler('startup', _start_runtime)
    app.add_event_handler('shutdown', _stop_runtime)
    return True


__all__ = ['router','register_routes','dispatch','HANDLERS','set_runtime',
           'get_runtime','get_runtime_instance','reset_state','list_profiles',
           'list_messages','post_message','list_tasks','assign_task']
