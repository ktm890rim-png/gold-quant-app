"""Strategy registry for gold-quant-app.

Exposes ``STRATEGIES``: key -> {
    "name":           human-readable strategy name,
    "cls":            strategy class (subclass of BaseStrategy),
    "magic":          unique MT5 magic number (>= 51001),
    "default_params": dict of default parameters,
    "param_grid":     dict param -> list of candidate values (for mining),
    "description":    Chinese description,
}

Every strategy in this project is registered here:

    key                  magic  module
    -------------------  -----  --------------------------
    orb_breakout         51001  strategies/orb_breakout.py
    ema_atr_trend        51002  strategies/ema_atr_trend.py
    bollinger_reversion  51003  strategies/bollinger_reversion.py
    session_breakout     51004  strategies/session_breakout.py
    atr_trailing         51005  strategies/atr_trailing.py

Import safety: each strategy module is imported defensively. If a module
is missing or its class cannot be found, that entry is SKIPPED and the
reason is recorded in ``REGISTRY_LOAD_NOTES`` — importing this registry
never crashes because one strategy file is absent.

Usage:
    from backend.app.strategies.registry import STRATEGIES, create_strategy
    strat = create_strategy("ema_atr_trend")            # registry magic/params
    strat = create_strategy("ema_atr_trend", {"ema_fast": 12})

Safety: this module only maps names to classes/parameters. It never
places orders, never reads credentials, and never imports anything from
~/workspace/mt5-trader.
"""
from __future__ import annotations

import copy
import importlib
from typing import Any, Dict, List, Optional

from .base import BaseStrategy

__all__ = [
    "STRATEGIES",
    "REGISTRY_LOAD_NOTES",
    "get_strategy",
    "create_strategy",
    "list_strategies",
]


# ---------------------------------------------------------------------------
# Static catalogue: key -> registration spec (class resolved at import time)
# ---------------------------------------------------------------------------

