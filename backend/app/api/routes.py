"""HTTP API layer for the gold-quant backend (package #3).

Route logic lives in plain module-level functions so it can be unit-tested
without fastapi installed. When fastapi *is* available an ``APIRouter`` is
built at the bottom of this module and re-exported as ``router``; the app
entrypoint (``app.main``) includes it when present.

Endpoints (mirrored by :func:`dispatch` for framework-free use):

- ``GET  /strategies``            list registered strategies
- ``GET  /strategies/{key}``      one strategy's metadata
- ``POST /backtest/run``          run the backtest engine on posted bars
- ``POST /mining/top10``          parameter mining, ranked Top-N
- ``GET  /risk/config``           current risk config + halt state
- ``POST /risk/config``           update risk config (validated)
- ``GET  /account``               account snapshot (gateway or MOCK)
- ``GET  /positions``             open positions (gateway or MOCK)
- ``POST /panic``                 halt everything + close-all plan
- ``POST /auto-trader/start``     start the AutoTrader (paper by default)
- ``POST /auto-trader/pause``     pause the AutoTrader
- ``GET  /auto-trader/status``    AutoTrader status

Safety rules encoded here (project-wide, non-negotiable):

- Default mode is PAPER / DRY_RUN. Live mode requires env
  ``GOLDQUANT_LIVE=1`` *and* an explicit in-app master switch in the
  start payload; anything else is forced back to paper.
- Every order must carry a hard stop-loss (enforced by RiskManager /
  executor; the API never strips SL/TP).
- Lot sizes are capped by the risk config hard max (absolute ceiling
  0.03); backtest / auto-trader requests above the cap are rejected.
- Account/positions fall back to clearly labelled MOCK data when no MT5
  gateway is wired in — never presented as real account state.
- No credentials anywhere: the gateway reads MT5 login/password from
  the environment only; this module never touches them.
"""

from __future__ import annotations

import itertools
import math
import os
from dataclasses import asdict, dataclass, fields, is_dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

__all__ = [
    "router",
    "register_routes",
    "dispatch",
    "HANDLERS",
    # plain handlers
    "list_strategies",
    "get_strategy",
    "run_backtest_handler",
    "mining_top10",
    "get_risk_config",
    "set_risk_config",
    "get_account",
    "get_positions",
    "panic_close_all",
    "start_auto_trader",
    "pause_auto_trader",
    "auto_trader_status",
    # state injection (used by app.main / tests)
    "set_gateway",
    "set_auto_trader",
    "set_risk_manager",
    "get_state",
    "reset_state",
    "live_env_enabled",
    # aliases
    "list_strategies_route",
    "get_strategy_route",
    "run_backtest_route",
    "mining_top10_route",
    "run_mining_route",
    "get_risk_config_route",
    "set_risk_config_route",
    "update_risk_config",
    "get_account_route",
    "get_positions_route",
    "panic_route",
    "panic",
    "auto_trader_start_route",
    "auto_trader_pause_route",
    "auto_trader_status_route",
]

# Absolute lot ceiling for XAUUSD in this project. The risk config's
# hard_max_lot may be lowered but never raised above this value.
ABSOLUTE_MAX_LOT = 0.03
DEFAULT_SYMBOL = "XAUUSD"


# ---------------------------------------------------------------------------
# Optional sibling modules (import-guarded: this module must import and its
# plain handlers must stay testable even before/without the other packages).
# ---------------------------------------------------------------------------

def _try_import(path: str):
    try:
        import importlib

        return importlib.import_module(path)
    except Exception:
        return None


def _load_registry() -> Dict[str, Any]:
    mod = _try_import("app.strategies.registry")
    if mod is None:
        mod = _try_import("backend.app.strategies.registry")
    if mod is not None:
        reg = getattr(mod, "STRATEGIES", None)
        if isinstance(reg, dict):
            return reg
    return {}


def _load_user_registry() -> Dict[str, Any]:
    """User-provided strategies (app.strategies.user_registry).

    Import-guarded like every sibling loader. The user registry loads
    its modules on import and records failures instead of raising, so
    this returns {} until the owner drops strategy files into
    strategies/user_lib/ (freeze order: listed, never auto-run here).
    """
    mod = _try_import("app.strategies.user_registry")
    if mod is None:
        mod = _try_import("backend.app.strategies.user_registry")
    if mod is not None:
        reg = getattr(mod, "USER_STRATEGIES", None)
        if isinstance(reg, dict):
            return reg
    return {}


def _load_engine_module():
    mod = _try_import("app.backtest.engine")
    if mod is None:
        mod = _try_import("backend.app.backtest.engine")
    return mod


def _load_mining_module():
    mod = _try_import("app.backtest.mining")
    if mod is None:
        mod = _try_import("backend.app.backtest.mining")
    return mod


def _load_risk_classes() -> Tuple[Any, Any]:
    """Return (RiskConfig, RiskManager) — real classes or local fallbacks."""
    mod = _try_import("app.core.risk_manager")
    if mod is None:
        mod = _try_import("backend.app.core.risk_manager")
    if mod is not None:
        cfg = getattr(mod, "RiskConfig", None)
        mgr = getattr(mod, "RiskManager", None)
        if cfg is not None and mgr is not None:
            return cfg, mgr
    return _FallbackRiskConfig, _FallbackRiskManager


