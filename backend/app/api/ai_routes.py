"""AI analysis API layer for the gold-quant backend (package #55).

This module fronts the AI layer (package #53 ``app.ai.providers`` and
package #54 ``app.ai.analyst``) for the frontend AI panel (package #56):

- ``GET  /ai/providers``  status of every configured AI provider
  (name, model, available, reason) from ``ai.providers.providers_from_env()``
- ``POST /ai/analyze``     run the ``Analyst`` now on bars supplied in the
  payload (``{"symbol", "timeframe", "bars": [...]}``); too few bars is a
  clear not-enough-data error, never a crash
- ``POST /ai/test``        connection self-check: ONE minimal real analysis
  call through a single named provider (``{"provider": "codex" | "grok" |
  "generic"}``). User-triggered only — nothing calls it automatically;
  an unconfigured provider returns its own honest failure reason
- ``GET  /ai/latest``      the last cached analysis per symbol
- ``POST /ai/gate``        set the AI gate mode (``off`` | ``advisory`` |
  ``confirm``), held in a module-level settings dict
- ``GET  /ai/gate``        read the current AI gate mode

Like ``routes.py`` / ``indicator_routes.py``, the route logic lives in
plain module-level functions so it is unit-testable without fastapi
installed; when fastapi *is* available an ``APIRouter`` is built at the
bottom and re-exported as ``router``.

The ``ai`` package itself is import-guarded: this module always loads,
and when ``ai/`` is missing (or a provider is unconfigured) the handlers
return ``{"ok": False, "reason": ...}`` instead of raising — except the
gate get/set handlers, whose state lives in this module and works
regardless.

Safety posture (project-wide, unchanged by this layer):

- AI output is analysis/advice only, or — in ``confirm`` gate mode — an
  advisory confirmation step. Orders still must pass the RiskManager;
  nothing here places, modifies or cancels an order.
- No credentials anywhere: provider keys are read from the environment
  by the ``ai`` package itself; this module never touches them.
"""

from __future__ import annotations

from datetime import datetime, timezone
import threading
from typing import Any, Callable, Dict, List, Optional

from ..ai.providers import redact_secrets

__all__ = [
    "router",
    "register_routes",
    "dispatch",
    "HANDLERS",
    # plain handlers
    "list_providers",
    "providers_status",
    "analyze_handler",
    "run_analysis",
    "test_provider",
    "latest_analyses",
    "get_latest",
    "get_gate",
    "set_gate",
    "get_gate_mode",
    "set_gate_mode",
    # state / helpers (used by app.main / tests)
    "current_gate_mode",
    "set_analyst",
    "reset_state",
    "GATE_MODES",
    "DEFAULT_GATE_MODE",
    "MIN_BARS_FOR_ANALYSIS",
    "TEST_PROVIDER_KEYS",
    # aliases
    "list_providers_route",
    "analyze_route",
    "test_route",
    "latest_route",
    "get_gate_route",
    "set_gate_route",
]

DEFAULT_SYMBOL = "XAUUSD"
DEFAULT_TIMEFRAME = "M5"

# Bars below this cannot support a meaningful indicator context, so
# /ai/analyze refuses early with a clear not-enough-data error.
MIN_BARS_FOR_ANALYSIS = 20

# AI gate modes:
#   off      -> AI analysis disabled as a gate (analysis endpoints still work)
#   advisory -> AI advises only; the auto-trader never blocks on it (default)
#   confirm  -> a fresh AI analysis may be consulted as a confirmation step
#               before execution (orders still must pass the RiskManager)
GATE_MODES = ("off", "advisory", "confirm")
DEFAULT_GATE_MODE = "advisory"


# ---------------------------------------------------------------------------
# Optional ai package (import-guarded: this module must import and its
# plain handlers must stay usable even before/without packages #53/#54).
# ---------------------------------------------------------------------------

def _try_import(path: str):
    try:
        import importlib

        return importlib.import_module(path)
    except Exception:
        return None