_CATALOGUE: Dict[str, Dict[str, Any]] = {
    "orb_breakout": {
        "module": "orb_breakout",
        "class_candidates": [
            "ORBBreakoutStrategy", "OrbBreakoutStrategy", "ORBStrategy",
        ],
        "display_name": "ORB Breakout",
        "magic": 51001,
        "fallback_params": {
            "session_start": "08:00",
            "session_start_hour": 8,
            "session_start_minute": 0,
            "range_minutes": 30,
            "buffer_price": 0.0,
            "one_trade_per_session": True,
            "atr_period": 14,
            "sl_mode": "atr",
            "tp_mode": "rr",
            "atr_sl_mult": 1.5,
            "atr_tp_mult": 3.0,
            "rr_ratio": 2.0,
        },
        "param_grid": {
            "range_minutes": [15, 30, 60],
            "atr_sl_mult": [1.0, 1.5, 2.0],
            "rr_ratio": [1.5, 2.0, 3.0],
            "buffer_price": [0.0, 0.3],
        },
        "description": (
            "开盘区间突破策略：以开盘后一段时间（默认30分钟）形成的价格区间高低点为界，"
            "收盘价向上突破区间高点做多、向下突破区间低点做空，每个交易时段默认只取第一次突破，"
            "止损止盈按ATR或区间高度计算，每笔信号都带硬止损。"
        ),
    },
    "ema_atr_trend": {
        "module": "ema_atr_trend",
        "class_candidates": [
            "EmaAtrTrendStrategy", "EMAAtrTrendStrategy",
            "EMAATRTrendStrategy", "EmaAtrTrend",
        ],
        "display_name": "EMA ATR Trend",
        "magic": 51002,
        "fallback_params": {
            "ema_fast": 20,
            "ema_slow": 50,
            "atr_period": 14,
            "atr_sl_mult": 1.5,
            "atr_tp_mult": 3.0,
            "sl_atr_mult": 1.5,
            "tp_atr_mult": 3.0,
        },
        "param_grid": {
            "ema_fast": [10, 20, 30],
            "ema_slow": [50, 100, 200],
            "atr_sl_mult": [1.0, 1.5, 2.0],
            "atr_tp_mult": [2.0, 3.0, 4.0],
        },
        "description": (
            "EMA趋势跟踪策略：快慢两条指数均线判断趋势方向，快线在慢线之上只做多、之下只做空，"
            "均线金叉/死叉或价格站上/跌破快线时入场，止损止盈按ATR倍数动态计算，"
            "适合黄金单边趋势行情，每笔信号都带硬止损。"
        ),
    },
    "bollinger_reversion": {
        "module": "bollinger_reversion",
        "class_candidates": [
            "BollingerReversionStrategy", "BollingerMeanReversionStrategy",
            "BollingerReversion",
        ],
        "display_name": "Bollinger Mean Reversion",
        "magic": 51003,
        "fallback_params": {
            "bb_period": 20,
            "bb_std": 2.0,
            "bollinger_period": 20,
            "bollinger_std": 2.0,
            "atr_period": 14,
            "atr_sl_mult": 1.5,
            "atr_tp_mult": 2.0,
            "sl_atr_mult": 1.5,
            "tp_atr_mult": 2.0,
        },
        "param_grid": {
            "bb_period": [14, 20, 30],
            "bb_std": [1.5, 2.0, 2.5],
            "atr_sl_mult": [1.0, 1.5, 2.0],
            "atr_tp_mult": [1.5, 2.0, 3.0],
        },
        "description": (
            "布林带均值回归策略：价格触及或跌破布林带下轨视为超卖、反弹做多，触及上轨视为超买、回落做空，"
            "目标位看向中轨附近，止损按ATR倍数设置，适合黄金震荡行情，每笔信号都带硬止损。"
        ),
    },
    "session_breakout": {
        "module": "session_breakout",
        "class_candidates": [
            "SessionBreakoutStrategy", "SessionBreakout",
        ],
        "display_name": "Session Breakout",
        "magic": 51004,
        "fallback_params": {
            "range_start_hour": 0,
            "range_end_hour": 7,
            "min_range_bars": 3,
            "trade_start_hour": 7,
            "trade_end_hour": 22,
            "avoid_asia": True,
            "buffer_price": 0.0,
            "require_close_break": True,
            "one_trade_per_day": True,
            "atr_period": 14,
            "sl_atr_mult": 1.5,
            "tp_atr_mult": 3.0,
            "fallback_rr": 2.0,
        },
        "param_grid": {
            "trade_start_hour": [7, 8, 13],
            "sl_atr_mult": [1.0, 1.5, 2.0],
            "tp_atr_mult": [2.0, 3.0, 4.0],
            "buffer_price": [0.0, 0.3],
        },
        "description": (
            "时段突破策略：以亚盘时段高低点为参考区间，伦敦/纽约时段内价格突破区间高点做多、"
            "跌破低点做空，并带时段过滤避免在流动性差的时段开仓，止损止盈按ATR倍数计算，"
            "每笔信号都带硬止损。"
        ),
    },
    "atr_trailing": {
        "module": "atr_trailing",
        "class_candidates": [
            "AtrTrailingStrategy", "ATRTrailingStrategy",
            "ATRTrailingStopStrategy", "AtrTrailingStopStrategy",
            "ATRTrailing",
        ],
        "display_name": "ATR Trailing Stop",
        "magic": 51005,
        "fallback_params": {
            "atr_period": 14,
            "atr_multiplier": 2.0,
            "activation_atr_mult": 0.0,
            "min_step": 0.10,
            "use_breakeven": False,
            "breakeven_trigger_atr": 1.0,
            "breakeven_offset": 0.0,
        },
        "param_grid": {
            "atr_period": [10, 14, 20],
            "atr_multiplier": [1.5, 2.0, 3.0],
            "activation_atr_mult": [0.0, 1.0, 2.0],
        },
        "description": (
            "ATR移动止损策略组件：入场逻辑跟随趋势信号，持仓后通过on_tick按ATR倍数动态上移/下移止损，"
            "盈利达到激活距离后启动追踪，让利润奔跑同时锁定已有盈利；也可作为独立策略使用，"
            "初始止损同样为硬止损，绝不无止损持仓。"
        ),
    },
}


# ---------------------------------------------------------------------------
# Defensive loading
# ---------------------------------------------------------------------------

#: key -> human-readable note for every catalogue entry that was skipped
#: (missing module / class not found / import error). Empty when all load.
REGISTRY_LOAD_NOTES: Dict[str, str] = {}


def _import_strategy_module(module_name: str):
    """Import a sibling strategy module, trying the plausible paths."""
    errors: List[str] = []
    candidates: List[str] = []
    if __package__:
        candidates.append(f"{__package__}.{module_name}")
    candidates.append(f"backend.app.strategies.{module_name}")
    candidates.append(f"app.strategies.{module_name}")
    candidates.append(module_name)
    seen = set()
    for dotted in candidates:
        if dotted in seen:
            continue
        seen.add(dotted)
        try:
            return importlib.import_module(dotted)
        except Exception as exc:  # missing module or broken import: try next
            errors.append(f"{dotted}: {type(exc).__name__}: {exc}")
    raise ImportError("; ".join(errors))