def _load_auto_trader_cls():
    mod = _try_import("app.core.auto_trader")
    if mod is None:
        mod = _try_import("backend.app.core.auto_trader")
    if mod is not None:
        return getattr(mod, "AutoTrader", None)
    return None


# ---------------------------------------------------------------------------
# Fallback risk classes (used ONLY when app.core.risk_manager is absent, so
# the API layer still enforces the contract standalone in tests).
# ---------------------------------------------------------------------------

@dataclass
class _FallbackRiskConfig:
    daily_loss_limit_pct: float = 3.0
    max_positions: int = 3
    max_total_lot: float = 0.03
    default_lot: float = 0.01
    hard_max_lot: float = 0.03
    max_spread_points: int = 350
    point: float = 0.01


class _FallbackRiskManager:
    """Minimal contract-compatible RiskManager (hard SL + lot cap + halt)."""

    def __init__(self, config: Optional[_FallbackRiskConfig] = None):
        self.config = config or _FallbackRiskConfig()
        self.halted = False
        self._day_start_equity: Optional[float] = None

    def start_day(self, equity: float) -> None:
        self._day_start_equity = float(equity)

    def update_equity(self, equity: float) -> bool:
        if self._day_start_equity:
            loss_pct = (self._day_start_equity - float(equity)) / self._day_start_equity * 100.0
            if loss_pct >= float(self.config.daily_loss_limit_pct):
                self.halted = True
        return self.halted

    def check_order(self, action, lot, sl_price, price, open_positions_count=0,
                    open_total_lot=0.0):
        if self.halted:
            return False, "risk halted (daily loss limit or panic)"
        if sl_price is None or sl_price == 0:
            return False, "hard stop-loss required: sl_price missing/0"
        if lot is None or float(lot) <= 0:
            return False, "lot must be positive"
        if float(lot) > float(self.config.hard_max_lot):
            return False, "lot %s exceeds hard max %s" % (lot, self.config.hard_max_lot)
        if int(open_positions_count) >= int(self.config.max_positions):
            return False, "max positions reached"
        if float(open_total_lot) + float(lot) > float(self.config.max_total_lot) + 1e-12:
            return False, "max total lot exceeded"
        return True, "ok"

    def panic(self) -> None:
        self.halted = True

    def reset_panic(self) -> None:
        self.halted = False


# ---------------------------------------------------------------------------
# Module state (singletons; injectable for tests / app wiring)
# ---------------------------------------------------------------------------

def _default_auto_status() -> Dict[str, Any]:
    return {
        "running": False,
        "paused": False,
        "mode": "paper",
        "enabled_strategies": [],
        "started_at": None,
        "last_actions": [],
        "last_event": None,
    }


_state: Dict[str, Any] = {
    "risk_config": None,
    "risk_manager": None,
    "gateway": None,
    "auto_trader": None,
    "auto_status": _default_auto_status(),
}


def live_env_enabled() -> bool:
    """True only when the operator explicitly opted into live trading."""
    return os.environ.get("GOLDQUANT_LIVE", "") == "1"


def get_risk_config_obj():
    if _state["risk_config"] is None:
        cfg_cls, _ = _load_risk_classes()
        _state["risk_config"] = cfg_cls()
    return _state["risk_config"]


def get_risk_manager_obj():
    if _state["risk_manager"] is None:
        _, mgr_cls = _load_risk_classes()
        try:
            _state["risk_manager"] = mgr_cls(get_risk_config_obj())
        except TypeError:
            _state["risk_manager"] = mgr_cls()
    return _state["risk_manager"]


def set_gateway(gateway: Any) -> None:
    """Wire the MT5 gateway/connector used by account/positions/panic."""
    _state["gateway"] = gateway


def set_auto_trader(auto_trader: Any) -> None:
    _state["auto_trader"] = auto_trader


def set_risk_manager(risk_manager: Any) -> None:
    _state["risk_manager"] = risk_manager
    cfg = getattr(risk_manager, "config", None)
    if cfg is not None:
        _state["risk_config"] = cfg


def get_state() -> Dict[str, Any]:
    return _state


def reset_state() -> None:
    _state["risk_config"] = None
    _state["risk_manager"] = None
    _state["gateway"] = None
    _state["auto_trader"] = None
    _state["auto_status"] = _default_auto_status()


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def json_safe(obj: Any) -> Any:
    """Recursively convert obj into plain JSON-serialisable values."""
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        if obj != obj or obj in (float("inf"), float("-inf")):
            return None
        return obj
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [json_safe(v) for v in obj]
    if is_dataclass(obj) and not isinstance(obj, type):
        return json_safe(asdict(obj))
    # numpy / pandas scalars and timestamps
    item = getattr(obj, "item", None)
    if callable(item):
        try:
            return json_safe(item())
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


