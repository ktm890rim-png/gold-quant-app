"""Standardized signal API layer for the gold-quant backend (package #62).

Fronts ``app.core.signal_engine.SignalEngine`` for the frontend signal
panel (``frontend-app/src/pages/SignalPanel.tsx``) and the chart page:

- ``GET  /signals``   query-only form (symbol / timeframe / limit).
  Without bars there is nothing honest to compute, so it returns
  ``ok: False`` with an explanation and an empty list — the frontend
  then falls back to its clearly labelled MOCK signals.
- ``POST /signals``   ``{"symbol"?, "timeframe"?, "limit"?, "strategies"?,
  "bars": [...]}`` (or ``"csv"`` text, same contract as
  ``routes.bars_to_df``). Runs the SignalEngine over the **built-in
  registry strategies only** (owner freeze order: user strategies are
  listed via /strategies but are NOT run here until the owner unfreezes
  them) and returns the most recent standardized signals.

Response shape::

    {"ok": True, "count": N, "signals": [StandardSignal, ...]}

where each StandardSignal carries the engine fields plus the aliases
the frontend normaliser reads::

    {symbol, timeframe, strategy, magic, direction (1/-1),
     entry_price, sl_price, tp_price, entry, sl, tp,
     rr, confidence, reason, created_at, factors}

Like the sibling route modules, the logic lives in plain module-level
functions (unit-testable without fastapi); when fastapi is available an
``APIRouter`` is built at the bottom and re-exported as ``router``.

Safety: this module only *computes and reports* signals. It never
places orders, never touches the gateway, and the engine itself drops
any signal without a valid hard stop-loss.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

__all__ = [
    "router",
    "register_routes",
    "dispatch",
    "HANDLERS",
    "get_signals",
    "signals_route",
    "list_signals",
]

DEFAULT_SYMBOL = "XAUUSD"
DEFAULT_TIMEFRAME = "M5"
DEFAULT_LIMIT = 100
MAX_LIMIT = 500


# ---------------------------------------------------------------------------
# Import-guarded siblings (same pattern as routes.py / ai_routes.py)
# ---------------------------------------------------------------------------

def _try_import(path: str):
    try:
        import importlib

        return importlib.import_module(path)
    except Exception:
        return None


def _routes_mod():
    mod = _try_import("app.api.routes")
    if mod is None:
        mod = _try_import("backend.app.api.routes")
    return mod


def _signal_engine_cls():
    mod = _try_import("app.core.signal_engine")
    if mod is None:
        mod = _try_import("backend.app.core.signal_engine")
    if mod is not None:
        return getattr(mod, "SignalEngine", None)
    return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_safe(obj: Any) -> Any:
    routes = _routes_mod()
    if routes is not None and hasattr(routes, "json_safe"):
        return routes.json_safe(obj)
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    return obj


# ---------------------------------------------------------------------------
# Signal mapping: engine dict -> frontend StandardSignal shape
# ---------------------------------------------------------------------------

def _to_standard(raw: Dict[str, Any]) -> Dict[str, Any]:
    entry = raw.get("entry_price", raw.get("entry"))
    sl = raw.get("sl_price", raw.get("sl"))
    tp = raw.get("tp_price", raw.get("tp"))
    out = dict(raw)
    out["entry"] = entry
    out["sl"] = sl
    out["tp"] = tp
    out.setdefault("entry_price", entry)
    out.setdefault("sl_price", sl)
    out.setdefault("tp_price", tp)
    return out


# ---------------------------------------------------------------------------
# Plain handler
# ---------------------------------------------------------------------------

def get_signals(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET/POST /signals — standardized signals from the SignalEngine.

    Runs the engine over built-in registry strategies only. Bars must
    be supplied in the payload (``bars`` list or ``csv`` text); without
    them the handler honestly reports that it cannot compute signals.
    """
    payload = dict(payload or {})
    symbol = str(payload.get("symbol") or DEFAULT_SYMBOL)
    timeframe = str(payload.get("timeframe") or DEFAULT_TIMEFRAME)
    try:
        limit = int(payload.get("limit", DEFAULT_LIMIT) or DEFAULT_LIMIT)
    except (TypeError, ValueError):
        limit = DEFAULT_LIMIT
    limit = max(1, min(limit, MAX_LIMIT))

    routes = _routes_mod()
    if routes is None:
        return {"ok": False, "error": "api routes module unavailable",
                "reason": "api routes module unavailable (后端路由模块不可用)",
                "count": 0, "signals": []}

    has_bars = any(payload.get(k) for k in ("bars", "data", "ohlc", "csv"))
    if not has_bars:
        reason = ("no bars supplied: POST /signals with {'bars': [...]} "
                  "(or 'csv') to compute signals; a bare GET cannot "
                  "invent market data (未提供K线数据，无法计算信号)")
        return {"ok": False, "error": reason, "reason": reason,
                "count": 0, "signals": [], "symbol": symbol,
                "timeframe": timeframe}

    try:
        df = routes.bars_to_df(payload)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "reason": str(exc),
                "count": 0, "signals": []}

    engine_cls = _signal_engine_cls()
    if engine_cls is None:
        reason = "signal engine unavailable (信号引擎不可用)"
        return {"ok": False, "error": reason, "reason": reason,
                "count": 0, "signals": []}

    registry = routes._load_registry()
    if not registry:
        reason = "strategy registry unavailable (策略注册表不可用)"
        return {"ok": False, "error": reason, "reason": reason,
                "count": 0, "signals": []}

    requested = payload.get("strategies") or payload.get("strategy_keys")
    if requested:
        keys = [k for k in requested if k in registry]
        unknown = [k for k in requested if k not in registry]
        if unknown:
            return {"ok": False,
                    "error": "unknown strategies: %s" % ", ".join(map(str, unknown)),
                    "reason": "unknown strategies: %s" % ", ".join(map(str, unknown)),
                    "count": 0, "signals": []}
    else:
        keys = list(registry.keys())

    strategies: Dict[str, Any] = {}
    for key in keys:
        try:
            strategies[key] = routes._instantiate_strategy(
                key, payload.get("params"), symbol)
        except Exception:
            continue
    if not strategies:
        reason = "no strategies could be instantiated (没有可用的策略实例)"
        return {"ok": False, "error": reason, "reason": reason,
                "count": 0, "signals": []}

    try:
        engine = engine_cls(strategies=strategies, timeframe=timeframe,
                            symbol=symbol)
        raw_signals = engine.generate(df, timeframe=timeframe)
    except Exception as exc:  # engine failure is data, not a crash
        reason = "signal engine failed: %s" % exc
        return {"ok": False, "error": reason, "reason": reason,
                "count": 0, "signals": []}

    signals = [_to_standard(s) for s in raw_signals][-limit:]
    return _json_safe({
        "ok": True,
        "source": "signal_engine",
        "symbol": symbol,
        "timeframe": timeframe,
        "bars": len(df),
        "strategies": sorted(strategies.keys()),
        "count": len(signals),
        "signals": signals,
        "generated_at": _now_iso(),
    })


