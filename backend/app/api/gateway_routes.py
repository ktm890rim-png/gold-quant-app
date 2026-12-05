"""Injectable broker-login routes; no implicit local MT5 import or mock success.

The injected synchronous client runs operations on the Windows VPS gateway.
Only that gateway retains reconnect credentials. This backend forwards the login
body once, never stores passwords, and discards exception/vendor diagnostic text.
The transport must provide TLS/authentication and disable request-body logging.
"""
from __future__ import annotations

import inspect
import math
from typing import Any, Dict, Optional

NOT_CONNECTED_REASON = (
    'gateway not connected to this backend yet '
    '(网关尚未接入后端，请连接 Windows VPS 上的 MT5 网关)'
)
_STATE: Dict[str, Any] = {'client': None}


def set_gateway_client(client: Any) -> None:
    _STATE['client'] = client


set_client = set_gateway_client


def get_gateway_client() -> Any:
    return _STATE['client']


def reset_state() -> None:
    _STATE.clear()
    _STATE['client'] = None


def _failure(reason: str, connected: Any = None) -> dict:
    return dict(ok=False, connected=connected, account=None, read_only=True,
                reason=reason, error=reason, last_error=reason)


def _not_connected() -> dict:
    return _failure(NOT_CONNECTED_REASON, connected=False)


def _resolve_manager(client: Any) -> Any:
    for attr in ('login_manager', 'login_mgr', 'manager'):
        inner = getattr(client, attr, None)
        if inner is not None and callable(getattr(inner, 'login', None)):
            return inner
    return client


def _call_client(client: Any, verbs: tuple, *args: Any, **kwargs: Any) -> Any:
    """Select a verb and signature BEFORE calling; never retry side effects."""
    target = _resolve_manager(client)
    for verb in verbs:
        fn = getattr(target, verb, None)
        if not callable(fn):
            continue
        if inspect.iscoroutinefunction(fn):
            raise TypeError('a synchronous gateway client is required')
        call_args, call_kwargs = args, kwargs
        if kwargs:
            try:
                signature = inspect.signature(fn)
            except (ValueError, TypeError):
                call_args = ()
            else:
                try:
                    signature.bind(**kwargs)
                    call_args = ()
                except TypeError:
                    signature.bind(*args)
                    call_kwargs = {}
        raw = fn(*call_args, **call_kwargs)
        if inspect.isawaitable(raw):
            if inspect.iscoroutine(raw):
                raw.close()
            raise TypeError('a synchronous gateway client is required')
        return raw
    raise TypeError('gateway client does not implement this operation')


def _scalar(value: Any, password: str = '') -> Any:
    if isinstance(value, str):
        return value.replace(password, '[redacted]') if password else value
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    return None


def _project(raw: Any, operation: str, password: str = '') -> dict:
    """Explicit protocol, public field allowlist, no arbitrary object reprs."""
    malformed = _failure('Invalid or unconfirmed gateway response (网关响应无效或未确认操作)')
    if not isinstance(raw, dict) or type(raw.get('connected')) is not bool:
        return malformed
    connected = raw['connected']
    account = raw.get('account')
    if connected:
        if (not isinstance(account, dict) or type(account.get('login')) is not int
                or account['login'] <= 0 or not isinstance(account.get('server'), str)
                or not account['server'].strip()):
            # A failed operation may truthfully report a connection of unknown identity.
            if raw.get('ok') is False:
                return _failure('Gateway operation failed (网关操作失败)', connected=True)
            return malformed
    if operation == 'status':
        ok = raw.get('ok') is True or 'ok' not in raw
    else:
        ok = raw.get('ok') is True
    if operation in ('login', 'reconnect') and not connected:
        ok = False
    if operation == 'logout' and (connected or account is not None):
        ok = False
    if not ok:
        return _failure('Gateway operation failed or was not confirmed (网关操作失败或未确认)', connected=connected)
    result = dict(ok=True, connected=connected, account=None, read_only=True,
                  reason='', last_error='')
    if connected:
        public = {key: _scalar(account[key], password) for key in (
            'login', 'server', 'balance', 'equity', 'currency', 'leverage',
            'trade_mode', 'trade_mode_name', 'trade_allowed', 'trade_expert',
            'margin', 'margin_free', 'credit') if key in account}
        # Only explicit affirmative rights allow the UI to show trading access.
        read_only = raw.get('read_only', account.get('read_only')) is not False
        public['read_only'] = result['read_only'] = read_only
        public['can_trade'] = result['can_trade'] = not read_only and raw.get('can_trade', account.get('can_trade')) is True
        password_type = raw.get('password_type', account.get('password_type'))
        if password_type in ('unknown', 'investor_or_restricted', 'master_compatible'):
            public['password_type'] = result['password_type'] = password_type
        explanation = (
            '只读或交易权限未确认：可能为投资者密码、交易商限制或算法交易关闭，请核对主密码与交易权限。'
            if read_only else '账户交易权限与主密码一致；密码种类由权限推断，下单仍须通过实盘开关及风控。'
        )
        public['explanation'] = result['explanation'] = explanation
        result['account'] = public
    terminal = raw.get('terminal')
    if isinstance(terminal, dict):
        result['terminal'] = {key: _scalar(terminal[key], password) for key in (
            'available', 'stub', 'connected', 'trade_allowed', 'tradeapi_disabled', 'build') if key in terminal}
    return result