def _registry_entry(key: str) -> Optional[Dict[str, Any]]:
    reg = _load_registry()
    entry = reg.get(key)
    return entry if isinstance(entry, dict) else None


def _entry_cls(entry: Dict[str, Any]):
    return entry.get("cls") or entry.get("class") or entry.get("strategy_cls")


def _strategy_meta(key: str, entry: Dict[str, Any],
                   source: str = "builtin") -> Dict[str, Any]:
    return json_safe({
        "key": key,
        "name": entry.get("name", key),
        "magic": entry.get("magic"),
        "default_params": entry.get("default_params", {}),
        "param_grid": entry.get("param_grid", {}),
        "description": entry.get("description", ""),
        "source": entry.get("source", source),
    })


def _instantiate_strategy(key: str, params_override: Optional[dict] = None,
                          symbol: str = DEFAULT_SYMBOL):
    entry = _registry_entry(key)
    if entry is None:
        raise KeyError("unknown strategy: %s" % key)
    cls = _entry_cls(entry)
    if cls is None:
        raise KeyError("strategy %s has no class in registry" % key)
    params = dict(entry.get("default_params") or {})
    if params_override:
        params.update(params_override)
    magic = entry.get("magic")
    attempts = (
        {"magic_number": magic, "symbol": symbol, "params": params},
        {"magic_number": magic, "params": params},
        {"magic_number": magic, "symbol": symbol},
        {"magic_number": magic},
        {},
    )
    last_exc: Optional[Exception] = None
    for kwargs in attempts:
        try:
            return cls(**kwargs)
        except TypeError as exc:  # try the next constructor shape
            last_exc = exc
    raise TypeError("cannot instantiate strategy %s: %s" % (key, last_exc))


def bars_to_df(payload: Dict[str, Any]):
    """Build the contract OHLC DataFrame from a request payload.

    Accepts ``bars``/``data`` (list of row dicts) or ``csv`` (CSV text).
    Columns: time, open, high, low, close, volume.
    """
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


def _validate_lot(lot: Any) -> Tuple[Optional[float], Optional[str]]:
    try:
        value = float(lot)
    except (TypeError, ValueError):
        return None, "lot must be a number"
    if not math.isfinite(value) or value <= 0:
        return None, "lot must be positive"
    cap = float(getattr(get_risk_config_obj(), "hard_max_lot", ABSOLUTE_MAX_LOT))
    cap = min(cap, ABSOLUTE_MAX_LOT)
    if value > cap + 1e-12:
        return None, "lot %.4g exceeds hard max lot %.4g" % (value, cap)
    return value, None


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

def list_strategies(payload: Optional[dict] = None) -> Dict[str, Any]:
    reg = _load_registry()
    strategies = [_strategy_meta(key, entry) for key, entry in reg.items()
                  if isinstance(entry, dict)]
    # Owner-provided strategies (strategies/user_lib) are merged in with
    # a source='user' marker. A user key never shadows a built-in key.
    user_reg = _load_user_registry()
    builtin_keys = {s["key"] for s in strategies}
    for key, entry in user_reg.items():
        if key in builtin_keys or not isinstance(entry, dict):
            continue
        strategies.append(_strategy_meta(key, entry, source="user"))
    return {
        "ok": True,
        "source": "registry" if reg else "unavailable",
        "count": len(strategies),
        "strategies": strategies,
    }


def get_strategy(key: str, payload: Optional[dict] = None) -> Dict[str, Any]:
    entry = _registry_entry(key)
    if entry is not None:
        return {"ok": True, "strategy": _strategy_meta(key, entry)}
    user_entry = _load_user_registry().get(key)
    if isinstance(user_entry, dict):
        return {"ok": True,
                "strategy": _strategy_meta(key, user_entry, source="user")}
    return {"ok": False, "error": "unknown strategy: %s" % key, "strategy": None}


# ---------------------------------------------------------------------------
# Backtest
# ---------------------------------------------------------------------------

def run_backtest_handler(payload: Optional[dict] = None) -> Dict[str, Any]:
    payload = dict(payload or {})
    key = payload.get("strategy") or payload.get("strategy_key")
    if not key:
        return {"ok": False, "error": "payload must include 'strategy' (registry key)"}
    if _registry_entry(key) is None:
        return {"ok": False, "error": "unknown strategy: %s" % key}
    lot, err = _validate_lot(payload.get("lot", 0.01))
    if err:
        return {"ok": False, "error": err}
    try:
        df = bars_to_df(payload)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    engine = _load_engine_module()
    run_backtest = getattr(engine, "run_backtest", None) if engine else None
    if run_backtest is None:
        return {"ok": False, "error": "backtest engine unavailable"}
    try:
        strategy = _instantiate_strategy(
            key, payload.get("params"), payload.get("symbol", DEFAULT_SYMBOL))
        result = _call_with_kwargs(
            run_backtest,
            df=df,
            strategy=strategy,
            initial_balance=float(payload.get("initial_balance", 10000.0)),
            lot=lot,
            spread_price=float(payload.get("spread_price", 0.30)),
            slippage_price=float(payload.get("slippage_price", 0.05)),
            cost_per_trade=float(payload.get("cost_per_trade", 0.36)),
            contract_size=float(payload.get("contract_size", 100.0)),
        )
    except Exception as exc:  # engine/strategy failure is data, not a crash
        return {"ok": False, "error": "backtest failed: %s" % exc}
    if not isinstance(result, dict):
        return {"ok": False, "error": "backtest engine returned a non-dict result"}
    return json_safe({
        "ok": True,
        "strategy": key,
        "bars": len(df),
        "metrics": result.get("metrics", {}),
        "trades": result.get("trades", []),
        "equity_curve": result.get("equity_curve", []),
    })