# Aliases
signals_route = get_signals
list_signals = get_signals


# ---------------------------------------------------------------------------
# Framework-free dispatch
# ---------------------------------------------------------------------------

HANDLERS = {
    ("GET", "/signals"): get_signals,
    ("POST", "/signals"): get_signals,
}


def dispatch(method: str, path: str, payload: Optional[dict] = None) -> Dict[str, Any]:
    """Route a (method, path, payload) triple to the plain handlers."""
    method = method.upper()
    path = "/" + path.strip("/")
    fn = HANDLERS.get((method, path))
    if fn is not None:
        return fn(payload)
    return {"ok": False, "error": "no route for %s %s" % (method, path)}


# ---------------------------------------------------------------------------
# FastAPI router (only when fastapi is installed)
# ---------------------------------------------------------------------------

router = None

try:  # pragma: no cover - exercised only in environments with fastapi
    from fastapi import APIRouter, Body

    router = APIRouter()

    @router.get("/signals")
    def _api_get_signals(symbol: str = DEFAULT_SYMBOL,
                         timeframe: str = DEFAULT_TIMEFRAME,
                         limit: int = DEFAULT_LIMIT):
        return get_signals({"symbol": symbol, "timeframe": timeframe,
                            "limit": limit})

    @router.post("/signals")
    def _api_post_signals(payload: dict = Body(default={})):
        return get_signals(payload)

except Exception:  # fastapi not installed — plain handlers above still work
    router = None


def register_routes(app: Any) -> bool:
    """Include the APIRouter on a FastAPI app when available."""
    if router is None or app is None:
        return False
    try:
        app.include_router(router)
        return True
    except Exception:
        return False
