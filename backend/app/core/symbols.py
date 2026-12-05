"""Multi-symbol registry for gold-quant-app (Package 51).

Why this module exists
----------------------
The app started as XAUUSD-only, but the V2 outline extends it to the major
FX pairs and silver. Every symbol trades differently — point size, contract
size, typical spread, lot granularity — and, critically, **strategy
parameters must be tuned per symbol**: a gold ATR multiplier or session
window must never leak into EURUSD. This module is the single source of
truth for those facts:

- ``SYMBOLS``: registry keyed by symbol name. Each entry is a plain dict::

      {
          "symbol": "XAUUSD",
          "name_cn": "黄金",
          "point": 0.01,               # smallest price increment
          "digits": 2,                 # price decimal places
          "contract_size": 100.0,      # units per 1.0 lot (100 oz of gold)
          "default_spread_points": 35, # typical spread, in points
          "min_lot": 0.01,
          "lot_step": 0.01,
          "session_note": "...",       # human note on liquid hours
      }

- ``get_symbol(symbol)``: normalised lookup (case-insensitive); raises
  ``KeyError`` for unknown symbols — callers must not trade a symbol the
  registry does not know.
- ``get_symbol_params(symbol, base_params)``: returns a **deep copy** of the
  base parameter dict merged with that symbol's overrides from
  ``SYMBOL_PARAM_OVERRIDES``. The returned dict is fully independent:
  mutating it (or any nested dict/list inside it) never affects the base
  dict, another symbol's params, or the registry itself.

Contract sizes follow the MT5 convention: 1.0 lot of XAUUSD = 100 oz,
XAGUSD = 5,000 oz, FX pairs = 100,000 units of base currency, US30/NAS100
index CFDs are broker-dependent (commonly 1 unit per lot) — always confirm
against ``mt5.symbol_info`` on the real terminal before live use; the
registry values are sane defaults for paper/backtest, not gospel.

Stdlib only, so this imports anywhere (tests, backtest, gateway).
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------
# default_spread_points is a *typical* value used for backtest cost defaults
# and sanity checks; the live spread gate lives in RiskConfig.max_spread_points
# (risk_manager.py) and the gateway reads the real spread from the terminal.

SYMBOLS: Dict[str, Dict[str, Any]] = {
    "XAUUSD": {
        "symbol": "XAUUSD",
        "name_cn": "黄金",
        "point": 0.01,
        "digits": 2,
        "contract_size": 100.0,
        "default_spread_points": 35,
        "min_lot": 0.01,
        "lot_step": 0.01,
        "session_note": "伦敦+纽约重叠时段（北京时间约15:00-24:00）流动性最好；"
                        "点差在数据公布与亚盘清淡时段明显放大，须过点差过滤。",
    },
    "XAGUSD": {
        "symbol": "XAGUSD",
        "name_cn": "白银",
        "point": 0.001,
        "digits": 3,
        "contract_size": 5000.0,
        "default_spread_points": 30,
        "min_lot": 0.01,
        "lot_step": 0.01,
        "session_note": "跟随黄金但波动更剧烈；流动性弱于黄金，清淡时段点差跳动大。",
    },
    "EURUSD": {
        "symbol": "EURUSD",
        "name_cn": "欧元/美元",
        "point": 0.00001,
        "digits": 5,
        "contract_size": 100000.0,
        "default_spread_points": 10,
        "min_lot": 0.01,
        "lot_step": 0.01,
        "session_note": "全球流动性最好的货币对；伦敦与纽约时段最活跃，亚盘偏震荡。",
    },
    "GBPUSD": {
        "symbol": "GBPUSD",
        "name_cn": "英镑/美元",
        "point": 0.00001,
        "digits": 5,
        "contract_size": 100000.0,
        "default_spread_points": 15,
        "min_lot": 0.01,
        "lot_step": 0.01,
        "session_note": "波动大于欧元，伦敦开盘前后行情最集中；英国数据时段点差放大。",
    },
    "USDJPY": {
        "symbol": "USDJPY",
        "name_cn": "美元/日元",
        "point": 0.001,
        "digits": 3,
        "contract_size": 100000.0,
        "default_spread_points": 12,
        "min_lot": 0.01,
        "lot_step": 0.01,
        "session_note": "亚盘（东京时段）同样活跃；对美债收益率与风险情绪敏感。",
    },
    "GBPJPY": {
        "symbol": "GBPJPY",
        "name_cn": "英镑/日元",
        "point": 0.001,
        "digits": 3,
        "contract_size": 100000.0,
        "default_spread_points": 25,
        "min_lot": 0.01,
        "lot_step": 0.01,
        "session_note": "交叉盘里波动最大之一，点差宽于直盘；仓位与止损须按其波动单独调。",
    },
    "US30": {
        "symbol": "US30",
        "name_cn": "道琼斯30指数",
        "point": 1.0,
        "digits": 0,
        "contract_size": 1.0,
        "default_spread_points": 300,
        "min_lot": 0.01,
        "lot_step": 0.01,
        "session_note": "可选品种：合约大小随经纪商差异极大，上实盘前必须用 "
                        "mt5.symbol_info 核对；仅美股时段流动性正常。",
    },
    "NAS100": {
        "symbol": "NAS100",
        "name_cn": "纳斯达克100指数",
        "point": 1.0,
        "digits": 0,
        "contract_size": 1.0,
        "default_spread_points": 200,
        "min_lot": 0.01,
        "lot_step": 0.01,
        "session_note": "可选品种：合约大小随经纪商差异极大，上实盘前必须用 "
                        "mt5.symbol_info 核对；美股开盘与数据时段波动剧烈。",
    },
}

#: Symbols enabled by default: gold + majors. Indices are opt-in.
DEFAULT_SYMBOLS: List[str] = ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "GBPJPY", "XAGUSD"]
OPTIONAL_SYMBOLS: List[str] = ["US30", "NAS100"]

# ---------------------------------------------------------------------------
# Per-symbol strategy parameter overrides
# ---------------------------------------------------------------------------
# Keys are strategy-parameter names (shared vocabulary across the strategy
# library: ATR periods/multipliers, session windows). Values override the
# caller's base params inside get_symbol_params(). These are *starting
# points* for per-symbol tuning, not backtested optima — each symbol should
# be re-mined independently in the backtest lab before paper/live use.
# XAUUSD itself has no entry: gold is the base tuning of this app.

SYMBOL_PARAM_OVERRIDES: Dict[str, Dict[str, Any]] = {
    "EURUSD": {
        "atr_period": 14,
        "sl_atr_mult": 1.5,
        "tp_atr_mult": 2.5,
        "session": "london_newyork",
    },
    "GBPUSD": {
        "atr_period": 14,
        "sl_atr_mult": 1.8,
        "tp_atr_mult": 3.0,
        "session": "london_newyork",
    },
    "USDJPY": {
        "atr_period": 14,
        "sl_atr_mult": 1.5,
        "tp_atr_mult": 2.5,
        "session": "tokyo_london",
    },
    "GBPJPY": {
        "atr_period": 14,
        "sl_atr_mult": 2.2,
        "tp_atr_mult": 3.5,
        "session": "london_newyork",
    },
    "XAGUSD": {
        "atr_period": 14,
        "sl_atr_mult": 2.0,
        "tp_atr_mult": 3.0,
        "session": "london_newyork",
    },
}


# ---------------------------------------------------------------------------
# Lookup helpers
# ---------------------------------------------------------------------------

def normalize_symbol(symbol: str) -> str:
    """Normalise a symbol name: strip whitespace, upper-case."""
    return str(symbol).strip().upper()


def get_symbol(symbol: str) -> Dict[str, Any]:
    """Return a copy of the registry entry for ``symbol``.

    Raises ``KeyError`` for unknown symbols — trading an unregistered
    symbol is a programming error and must fail loudly, not silently
    fall back to gold's parameters.
    """
    key = normalize_symbol(symbol)
    try:
        return copy.deepcopy(SYMBOLS[key])
    except KeyError:
        raise KeyError(
            f"unknown symbol {symbol!r}; registered: {sorted(SYMBOLS)}"
        ) from None


def has_symbol(symbol: str) -> bool:
    return normalize_symbol(symbol) in SYMBOLS


def list_symbols(include_optional: bool = False) -> List[str]:
    """Registered symbol names; indices only when ``include_optional``."""
    if include_optional:
        return list(SYMBOLS)
    return [s for s in SYMBOLS if s not in OPTIONAL_SYMBOLS]


def get_symbol_params(symbol: str, base_params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return independent strategy params for ``symbol``.

    Starts from a **deep copy** of ``base_params`` (default: empty dict),
    then applies this symbol's overrides from ``SYMBOL_PARAM_OVERRIDES``
    (also deep-copied), and stamps ``params["symbol"]``. Mutating the
    result — including nested dicts/lists — never affects the base dict,
    the registry, or params returned for another symbol.
    """
    key = normalize_symbol(symbol)
    if key not in SYMBOLS:
        raise KeyError(
            f"unknown symbol {symbol!r}; registered: {sorted(SYMBOLS)}"
        )
    params: Dict[str, Any] = copy.deepcopy(base_params) if base_params else {}
    overrides = SYMBOL_PARAM_OVERRIDES.get(key)
    if overrides:
        params.update(copy.deepcopy(overrides))
    params["symbol"] = key
    return params


__all__ = [
    "SYMBOLS",
    "DEFAULT_SYMBOLS",
    "OPTIONAL_SYMBOLS",
    "SYMBOL_PARAM_OVERRIDES",
    "normalize_symbol",
    "get_symbol",
    "has_symbol",
    "list_symbols",
    "get_symbol_params",
]