# ---------------------------------------------------------------------------
# Mining (parameter search Top-N)
# ---------------------------------------------------------------------------

def _fallback_recommendation(metrics: Dict[str, Any]) -> Dict[str, Any]:
    """Local DEPLOY_PAPER / OBSERVE / REJECT labelling (Chinese reasons)."""
    trades = int(metrics.get("trades") or 0)
    pf = float(metrics.get("profit_factor") or 0.0)
    ret = float(metrics.get("total_return_pct") or 0.0)
    dd = float(metrics.get("max_drawdown_pct") or 0.0)
    reasons: List[str] = []
    if trades < 10:
        reasons.append("交易次数太少(%d)，样本不足" % trades)
    if pf < 1.0:
        reasons.append("利润因子 %.2f 小于 1，不赚钱" % pf)
    if dd > 25.0:
        reasons.append("最大回撤 %.1f%% 过大" % dd)
    if reasons:
        return {"label": "REJECT", "reasons": reasons}
    if pf >= 1.3 and ret > 0 and dd <= 15.0:
        return {"label": "DEPLOY_PAPER",
                "reasons": ["利润因子 %.2f、收益 %.1f%%、回撤 %.1f%%，可上模拟盘观察" % (pf, ret, dd)]}
    return {"label": "OBSERVE",
            "reasons": ["指标中性(利润因子 %.2f、收益 %.1f%%、回撤 %.1f%%)，继续观察" % (pf, ret, dd)]}


def _recommendation_for(mining_mod, metrics: Dict[str, Any],
                        result_row: Optional[dict] = None) -> Dict[str, Any]:
    fn = getattr(mining_mod, "recommendation", None) if mining_mod else None
    if callable(fn):
        for arg in (metrics, result_row or metrics):
            try:
                rec = fn(arg)
            except Exception:
                continue
            if isinstance(rec, dict):
                return {"label": rec.get("label", "OBSERVE"),
                        "reasons": rec.get("reasons", [])}
            if isinstance(rec, str):
                return {"label": rec, "reasons": []}
            if isinstance(rec, (list, tuple)) and len(rec) >= 1:
                return {"label": str(rec[0]),
                        "reasons": list(rec[1]) if len(rec) > 1 and isinstance(rec[1], (list, tuple)) else []}
    return _fallback_recommendation(metrics)


def _score_metrics(metrics: Dict[str, Any]) -> float:
    ret = float(metrics.get("total_return_pct") or 0.0)
    dd = float(metrics.get("max_drawdown_pct") or 0.0)
    pf = float(metrics.get("profit_factor") or 0.0)
    if pf == float("inf"):
        pf = 3.0
    return ret - dd + (pf - 1.0) * 5.0


def _fallback_mining(df, keys: List[str], payload: Dict[str, Any],
                     top_n: int) -> List[Dict[str, Any]]:
    engine = _load_engine_module()
    run_backtest = getattr(engine, "run_backtest", None) if engine else None
    if run_backtest is None:
        return []
    mining_mod = _load_mining_module()
    lot, _ = _validate_lot(payload.get("lot", 0.01))
    lot = lot or 0.01
    max_combos = int(payload.get("max_combos_per_strategy", 200))
    rows: List[Dict[str, Any]] = []
    for key in keys:
        entry = _registry_entry(key)
        if entry is None:
            continue
        grid = entry.get("param_grid") or {}
        grid_keys = [k for k, v in grid.items() if isinstance(v, (list, tuple)) and v]
        combos: List[Dict[str, Any]] = []
        if grid_keys:
            for values in itertools.product(*(list(grid[k]) for k in grid_keys)):
                combos.append(dict(zip(grid_keys, values)))
                if len(combos) >= max_combos:
                    break
        else:
            combos = [{}]
        for params in combos:
            try:
                strategy = _instantiate_strategy(
                    key, params, payload.get("symbol", DEFAULT_SYMBOL))
                result = _call_with_kwargs(
                    run_backtest, df=df, strategy=strategy,
                    initial_balance=float(payload.get("initial_balance", 10000.0)),
                    lot=lot,
                    spread_price=float(payload.get("spread_price", 0.30)),
                    slippage_price=float(payload.get("slippage_price", 0.05)),
                    cost_per_trade=float(payload.get("cost_per_trade", 0.36)),
                    contract_size=float(payload.get("contract_size", 100.0)),
                )
            except Exception:
                continue
            if not isinstance(result, dict):
                continue
            metrics = result.get("metrics", {}) or {}
            row = {
                "strategy": key,
                "name": entry.get("name", key),
                "magic": entry.get("magic"),
                "params": params,
                "metrics": metrics,
                "score": _score_metrics(metrics),
            }
            row["recommendation"] = _recommendation_for(mining_mod, metrics, row)
            rows.append(row)
    rows.sort(key=lambda r: r["score"], reverse=True)
    return rows[:top_n]