def _load_providers_module():
    mod = _try_import("app.ai.providers")
    if mod is None:
        mod = _try_import("backend.app.ai.providers")
    return mod


def _load_analyst_module():
    mod = _try_import("app.ai.analyst")
    if mod is None:
        mod = _try_import("backend.app.ai.analyst")
    return mod


def _ai_unavailable_reason() -> Optional[str]:
    """None when the ai package is usable, else a human-readable reason."""
    if _load_providers_module() is None and _load_analyst_module() is None:
        return "ai package unavailable (app.ai not installed yet)"
    return None


# ---------------------------------------------------------------------------
# Module state: gate settings, latest-analysis cache, injected analyst
# ---------------------------------------------------------------------------

_SETTINGS: Dict[str, Any] = {"gate_mode": DEFAULT_GATE_MODE}
_LATEST: Dict[str, Dict[str, Any]] = {}
_INJECTED: Dict[str, Any] = {"analyst": None}
_ANALYST_LOCK = threading.RLock()


def current_gate_mode() -> str:
    return str(_SETTINGS.get("gate_mode") or DEFAULT_GATE_MODE)


def set_analyst(analyst: Any) -> None:
    """Inject a ready Analyst instance (used by app wiring / tests)."""
    _INJECTED["analyst"] = analyst


def reset_state() -> None:
    _SETTINGS["gate_mode"] = DEFAULT_GATE_MODE
    _LATEST.clear()
    _INJECTED["analyst"] = None


# ---------------------------------------------------------------------------
# Small helpers (mirroring routes.py / indicator_routes.py)
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_safe(obj: Any) -> Any:
    """Recursively convert obj into plain JSON-serialisable values."""
    from dataclasses import asdict, is_dataclass

    if isinstance(obj, str):
        return redact_secrets(obj)
    if obj is None or isinstance(obj, (bool, int)):
        return obj
    if isinstance(obj, float):
        if obj != obj or obj in (float("inf"), float("-inf")):
            return None
        return obj
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    if is_dataclass(obj) and not isinstance(obj, type):
        return _json_safe(asdict(obj))
    item = getattr(obj, "item", None)
    if callable(item):
        try:
            return _json_safe(item())
        except Exception:
            pass
    if isinstance(obj, datetime):
        return obj.isoformat()
    isoformat = getattr(obj, "isoformat", None)
    if callable(isoformat):
        try:
            return isoformat()
        except Exception:
            pass
    return str(obj)


def _call_with_kwargs(fn: Callable, **kwargs):
    """Call fn passing only the kwargs its signature accepts."""
    import inspect

    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(**kwargs)
    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(**kwargs)
    accepted = {k: v for k, v in kwargs.items() if k in params}
    return fn(**accepted)