def _resolve_class(module, candidates: List[str]):
    """Find the strategy class in a module.

    Tries the candidate names first, then falls back to any class defined
    in the module whose name ends with 'Strategy' (excluding BaseStrategy).
    """
    for name in candidates:
        cls = getattr(module, name, None)
        if isinstance(cls, type):
            return cls
    found = None
    for attr_name in dir(module):
        if attr_name == "BaseStrategy" or not attr_name.endswith("Strategy"):
            continue
        obj = getattr(module, attr_name, None)
        if isinstance(obj, type) and getattr(obj, "__module__", None) == module.__name__:
            found = obj
            break
    return found


def _class_default_params(cls, module) -> Optional[dict]:
    """Authoritative defaults from the class/module, if it declares any."""
    for source in (getattr(cls, "default_params", None),
                   getattr(module, "DEFAULT_PARAMS", None),
                   getattr(cls, "DEFAULT_PARAMS", None)):
        if isinstance(source, dict) and source:
            return copy.deepcopy(source)
    return None


def _class_param_grid(cls, module) -> Optional[dict]:
    for source in (getattr(cls, "param_grid", None),
                   getattr(module, "PARAM_GRID", None),
                   getattr(cls, "PARAM_GRID", None)):
        if isinstance(source, dict) and source:
            return copy.deepcopy(source)
    return None


def _build_registry() -> Dict[str, Dict[str, Any]]:
    registry: Dict[str, Dict[str, Any]] = {}
    used_magics: set = set()
    for key, spec in _CATALOGUE.items():
        try:
            module = _import_strategy_module(spec["module"])
        except Exception as exc:
            REGISTRY_LOAD_NOTES[key] = f"module import failed: {exc}"
            continue
        cls = _resolve_class(module, spec["class_candidates"])
        if cls is None:
            REGISTRY_LOAD_NOTES[key] = (
                f"no strategy class found in module {spec['module']!r} "
                f"(tried {spec['class_candidates']})"
            )
            continue
        if not issubclass(cls, BaseStrategy):
            REGISTRY_LOAD_NOTES[key] = (
                f"{cls.__name__} does not subclass BaseStrategy")
            continue
        if cls.generate_signals is BaseStrategy.generate_signals:
            REGISTRY_LOAD_NOTES[key] = (
                f"{cls.__name__} does not override generate_signals()")
            continue

        magic = int(spec["magic"])
        if magic in used_magics:  # paranoia: magics must stay unique
            REGISTRY_LOAD_NOTES[key] = f"duplicate magic {magic}; skipped"
            continue
        used_magics.add(magic)

        # Default params: registry fallbacks first, the class's own
        # declared defaults win (they are what generate_signals reads).
        default_params: Dict[str, Any] = copy.deepcopy(spec["fallback_params"])
        class_defaults = _class_default_params(cls, module)
        if class_defaults:
            default_params.update(class_defaults)

        param_grid = _class_param_grid(cls, module) or copy.deepcopy(
            spec["param_grid"])

        name = getattr(cls, "name", None)
        if not isinstance(name, str) or not name.strip() \
                or name == "base" or name == key:
            name = spec["display_name"]

        registry[key] = {
            "name": name,
            "cls": cls,
            "magic": magic,
            "default_params": default_params,
            "param_grid": param_grid,
            "description": spec["description"],
        }
    return registry


#: key -> {name, cls, magic, default_params, param_grid, description}
STRATEGIES: Dict[str, Dict[str, Any]] = _build_registry()


# ---------------------------------------------------------------------------
# Convenience helpers
# ---------------------------------------------------------------------------

def get_strategy(key: str) -> Dict[str, Any]:
    """Return the registry entry for `key` (raises KeyError if unknown)."""
    if key not in STRATEGIES:
        note = REGISTRY_LOAD_NOTES.get(key)
        extra = f" (load note: {note})" if note else ""
        raise KeyError(f"unknown strategy: {key!r}{extra}")
    return STRATEGIES[key]


def create_strategy(key: str, params: Optional[dict] = None,
                    symbol: str = "XAUUSD"):
    """Instantiate a registered strategy with its registry magic number.

    Caller-supplied `params` are merged over the registry default_params.
    """
    entry = get_strategy(key)
    merged: Dict[str, Any] = copy.deepcopy(entry["default_params"])
    if params:
        merged.update(params)
    return entry["cls"](magic_number=int(entry["magic"]), symbol=symbol,
                        params=merged)


def list_strategies() -> List[Dict[str, Any]]:
    """Serializable summary of the registry (no class objects)."""
    out: List[Dict[str, Any]] = []
    for key, entry in STRATEGIES.items():
        out.append({
            "key": key,
            "name": entry["name"],
            "magic": entry["magic"],
            "default_params": copy.deepcopy(entry["default_params"]),
            "param_grid": copy.deepcopy(entry["param_grid"]),
            "description": entry["description"],
        })
    return out