def mining_top10(payload: Optional[dict] = None) -> Dict[str, Any]:
    payload = dict(payload or {})
    top_n = int(payload.get("top_n", payload.get("top", 10)) or 10)
    try:
        df = bars_to_df(payload)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    reg = _load_registry()
    one = payload.get("strategy") or payload.get("strategy_key")
    keys = [one] if one else list(reg.keys())
    keys = [k for k in keys if _registry_entry(k) is not None]
    if not keys:
        return {"ok": False, "error": "no strategies available for mining"}

    # Prefer the dedicated mining module when it exposes a usable entrypoint.
    mining_mod = _load_mining_module()
    if mining_mod is not None:
        for name in ("mine_top10", "run_mining", "grid_search_top10",
                     "search_top10", "grid_search", "mine"):
            fn = getattr(mining_mod, name, None)
            if not callable(fn):
                continue
            for kwargs in (
                {"df": df, "strategy_key": one, "top_n": top_n},
                {"df": df, "strategies": keys, "top_n": top_n},
                {"df": df, "top_n": top_n},
                {"df": df},
            ):
                try:
                    out = _call_with_kwargs(fn, **kwargs)
                except Exception:
                    continue
                rows = out.get("results") if isinstance(out, dict) else out
                if isinstance(rows, list) and rows:
                    norm = []
                    for r in rows[:top_n]:
                        r = dict(r) if isinstance(r, dict) else {"value": r}
                        r.setdefault("score", _score_metrics(r.get("metrics", {}) or {}))
                        if "recommendation" not in r:
                            r["recommendation"] = _recommendation_for(
                                mining_mod, r.get("metrics", {}) or {}, r)
                        norm.append(r)
                    return json_safe({"ok": True, "source": "mining",
                                      "count": len(norm), "results": norm})
                break  # entrypoint exists but returned nothing usable

    rows = _fallback_mining(df, keys, payload, top_n)
    return json_safe({"ok": True, "source": "fallback_grid",
                      "count": len(rows), "results": rows})


# ---------------------------------------------------------------------------
# Risk config
# ---------------------------------------------------------------------------

def _config_dict() -> Dict[str, Any]:
    cfg = get_risk_config_obj()
    if is_dataclass(cfg) and not isinstance(cfg, type):
        return json_safe(asdict(cfg))
    out = {}
    for name in ("daily_loss_limit_pct", "max_positions", "max_total_lot",
                 "default_lot", "hard_max_lot", "max_spread_points", "point"):
        if hasattr(cfg, name):
            out[name] = json_safe(getattr(cfg, name))
    return out


def get_risk_config(payload: Optional[dict] = None) -> Dict[str, Any]:
    rm = get_risk_manager_obj()
    return {
        "ok": True,
        "config": _config_dict(),
        "halted": bool(getattr(rm, "halted", False)),
        "mode": "live" if (live_env_enabled() and _state["auto_status"].get("mode") == "live") else "paper",
        "live_env_enabled": live_env_enabled(),
    }