def _bars_to_df(payload: Dict[str, Any]):
    """Contract OHLC DataFrame from a payload (reuses routes.bars_to_df
    when available, else a local equivalent of the same contract)."""
    routes = _try_import("app.api.routes") or _try_import("backend.app.api.routes")
    fn = getattr(routes, "bars_to_df", None) if routes is not None else None
    if callable(fn):
        return fn(payload)

    import io

    import pandas as pd

    df = None
    if payload.get("csv"):
        df = pd.read_csv(io.StringIO(str(payload["csv"])))
    else:
        rows = payload.get("bars")
        if rows is None:
            rows = payload.get("data")
        if rows is None:
            rows = payload.get("ohlc")
        if rows is not None:
            df = pd.DataFrame(rows)
    if df is None:
        raise ValueError("payload must include 'bars' (list of OHLC rows) or 'csv' text")
    df.columns = [str(c).strip().lower() for c in df.columns]
    required = ["open", "high", "low", "close"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError("bars missing required columns: %s" % ", ".join(missing))
    if "time" not in df.columns:
        df.insert(0, "time", range(len(df)))
    if "volume" not in df.columns:
        df["volume"] = 0
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
    if len(df) < 2:
        raise ValueError("need at least 2 valid bars to run")
    return df[["time", "open", "high", "low", "close", "volume"]]


def _not_enough_data(got: int, detail: Optional[str] = None) -> Dict[str, Any]:
    msg = ("not enough data: /ai/analyze needs at least %d bars, got %d"
           % (MIN_BARS_FOR_ANALYSIS, got))
    if detail:
        msg = "%s (%s)" % (msg, detail)
    return {"ok": False, "error": msg, "reason": msg,
            "bars": got, "min_bars": MIN_BARS_FOR_ANALYSIS}


# ---------------------------------------------------------------------------
# Providers: GET /ai/providers
# ---------------------------------------------------------------------------

def _provider_status(provider: Any, fallback_name: Optional[str] = None) -> Dict[str, Any]:
    """Normalise one provider (dict or object) to
    {name, model, available, reason}."""
    # Provider objects may expose a status() method returning a dict
    # (app.ai.providers.Provider does) — that dict is authoritative.
    if not isinstance(provider, dict):
        status_fn = getattr(provider, "status", None)
        if callable(status_fn):
            try:
                st = status_fn()
            except Exception:
                st = None
            if isinstance(st, dict):
                provider = {**st, "name": st.get("name") or getattr(provider, "name", None)}

    if isinstance(provider, dict):
        get = provider.get
    else:
        def get(key, default=None):
            return getattr(provider, key, default)

    name = get("name") or get("provider") or get("key") or fallback_name or "unknown"
    model = get("model") or get("model_name") or None

    available = get("available")
    if available is None:
        available = get("is_available")
    if available is None:
        available = get("enabled")
    if callable(available):
        try:
            available = available()
        except Exception:
            available = False
    if available is None and not isinstance(provider, dict):
        method = getattr(provider, "is_available", None) or getattr(provider, "available", None)
        if callable(method):
            try:
                available = method()
            except Exception:
                available = False
    available = bool(available)

    reason = None
    for key in ("reason", "error", "message", "detail"):
        val = get(key)
        if val and not callable(val):
            reason = val
            break
    if reason is None:
        reason = "ok" if available else "not configured / unavailable"
    return _json_safe({
        "name": str(name),
        "model": str(model) if model is not None else None,
        "available": available,
        "reason": str(reason),
    })


def _collect_providers() -> List[Any]:
    """Raw provider list from ai.providers.providers_from_env()."""
    mod = _load_providers_module()
    fn = getattr(mod, "providers_from_env", None) if mod is not None else None
    if not callable(fn):
        return []
    try:
        result = fn()
    except TypeError:
        import os

        result = fn(os.environ)
    if result is None:
        return []
    if isinstance(result, dict):
        return [{"name": name, **(entry if isinstance(entry, dict) else {"status": entry})}
                if isinstance(entry, dict) else (name, entry)
                for name, entry in result.items()]
    if isinstance(result, (list, tuple)):
        return list(result)
    return [result]


def list_providers(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /ai/providers — status of every AI provider the env configures."""
    mod = _load_providers_module()
    if mod is None or not callable(getattr(mod, "providers_from_env", None)):
        reason = "ai package unavailable (app.ai.providers not installed yet)"
        return {"ok": False, "error": reason, "reason": reason,
                "source": "unavailable", "count": 0, "providers": []}
    try:
        raw = _collect_providers()
    except Exception as exc:
        reason = "providers_from_env failed (%s)" % type(exc).__name__
        return {"ok": False, "error": reason, "reason": reason,
                "source": "ai.providers", "count": 0, "providers": []}
    # Prefer the providers module's own status listing when it offers one
    # (app.ai.providers.provider_statuses), else normalise the raw list.
    statuses = None
    status_fn = getattr(mod, "provider_statuses", None)
    if callable(status_fn):
        for args in ((raw,), ()):
            try:
                out = status_fn(*args)
            except TypeError:
                continue
            except Exception:
                out = None
            if isinstance(out, list) and out:
                statuses = out
            break
    providers = []
    for entry in (statuses if statuses is not None else raw):
        if isinstance(entry, tuple) and len(entry) == 2:
            providers.append(_provider_status(entry[1], fallback_name=str(entry[0])))
        else:
            providers.append(_provider_status(entry))
    return _json_safe({
        "ok": True,
        "source": "ai.providers",
        "count": len(providers),
        "available_count": sum(1 for p in providers if p["available"]),
        "gate_mode": current_gate_mode(),
        "providers": providers,
    })


providers_status = list_providers


# ---------------------------------------------------------------------------
# Analyze: POST /ai/analyze  +  latest cache: GET /ai/latest
# ---------------------------------------------------------------------------

def _build_analyst():
    # Share the TTL cache and rolling call budget across HTTP requests.
    with _ANALYST_LOCK:
        if _INJECTED.get("analyst") is None:
            _INJECTED["analyst"] = _new_analyst()
        return _INJECTED["analyst"]


def _new_analyst():
    """Instantiate the Analyst, tolerating constructor-shape differences."""
    if _INJECTED.get("analyst") is not None:
        return _INJECTED["analyst"]
    mod = _load_analyst_module()
    cls = getattr(mod, "Analyst", None) if mod is not None else None
    if cls is None:
        return None
    providers: List[Any] = []
    try:
        providers = _collect_providers()
    except Exception:
        providers = []
    attempts = (
        {"providers": providers},
        {"provider": providers[0] if providers else None},
        {},
    )
    last_exc: Optional[Exception] = None
    for kwargs in attempts:
        try:
            return _call_with_kwargs(cls, **kwargs)
        except TypeError as exc:
            last_exc = exc
        except Exception as exc:
            last_exc = exc
            break
    if last_exc is not None:
        raise RuntimeError("cannot instantiate Analyst") from None
    return None


def _run_analyst(analyst: Any, df: Any, bars: List[dict],
                 symbol: str, timeframe: str, payload: Dict[str, Any]) -> Any:
    """Call the analyst's analysis method, tolerating signature shapes."""
    method = None
    for name in ("analyze", "analyse", "analyze_symbol", "analyze_bars",
                 "run", "run_analysis", "__call__"):
        fn = getattr(analyst, name, None)
        if callable(fn):
            method = fn
            break
    if method is None:
        raise RuntimeError("Analyst exposes no analyze/run method")

    context = {
        "symbol": symbol,
        "timeframe": timeframe,
        "bars": bars,
        "df": df,
        "positions": payload.get("positions"),
        "indicators_snapshot": payload.get("indicators_snapshot", payload.get("indicators")),
        "account": payload.get("account"),
        "spread": payload.get("spread"),
        "session": payload.get("session"),
        "signals": payload.get("signals"),
        "gate_mode": current_gate_mode(),
    }
    pool = dict(context)
    pool["context"] = context
    pool["payload"] = payload
    import inspect
    signature = inspect.signature(method)
    kwargs = pool if any(p.kind == inspect.Parameter.VAR_KEYWORD
                         for p in signature.parameters.values()) else {
        k: v for k, v in pool.items() if k in signature.parameters}
    try:
        signature.bind(**kwargs)
    except TypeError:
        pass
    else:
        return method(**kwargs)
    for args in ((df, symbol, timeframe), (symbol, timeframe, df),
                 (symbol, df), (df,), (context,)):
        try:
            signature.bind(*args)
        except TypeError:
            continue
        return method(*args)
    raise RuntimeError("Analyst call signature is incompatible")


def analyze_handler(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /ai/analyze — run the Analyst on the payload's bars now."""
    payload = dict(payload or {})
    symbol = str(payload.get("symbol") or DEFAULT_SYMBOL).upper()
    timeframe = str(payload.get("timeframe") or payload.get("tf")
                    or payload.get("period") or DEFAULT_TIMEFRAME)

    raw_bars = payload.get("bars")
    if raw_bars is None:
        raw_bars = payload.get("data") or payload.get("ohlc")
    if not raw_bars and not payload.get("csv"):
        return _not_enough_data(0, "payload must include 'bars' (list of OHLC rows)")
    try:
        df = _bars_to_df(payload)
    except (ValueError, TypeError) as exc:
        return _not_enough_data(0, str(exc))
    if len(df) < MIN_BARS_FOR_ANALYSIS:
        return _not_enough_data(len(df))

    reason = _ai_unavailable_reason()
    if reason is not None:
        return {"ok": False, "error": reason, "reason": reason,
                "symbol": symbol, "timeframe": timeframe, "bars": len(df)}
    try:
        analyst = _build_analyst()
    except RuntimeError as exc:
        return {"ok": False, "error": str(exc), "reason": str(exc),
                "symbol": symbol, "timeframe": timeframe, "bars": len(df)}
    if analyst is None:
        reason = "ai analyst unavailable (app.ai.analyst.Analyst not found)"
        return {"ok": False, "error": reason, "reason": reason,
                "symbol": symbol, "timeframe": timeframe, "bars": len(df)}

    bars_list = df.to_dict("records")
    try:
        result = _run_analyst(analyst, df, bars_list, symbol, timeframe, payload)
    except Exception as exc:  # analyst failure is data, not a crash
        reason = "analysis failed (%s)" % type(exc).__name__
        return {"ok": False, "error": reason, "reason": reason,
                "symbol": symbol, "timeframe": timeframe, "bars": len(df)}

    analysis = _json_safe(result)
    if isinstance(analysis, dict) and analysis.get("ok") is False:
        reason = str(analysis.get("error") or analysis.get("reason")
                     or "analysis failed")
        return {"ok": False, "error": reason, "reason": reason,
                "symbol": symbol, "timeframe": timeframe,
                "bars": len(df), "analysis": analysis}

    record = {
        "symbol": symbol,
        "timeframe": timeframe,
        "bars": len(df),
        "analyzed_at": _now_iso(),
        "gate_mode": current_gate_mode(),
        "analysis": analysis,
    }
    _LATEST[symbol] = record
    return _json_safe({"ok": True, **record})


run_analysis = analyze_handler


def latest_analyses(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /ai/latest — last cached analysis per symbol."""
    payload = dict(payload or {})
    symbol = payload.get("symbol")
    latest = dict(_LATEST)
    if symbol:
        key = str(symbol).upper()
        latest = {key: latest[key]} if key in latest else {}
    reason = _ai_unavailable_reason()
    if reason is not None and not latest:
        return {"ok": False, "error": reason, "reason": reason,
                "count": 0, "latest": {}}
    return _json_safe({
        "ok": True,
        "count": len(latest),
        "gate_mode": current_gate_mode(),
        "latest": latest,
    })


get_latest = latest_analyses


# ---------------------------------------------------------------------------
# Connection self-check: POST /ai/test (user-triggered only)
# ---------------------------------------------------------------------------

# Provider keys addressable by /ai/test. "generic" is the OpenAI-compatible
# endpoint provider (Muse / other gateways) from ai.providers — its
# registry name is env-driven ("generic-ai" by default), so providers are
# classified by name/class rather than matched literally.
TEST_PROVIDER_KEYS = ("codex", "grok", "generic")

# A real Codex CLI call can take well over a minute; give the self-check
# the same generous ceiling the providers use by default.
TEST_TIMEOUT_S = 180.0

# Used only if ai.analyst.ANALYST_PROMPT cannot be imported.
_TEST_FALLBACK_PROMPT_HEAD = (
    "你是一名黄金/外汇量化交易的风险分析师，只做行情研判，不下单、不承诺收益。"
    "只输出一个 JSON 对象，不要输出任何其他文字，字段固定为："
    '{"trend": "up|down|range", "confidence": 0.0到1.0的数字, '
    '"verdict": "long|short|wait", "risks": [], '
    '"suggestion": "open_paper|observe|avoid", "reason": "一句话中文理由"}。'
)

_TEST_CONTEXT = (
    "【当前数据】连接自检（由用户手动触发）：无实时行情、无持仓、无信号，"
    "市场假定完全中性。请严格按输出要求只返回 JSON：trend 取 range、"
    "confidence 取 0.5、verdict 取 wait、risks 取空数组、"
    "suggestion 取 observe、reason 写「连接自检」。"
)


def _test_prompt() -> str:
    """The fixed self-check prompt: the analyst's own instruction block
    (reused from ai.analyst, not duplicated) plus a neutral context."""
    analyst_mod = _load_analyst_module()
    base = getattr(analyst_mod, "ANALYST_PROMPT", None) if analyst_mod else None
    if not isinstance(base, str) or not base.strip():
        base = _TEST_FALLBACK_PROMPT_HEAD
    return base + "\n\n" + _TEST_CONTEXT


def _classify_provider(provider: Any) -> str:
    """Map a registry provider to its /ai/test key."""
    name = str(getattr(provider, "name", "") or "").strip().lower()
    cls_name = type(provider).__name__.lower()
    if name == "codex" or "codex" in cls_name:
        return "codex"
    if name == "grok" or "grok" in cls_name:
        return "grok"
    return "generic"


def _find_test_provider(key: str) -> Optional[Any]:
    for provider in _collect_providers():
        if _classify_provider(provider) == key:
            return provider
    return None


def test_provider(payload: Optional[dict] = None) -> Dict[str, Any]:
    """POST /ai/test — ONE minimal real analysis call through ONE provider.

    User-triggered only: nothing in this codebase calls this handler
    automatically. The call goes through the provider's own ``analyze()``
    (ai.providers) and the reply is parsed with ai.analyst's
    ``parse_analysis`` — no provider code is duplicated here. No fake
    success: an unconfigured provider raises ``ProviderUnavailable``
    inside its own ``analyze()`` before doing any work, and that reason
    is returned verbatim as ``ok: False``.
    """
    import time

    payload = dict(payload or {})
    key = str(payload.get("provider") or payload.get("name") or "").strip().lower()
    if key not in TEST_PROVIDER_KEYS:
        reason = ("payload must include 'provider' (one of %s)"
                  % "|".join(TEST_PROVIDER_KEYS))
        return {"ok": False, "error": reason, "reason": reason,
                "provider": key or None}

    mod = _load_providers_module()
    if mod is None or not callable(getattr(mod, "providers_from_env", None)):
        reason = "ai package unavailable (app.ai.providers not installed yet)"
        return {"ok": False, "error": reason, "reason": reason, "provider": key}

    try:
        provider = _find_test_provider(key)
    except Exception as exc:
        reason = "providers_from_env failed (%s)" % type(exc).__name__
        return {"ok": False, "error": reason, "reason": reason, "provider": key}
    if provider is None:
        reason = "provider %r not present in the ai.providers registry" % key
        return {"ok": False, "error": reason, "reason": reason, "provider": key}

    status = _provider_status(provider)
    registry_name = status.get("name")
    model = status.get("model")
    if not status["available"]:
        reason = status["reason"]
        return {"ok": False, "error": reason, "reason": reason,
                "provider": key, "provider_name": registry_name, "model": model}

    analyze = getattr(provider, "analyze", None)
    if not callable(analyze):
        reason = "provider %s exposes no analyze() call" % registry_name
        return {"ok": False, "error": reason, "reason": reason,
                "provider": key, "provider_name": registry_name, "model": model}

    started = time.monotonic()
    try:
        import inspect
        signature = inspect.signature(analyze)
        kwargs = {"timeout_s": TEST_TIMEOUT_S}
        try:
            signature.bind(_test_prompt(), **kwargs)
        except TypeError:
            kwargs = {}
        raw = analyze(_test_prompt(), **kwargs)
    except Exception as exc:  # ProviderUnavailable / ProviderError / transport
        reason = "provider connection test failed (%s)" % type(exc).__name__
        return {"ok": False, "error": reason, "reason": reason,
                "provider": key, "provider_name": registry_name, "model": model,
                "latency_ms": int((time.monotonic() - started) * 1000)}
    wall_ms = int((time.monotonic() - started) * 1000)

    latency_ms = wall_ms
    if isinstance(raw, dict):
        reported = raw.get("latency_ms")
        if isinstance(reported, (int, float)) and reported:
            latency_ms = int(reported)
        if isinstance(raw.get("model"), str) and raw["model"]:
            model = raw["model"]

    analyst_mod = _load_analyst_module()
    parse = getattr(analyst_mod, "parse_analysis", None) if analyst_mod else None
    parsed = None
    if callable(parse):
        try:
            parsed = parse(raw)
        except Exception:
            parsed = None
    if not isinstance(parsed, dict):
        reason = ("provider %s responded but its output could not be parsed "
                  "as the expected analysis JSON" % registry_name)
        return {"ok": False, "error": reason, "reason": reason,
                "provider": key, "provider_name": registry_name, "model": model,
                "latency_ms": latency_ms}

    return _json_safe({
        "ok": True,
        "provider": key,
        "provider_name": registry_name,
        "model": model,
        "latency_ms": latency_ms,
        "sample_verdict": parsed.get("verdict"),
        "sample": parsed,
        "tested_at": _now_iso(),
    })


# ---------------------------------------------------------------------------
# AI gate mode: GET/POST /ai/gate (state lives in this module)
# ---------------------------------------------------------------------------

def get_gate(payload: Optional[dict] = None) -> Dict[str, Any]:
    """GET /ai/gate — current AI gate mode."""
    return {
        "ok": True,
        "gate_mode": current_gate_mode(),
        "mode": current_gate_mode(),
        "modes": list(GATE_MODES),
    }


def set_gate(payload: Optional[Any] = None) -> Dict[str, Any]:
    """POST /ai/gate — set the AI gate mode: off | advisory | confirm."""
    if isinstance(payload, str):
        mode = payload
    else:
        payload = dict(payload or {})
        mode = payload.get("mode") or payload.get("gate_mode") or payload.get("gate")
    if mode is None:
        return {"ok": False,
                "error": "payload must include 'mode' (one of %s)" % "|".join(GATE_MODES),
                "gate_mode": current_gate_mode(), "modes": list(GATE_MODES)}
    mode = str(mode).strip().lower()
    if mode not in GATE_MODES:
        return {"ok": False,
                "error": "invalid gate mode %r: must be one of %s"
                         % (mode, "|".join(GATE_MODES)),
                "gate_mode": current_gate_mode(), "modes": list(GATE_MODES)}
    _SETTINGS["gate_mode"] = mode
    result = get_gate()
    result["updated"] = True
    return result


get_gate_mode = get_gate
set_gate_mode = set_gate


# ---------------------------------------------------------------------------
# Aliases (discoverability for other packages / tests)
# ---------------------------------------------------------------------------

list_providers_route = list_providers
analyze_route = analyze_handler
test_route = test_provider
latest_route = latest_analyses
get_gate_route = get_gate
set_gate_route = set_gate


# ---------------------------------------------------------------------------
# Framework-free dispatch (so handlers are reachable without fastapi)
# ---------------------------------------------------------------------------

HANDLERS = {
    ("GET", "/ai/providers"): list_providers,
    ("POST", "/ai/analyze"): analyze_handler,
    ("POST", "/ai/test"): test_provider,
    ("GET", "/ai/latest"): latest_analyses,
    ("GET", "/ai/gate"): get_gate,
    ("POST", "/ai/gate"): set_gate,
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

    @router.get("/ai/providers")
    def _api_list_providers():
        return list_providers()

    @router.post("/ai/analyze")
    def _api_analyze(payload: dict = Body(default={})):
        return analyze_handler(payload)

    @router.post("/ai/test")
    def _api_test_provider(payload: dict = Body(default={})):
        return test_provider(payload)

    @router.get("/ai/latest")
    def _api_latest():
        return latest_analyses()

    @router.get("/ai/gate")
    def _api_get_gate():
        return get_gate()

    @router.post("/ai/gate")
    def _api_set_gate(payload: dict = Body(default={})):
        return set_gate(payload)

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