def gateway_login(payload: Optional[dict] = None) -> Dict[str, Any]:
    client = get_gateway_client()
    if client is None:
        return _not_connected()
    if not isinstance(payload, dict):
        return _failure('Login body must be an object (登录请求必须为对象)')
    number = payload.get('login', payload.get('account', payload.get('username')))
    if (isinstance(number, str) and 0 < len(number.strip()) <= 20
            and number.strip().isascii() and number.strip().isdigit()):
        number = int(number.strip())
    server = payload.get('server', payload.get('broker_server'))
    password = payload.get('password')
    if (type(number) is not int or not 0 < number < 2**64 or not isinstance(server, str)
            or not server.strip() or not isinstance(password, str) or not password):
        return _failure('Positive login, server and password are required (请填写正整数账号、服务器及密码)')
    try:
        raw = _call_client(client, ('login', 'mt5_login', 'broker_login', 'login_account'),
                           number, password, server.strip(),
                           login=number, password=password, server=server.strip())
        result = _project(raw, 'login', password)
        if result['ok'] and (result['account']['login'] != number
                             or result['account']['server'] != server.strip()):
            return _failure('Gateway account does not match the request (网关账户与登录请求不符)')
        return result
    except Exception:
        # Exception messages may contain the full RPC request/password.
        return _failure('Gateway login failed (网关登录调用失败)')
    finally:
        # No module state, label metadata, exception text or response retains it.
        password = None


def _operation(operation: str, verbs: tuple) -> dict:
    client = get_gateway_client()
    if client is None:
        return _not_connected()
    try:
        return _project(_call_client(client, verbs), operation)
    except Exception:
        return _failure('Gateway operation failed; state unconfirmed (网关调用失败，状态未确认)')


def gateway_logout(payload: Optional[dict] = None) -> Dict[str, Any]:
    return _operation('logout', ('logout', 'disconnect', 'mt5_logout'))


def gateway_status(payload: Optional[dict] = None) -> Dict[str, Any]:
    return _operation('status', ('status', 'gateway_status', 'get_status'))


def gateway_reconnect(payload: Optional[dict] = None) -> Dict[str, Any]:
    return _operation('reconnect', ('reconnect', 'reconnect_account'))


login_route = gateway_login
logout_route = gateway_logout
status_route = gateway_status
reconnect_route = gateway_reconnect
HANDLERS = {
    ('POST', '/gateway/login'): gateway_login,
    ('POST', '/gateway/logout'): gateway_logout,
    ('GET', '/gateway/status'): gateway_status,
    ('POST', '/gateway/reconnect'): gateway_reconnect,
}


def dispatch(method: str, path: str, payload: Optional[dict] = None) -> Dict[str, Any]:
    handler = HANDLERS.get((method.upper(), '/' + path.strip('/')))
    return handler(payload) if handler else _failure('Unknown gateway route (网关路由不存在)')


router = None
try:
    from fastapi import APIRouter, Request
except ImportError:
    pass
else:
    router = APIRouter()

    @router.post('/gateway/login')
    async def _api_gateway_login(request: Request):
        # Parse locally: default validation errors can echo secret request input.
        try:
            payload = await request.json()
        except Exception:
            return _failure('Invalid login JSON (登录 JSON 无效)')
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(gateway_login, payload)

    @router.post('/gateway/logout')
    def _api_gateway_logout():
        return gateway_logout()

    @router.get('/gateway/status')
    def _api_gateway_status():
        return gateway_status()

    @router.post('/gateway/reconnect')
    def _api_gateway_reconnect():
        return gateway_reconnect()


def register_routes(app: Any) -> bool:
    if router is None or app is None:
        return False
    app.include_router(router)
    return True


__all__ = ['router', 'register_routes', 'dispatch', 'HANDLERS', 'gateway_login',
           'gateway_logout', 'gateway_status', 'gateway_reconnect',
           'set_gateway_client', 'get_gateway_client', 'set_client', 'reset_state',
           'NOT_CONNECTED_REASON', 'login_route', 'logout_route', 'status_route',
           'reconnect_route']