def set_risk_config(payload: Optional[dict] = None) -> Dict[str, Any]:
    payload = dict(payload or {})
    updates = payload.get("config") if isinstance(payload.get("config"), dict) else payload
    cfg_cls, mgr_cls = _load_risk_classes()
    known = {f.name for f in fields(cfg_cls)} if is_dataclass(cfg_cls) else set(_config_dict())
    clean: Dict[str, Any] = {}
    for name, value in dict(updates).items():
        if name in known:
            clean[name] = value
    if not clean:
        return {"ok": False, "error": "no recognised risk config fields in payload"}

    merged = _config_dict()
    merged.update(clean)
    # Safety invariants: the hard lot cap can never exceed the absolute
    # ceiling, and the default lot can never exceed the hard cap.
    try:
        hard = float(merged.get("hard_max_lot", ABSOLUTE_MAX_LOT))
    except (TypeError, ValueError):
        return {"ok": False, "error": "hard_max_lot must be a number"}
    if hard > ABSOLUTE_MAX_LOT + 1e-12:
        return {"ok": False,
                "error": "hard_max_lot %.4g exceeds absolute ceiling %.2f" % (hard, ABSOLUTE_MAX_LOT)}
    if not math.isfinite(hard) or hard <= 0:
        return {"ok": False, "error": "hard_max_lot must be positive"}
    try:
        default_lot = float(merged.get("default_lot", 0.01))
        daily = float(merged.get("daily_loss_limit_pct", 3.0))
        max_pos = int(merged.get("max_positions", 3))
    except (TypeError, ValueError, OverflowError):
        return {"ok": False, "error": "invalid numeric value in risk config"}
    if not math.isfinite(default_lot) or default_lot <= 0 or default_lot > hard + 1e-12:
        return {"ok": False, "error": "default_lot cannot exceed hard_max_lot"}
    if not (0 < daily <= 100):
        return {"ok": False, "error": "daily_loss_limit_pct must be in (0, 100]"}
    if max_pos < 1:
        return {"ok": False, "error": "max_positions must be >= 1"}

    coerced: Dict[str, Any] = {}
    field_types = {f.name: f.type for f in fields(cfg_cls)} if is_dataclass(cfg_cls) else {}
    for name, value in merged.items():
        t = field_types.get(name)
        try:
            if t in (int, "int"):
                coerced[name] = int(value)
            elif t in (float, "float"):
                coerced[name] = float(value)
            else:
                coerced[name] = value
        except (TypeError, ValueError, OverflowError):
            return {"ok": False, "error": "invalid value for %s: %r" % (name, value)}
    if any(isinstance(v, (int, float)) and not math.isfinite(v) for v in coerced.values()):
        return {"ok": False, "error": "risk config numbers must be finite"}
    try:
        new_cfg = cfg_cls(**{k: v for k, v in coerced.items() if k in known})
    except Exception as exc:
        return {"ok": False, "error": "cannot build risk config: %s" % exc}

    old_rm = _state.get("risk_manager")
    if old_rm is not None and isinstance(old_rm, mgr_cls):
        # Keep daily equity, loss streak and panic state across config edits.
        old_rm.config = new_cfg
        new_rm = old_rm
    else:
        try:
            new_rm = mgr_cls(new_cfg)
        except TypeError:
            new_rm = mgr_cls()
        if old_rm is not None and getattr(old_rm, "halted", False):
            new_rm.panic()
    _state["risk_config"] = new_cfg
    _state["risk_manager"] = new_rm
    trader = _state.get("auto_trader")
    if trader is not None:
        trader.risk = new_rm
        if getattr(trader, "scheduler", None) is not None:
            trader.scheduler.risk = new_rm
    result = get_risk_config()
    result["updated"] = sorted(clean.keys())
    return result


# ---------------------------------------------------------------------------
# Account / positions (gateway-backed, MOCK-safe)
# ---------------------------------------------------------------------------

_MOCK_ACCOUNT = {
    "login": 0,
    "balance": 10000.0,
    "equity": 10000.0,
    "margin": 0.0,
    "free_margin": 10000.0,
    "currency": "USD",
    "leverage": 100,
    "mode": "paper",
}


def _gateway_call(names: Tuple[str, ...], *args) -> Tuple[bool, Any]:
    gw = _state.get("gateway")
    if gw is None:
        return False, None
    for name in names:
        fn = getattr(gw, name, None)
        if callable(fn):
            try:
                return True, fn(*args)
            except Exception as exc:
                return False, exc
        if fn is not None and not args:
            return True, fn
    return False, None


def get_account(payload: Optional[dict] = None, gateway: Any = None) -> Dict[str, Any]:
    if gateway is not None:
        set_gateway(gateway)
    ok, value = _gateway_call(
        ("get_account", "account_info", "get_account_info", "fetch_account", "account"))
    if ok and isinstance(value, dict):
        return {"ok": True, "mock": False, "source": "gateway",
                "account": json_safe(value)}
    return {"ok": True, "mock": True, "source": "MOCK",
            "note": "no MT5 gateway connected — mock paper account",
            "account": dict(_MOCK_ACCOUNT)}


def _normalise_positions(value: Any) -> List[Dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, dict):
        value = value.get("positions", [])
    out: List[Dict[str, Any]] = []
    for pos in value or []:
        if isinstance(pos, dict):
            out.append(json_safe(pos))
        else:  # MT5 namedtuple-like object
            row = {}
            for attr in ("ticket", "symbol", "type", "volume", "price_open",
                         "price_current", "sl", "tp", "profit", "magic", "comment"):
                if hasattr(pos, attr):
                    row[attr] = json_safe(getattr(pos, attr))
            out.append(row)
    return out


def get_positions(payload: Optional[dict] = None, gateway: Any = None) -> Dict[str, Any]:
    if gateway is not None:
        set_gateway(gateway)
    ok, value = _gateway_call(
        ("get_positions", "positions", "fetch_positions", "open_positions",
         "get_open_positions"))
    if ok and value is not None and not isinstance(value, Exception):
        positions = _normalise_positions(value)
        return {"ok": True, "mock": False, "source": "gateway",
                "count": len(positions), "positions": positions}
    return {"ok": True, "mock": True, "source": "MOCK",
            "note": "no MT5 gateway connected — mock empty positions",
            "count": 0, "positions": []}


# ---------------------------------------------------------------------------
# Panic
# ---------------------------------------------------------------------------

def panic_close_all(payload: Optional[dict] = None) -> Dict[str, Any]:
    payload = dict(payload or {})
    rm = get_risk_manager_obj()
    if hasattr(rm, "panic"):
        rm.panic()
    status = _state["auto_status"]
    status["running"] = False
    status["paused"] = True
    status["last_event"] = "panic at %s" % _now_iso()

    positions = get_positions().get("positions", [])
    close_plan = [{
        "type": "close",
        "ticket": p.get("ticket"),
        "symbol": p.get("symbol", DEFAULT_SYMBOL),
        "magic": p.get("magic"),
        "volume": p.get("volume"),
    } for p in positions]

    # The gateway/executor itself enforces DRY_RUN vs live (env
    # GOLDQUANT_LIVE=1); we only forward the close-all when it exists.
    gateway_result = None
    ok, value = _gateway_call(
        ("panic_close_all", "close_all_positions", "close_all", "panic"))
    if ok:
        gateway_result = json_safe(value) if value is not None else "called"

    return json_safe({
        "ok": True,
        "halted": True,
        "mode": status.get("mode", "paper"),
        "live_env_enabled": live_env_enabled(),
        "positions_found": len(close_plan),
        "close_plan": close_plan,
        "gateway_result": gateway_result,
        "message": "已触发紧急停止：风控熔断生效，自动交易暂停，平仓计划已生成",
    })


# ---------------------------------------------------------------------------
# AutoTrader control
# ---------------------------------------------------------------------------

def _paper_executor(action, lot, sl_price, tp_price, magic):
    """Default executor: records intent, never sends a real order."""
    return {"status": "paper_filled", "action": action, "lot": lot,
            "sl_price": sl_price, "tp_price": tp_price, "magic": magic,
            "dry_run": True}


def _build_auto_trader(enabled_keys: List[str], lot: float, mode: str = "paper"):
    cls = _load_auto_trader_cls()
    if cls is None:
        return None
    strategies: Dict[str, Any] = {}
    for key in enabled_keys:
        try:
            strategies[key] = _instantiate_strategy(key)
        except Exception:
            continue
    if not strategies:
        return None
    rm = get_risk_manager_obj()
    from ..core.paper_account import get_paper_account
    executor = (_state.get("gateway") if mode == "live" else None) or get_paper_account()
    send = getattr(executor, "send_market_order", None) or getattr(executor, "execute", None)
    if callable(send):
        executor_callable = executor
    elif callable(executor) or callable(getattr(executor, "open_position", None)):
        executor_callable = executor
    else:
        executor_callable = _paper_executor
    try:
        trader = cls(strategies=strategies, risk=rm, executor=executor_callable, lot=lot)
        trader._routes_managed = True
        return trader
    except TypeError:
        try:
            return cls(strategies, rm, executor_callable, lot)
        except Exception:
            return None


def start_auto_trader(payload: Optional[dict] = None) -> Dict[str, Any]:
    payload = dict(payload or {})
    rm = get_risk_manager_obj()
    if bool(getattr(rm, "halted", False)):
        return {"ok": False, "error": "risk manager is halted; reset panic before starting",
                "status": auto_trader_status()}
    lot, err = _validate_lot(payload.get("lot", getattr(get_risk_config_obj(), "default_lot", 0.01)))
    if err:
        return {"ok": False, "error": err}

    reg = _load_registry()
    requested = payload.get("strategies") or payload.get("enabled_strategies")
    if requested:
        enabled = [k for k in requested if _registry_entry(k) is not None]
        unknown = [k for k in requested if _registry_entry(k) is None]
        if unknown:
            return {"ok": False, "error": "unknown strategies: %s" % ", ".join(map(str, unknown))}
    else:
        enabled = list(reg.keys())

    # Live mode needs BOTH the env opt-in and the in-app master switch.
    wants_live = str(payload.get("mode", "")).lower() == "live"
    master_switch = payload.get("master_switch", payload.get("live_confirmed", False)) is True
    live_ok = wants_live and master_switch and live_env_enabled()
    mode = "live" if live_ok else "paper"
    note = None
    if wants_live and not live_ok:
        note = ("live refused: requires env GOLDQUANT_LIVE=1 AND the in-app "
                "master switch; running in paper mode instead")

    current = _state.get("auto_trader")
    if current is None or getattr(current, "_routes_managed", False):
        if current is not None:
            current.pause()
        built = _build_auto_trader(enabled, lot, mode)
        if built is not None:
            _state["auto_trader"] = built

    trader = _state.get("auto_trader")
    if trader is None:
        return {"ok": False, "error": "no enabled strategies or AutoTrader unavailable"}
    trader.lot = lot
    scheduler = getattr(trader, "scheduler", None)
    if scheduler is not None:
        for magic, strategy in scheduler.all_strategies().items():
            scheduler.set_enabled(magic, any(
                getattr(strategy, "magic_number", magic) == _registry_entry(key).get("magic")
                for key in enabled))
    if callable(getattr(trader, "start", None)) and trader.start() is False:
        return {"ok": False, "error": "AutoTrader refused to start"}

    status = _state["auto_status"]
    status["running"] = True
    status["paused"] = False
    status["mode"] = mode
    status["enabled_strategies"] = enabled
    status["lot"] = lot
    status["started_at"] = _now_iso()
    status["last_event"] = "started (%s)" % mode
    result = auto_trader_status()
    result["note"] = note
    return result


def pause_auto_trader(payload: Optional[dict] = None) -> Dict[str, Any]:
    status = _state["auto_status"]
    status["running"] = False
    status["paused"] = True
    status["last_event"] = "paused at %s" % _now_iso()
    trader = _state.get("auto_trader")
    if trader is not None:
        for name in ("pause", "stop"):
            fn = getattr(trader, name, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
                break
    return auto_trader_status()


def auto_trader_status(payload: Optional[dict] = None) -> Dict[str, Any]:
    status = dict(_state["auto_status"])
    rm = get_risk_manager_obj()
    return json_safe({
        "ok": True,
        "running": status.get("running", False),
        "paused": status.get("paused", False),
        "mode": status.get("mode", "paper"),
        "live_env_enabled": live_env_enabled(),
        "halted": bool(getattr(rm, "halted", False)),
        "enabled_strategies": status.get("enabled_strategies", []),
        "lot": status.get("lot"),
        "started_at": status.get("started_at"),
        "last_event": status.get("last_event"),
        "last_actions": status.get("last_actions", []),
        "has_auto_trader": _state.get("auto_trader") is not None,
    })


# ---------------------------------------------------------------------------
# Aliases (discoverability for other packages / tests)
# ---------------------------------------------------------------------------

list_strategies_route = list_strategies
get_strategy_route = get_strategy
run_backtest_route = run_backtest_handler
mining_top10_route = mining_top10
run_mining_route = mining_top10
get_risk_config_route = get_risk_config
set_risk_config_route = set_risk_config
update_risk_config = set_risk_config
get_account_route = get_account
get_positions_route = get_positions
panic_route = panic_close_all
panic = panic_close_all
auto_trader_start_route = start_auto_trader
auto_trader_pause_route = pause_auto_trader
auto_trader_status_route = auto_trader_status


# ---------------------------------------------------------------------------
# Framework-free dispatch (so handlers are reachable without fastapi)
# ---------------------------------------------------------------------------

HANDLERS = {
    ("GET", "/strategies"): list_strategies,
    ("POST", "/backtest/run"): run_backtest_handler,
    ("POST", "/mining/top10"): mining_top10,
    ("GET", "/risk/config"): get_risk_config,
    ("POST", "/risk/config"): set_risk_config,
    ("PUT", "/risk/config"): set_risk_config,
    ("GET", "/account"): get_account,
    ("GET", "/positions"): get_positions,
    ("POST", "/panic"): panic_close_all,
    ("POST", "/auto-trader/start"): start_auto_trader,
    ("POST", "/auto-trader/pause"): pause_auto_trader,
    ("GET", "/auto-trader/status"): auto_trader_status,
}

# Backtest lab extensions share this existing API entrypoint and app wiring.
from . import backtest_routes as _backtest_routes
HANDLERS.update(_backtest_routes.HANDLERS)


def dispatch(method: str, path: str, payload: Optional[dict] = None) -> Dict[str, Any]:
    """Route a (method, path, payload) triple to the plain handlers."""
    method = method.upper()
    path = "/" + path.strip("/")
    fn = HANDLERS.get((method, path))
    if fn is not None:
        return fn(payload)
    if method == "GET" and path.startswith("/strategies/"):
        return get_strategy(path.rsplit("/", 1)[-1], payload)
    return {"ok": False, "error": "no route for %s %s" % (method, path)}


# ---------------------------------------------------------------------------
# FastAPI router (only when fastapi is installed)
# ---------------------------------------------------------------------------

router = None

try:  # pragma: no cover - exercised only in environments with fastapi
    from fastapi import APIRouter, Body

    router = APIRouter()
    if _backtest_routes.router is not None:
        router.include_router(_backtest_routes.router)

    @router.get("/strategies")
    def _api_list_strategies():
        return list_strategies()

    @router.get("/strategies/{strategy_key}")
    def _api_get_strategy(strategy_key: str):
        return get_strategy(strategy_key)

    @router.post("/backtest/run")
    def _api_run_backtest(payload: dict = Body(default={})):
        return run_backtest_handler(payload)

    @router.post("/mining/top10")
    def _api_mining_top10(payload: dict = Body(default={})):
        return mining_top10(payload)

    @router.get("/risk/config")
    def _api_get_risk_config():
        return get_risk_config()

    @router.post("/risk/config")
    def _api_set_risk_config(payload: dict = Body(default={})):
        return set_risk_config(payload)

    @router.put("/risk/config")
    def _api_put_risk_config(payload: dict = Body(default={})):
        return set_risk_config(payload)

    @router.get("/account")
    def _api_get_account():
        return get_account()

    @router.get("/positions")
    def _api_get_positions():
        return get_positions()

    @router.post("/panic")
    def _api_panic(payload: dict = Body(default={})):
        return panic_close_all(payload)

    @router.post("/auto-trader/start")
    def _api_auto_start(payload: dict = Body(default={})):
        return start_auto_trader(payload)

    @router.post("/auto-trader/pause")
    def _api_auto_pause(payload: dict = Body(default={})):
        return pause_auto_trader(payload)

    @router.get("/auto-trader/status")
    def _api_auto_status():
        return auto_trader_status()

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
