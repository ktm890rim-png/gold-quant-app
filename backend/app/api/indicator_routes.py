"""Indicator / combo API layer for the gold-quant backend (package #43).

This is the chart-facing counterpart of :mod:`app.api.routes`: it serves
the indicator library (package #41, ``app.indicators.library``) and the
indicator-combo registry (package #42, ``app.indicators.combos``) to the
frontend so the chart can draw TradingView-style overlays, oscillators
and buy/sell signal markers — using the *same* calculations as the
auto-trader and the backtest engine (one source of truth).

Like ``routes.py``, the route logic lives in plain module-level functions
so it is unit-testable without fastapi installed; when fastapi *is*
available an ``APIRouter`` is built at the bottom and re-exported as
``router``.

Plain handlers:

- ``list_indicators()``                 metadata for the indicator menu
- ``list_combos()``                     metadata for the combo presets
- ``indicator_series(df, name, params)``  one indicator as chart points:
  ``[{time, time_iso, value, ...}]`` (multi-line indicators add their
  own fields, e.g. Bollinger ``upper``/``middle``/``lower``)
- ``combo_signals(df, combo_key, params)`` signal rows only:
  ``[{time, time_iso, signal, sl_price, tp_price}]`` with
  ``signal`` in {1 (buy), -1 (sell)}

``df`` is the project contract OHLC DataFrame (columns: time, open,
high, low, close, volume); a list of row dicts or a routes-style payload
dict (``bars``/``csv``) is also accepted and coerced.

Times are emitted both as unix seconds (``time``, what
lightweight-charts wants) and as ISO strings (``time_iso``).

The sibling library/combos modules are import-guarded: if they are not
present yet, ``list_*`` falls back to the built-in metadata below and
``indicator_series`` / ``combo_signals`` fall back to small local
implementations of the core indicators, so this layer stays testable
standalone. No trading happens here — this module only computes and
formats series/signals; order safety (hard SL, lot cap, DRY_RUN) lives
in the risk manager / executor.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

__all__ = [
    "router",
    "register_routes",
    "dispatch",
    "HANDLERS",
    # plain handlers
    "list_indicators",
    "list_combos",
    "indicator_series",
    "combo_signals",
    "indicator_series_handler",
    "combo_signals_handler",
    # metadata / helpers (used by tests and the frontend menu)
    "INDICATOR_META",
    "COMBO_META",
    "INDICATOR_ALIASES",
]

DEFAULT_SYMBOL = "XAUUSD"


# ---------------------------------------------------------------------------
# Optional sibling modules (import-guarded, same pattern as routes.py)
# ---------------------------------------------------------------------------

def _try_import(path: str):
    try:
        import importlib

        return importlib.import_module(path)
    except Exception:
        return None


def _load_library():
    mod = _try_import("app.indicators.library")
    if mod is None:
        mod = _try_import("backend.app.indicators.library")
    return mod


def _load_combos_module():
    mod = _try_import("app.indicators.combos")
    if mod is None:
        mod = _try_import("backend.app.indicators.combos")
    return mod


# ---------------------------------------------------------------------------
# Built-in metadata (fallback + frontend indicator menu contract)
#
# type: "overlay"     -> drawn on the main price chart (lines/zones)
#       "oscillator" -> drawn in a separate pane below the chart
# ---------------------------------------------------------------------------

INDICATOR_META: Dict[str, Dict[str, Any]] = {
    "ema": {
        "name": "指数移动平均线", "name_en": "EMA", "type": "overlay",
        "default_params": {"period": 20},
        "outputs": ["value"],
        "description": "指数加权均线，权重偏向近期价格，常用于趋势跟踪。",
    },
    "sma": {
        "name": "简单移动平均线", "name_en": "SMA", "type": "overlay",
        "default_params": {"period": 20},
        "outputs": ["value"],
        "description": "简单算术均线，平滑价格、判断大方向。",
    },
    "bollinger": {
        "name": "布林带", "name_en": "Bollinger Bands", "type": "overlay",
        "default_params": {"period": 20, "std": 2.0},
        "outputs": ["upper", "middle", "lower"],
        "description": "均线 ± 标准差通道，衡量波动与超买超卖区间。",
    },
    "vwap": {
        "name": "成交量加权均价", "name_en": "VWAP", "type": "overlay",
        "default_params": {},
        "outputs": ["value"],
        "description": "按成交量加权的日内均价，机构成本参考线。",
    },
    "donchian": {
        "name": "唐奇安通道", "name_en": "Donchian Channel", "type": "overlay",
        "default_params": {"period": 20},
        "outputs": ["upper", "middle", "lower"],
        "description": "N 日最高/最低通道，经典突破系统基础。",
    },
    "ichimoku": {
        "name": "一目均衡表", "name_en": "Ichimoku Cloud", "type": "overlay",
        "default_params": {"tenkan_period": 9, "kijun_period": 26, "senkou_period": 52},
        "outputs": ["tenkan", "kijun", "senkou_a", "senkou_b", "chikou"],
        "description": "转换线/基准线/云层，一眼看清趋势、支撑与阻力。",
    },
    "supertrend": {
        "name": "超级趋势", "name_en": "Supertrend", "type": "overlay",
        "default_params": {"period": 10, "multiplier": 3.0},
        "outputs": ["value", "direction"],
        "description": "基于 ATR 的趋势跟踪线，翻转即趋势反转信号。",
    },
    "rsi": {
        "name": "相对强弱指标", "name_en": "RSI", "type": "oscillator",
        "default_params": {"period": 14},
        "outputs": ["value"],
        "description": "0-100 动量震荡指标，70 以上超买、30 以下超卖。",
    },
    "macd": {
        "name": "指数平滑异同移动平均线", "name_en": "MACD", "type": "oscillator",
        "default_params": {"fast_period": 12, "slow_period": 26, "signal_period": 9},
        "outputs": ["macd", "signal", "hist"],
        "description": "快慢 EMA 差值与其信号线，金叉死叉与柱状图动量。",
    },
    "atr": {
        "name": "平均真实波幅", "name_en": "ATR", "type": "oscillator",
        "default_params": {"period": 14},
        "outputs": ["value"],
        "description": "波动幅度指标，常用于止损/止盈距离与仓位计算。",
    },
}

INDICATOR_ALIASES: Dict[str, str] = {
    "ema": "ema", "sma": "sma", "ma": "sma",
    "bollinger": "bollinger", "bollinger_bands": "bollinger", "bb": "bollinger",
    "布林带": "bollinger", "布林": "bollinger",
    "vwap": "vwap", "成交量加权均价": "vwap",
    "donchian": "donchian", "donchian_channel": "donchian", "dc": "donchian",
    "唐奇安": "donchian", "唐奇安通道": "donchian",
    "ichimoku": "ichimoku", "ichimoku_cloud": "ichimoku",
    "一目均衡表": "ichimoku", "一目": "ichimoku",
    "supertrend": "supertrend", "super_trend": "supertrend", "st": "supertrend",
    "超级趋势": "supertrend",
    "rsi": "rsi", "相对强弱": "rsi", "相对强弱指标": "rsi",
    "macd": "macd",
    "atr": "atr", "平均真实波幅": "atr",
    "均线": "ema", "指数移动平均线": "ema", "简单移动平均线": "sma",
}

# Function-name candidates in the library module per indicator key.
_LIBRARY_FUNCS: Dict[str, Tuple[str, ...]] = {
    "ema": ("ema", "calc_ema", "exponential_moving_average"),
    "sma": ("sma", "calc_sma", "simple_moving_average"),
    "bollinger": ("bollinger", "bollinger_bands", "calc_bollinger", "bb"),
    "vwap": ("vwap", "calc_vwap"),
    "donchian": ("donchian", "donchian_channel", "calc_donchian"),
    "ichimoku": ("ichimoku", "ichimoku_cloud", "calc_ichimoku"),
    "supertrend": ("supertrend", "calc_supertrend"),
    "rsi": ("rsi", "calc_rsi"),
    "macd": ("macd", "calc_macd"),
    "atr": ("atr", "calc_atr", "average_true_range"),
}

COMBO_META: Dict[str, Dict[str, Any]] = {
    "trend_combo": {
        "name": "趋势组合", "name_en": "Trend Combo",
        "indicators": ["ema", "macd", "supertrend"],
        "default_params": {
            "ema_fast": 9, "ema_slow": 21,
            "macd_fast": 12, "macd_slow": 26, "macd_signal": 9,
            "atr_period": 14, "sl_atr_mult": 1.5, "tp_atr_mult": 3.0,
        },
        "description": "EMA 多空排列 + MACD 动量同向才出信号，顺势跟踪，适合单边行情。",
    },
    "range_combo": {
        "name": "震荡组合", "name_en": "Range / Mean-Reversion Combo",
        "indicators": ["bollinger", "rsi"],
        "default_params": {
            "bollinger_period": 20, "bollinger_std": 2.0, "rsi_period": 14,
            "rsi_oversold": 30, "rsi_overbought": 70,
            "atr_period": 14, "sl_atr_mult": 1.5, "tp_atr_mult": 2.0,
        },
        "description": "价格触布林带外轨 + RSI 超买/超卖反向回归均值，适合震荡行情。",
    },
    "breakout_combo": {
        "name": "突破组合", "name_en": "Breakout Combo",
        "indicators": ["donchian", "atr", "vwap"],
        "default_params": {
            "donchian_period": 20, "atr_period": 14,
            "sl_atr_mult": 1.5, "tp_atr_mult": 3.0,
        },
        "description": "收盘突破唐奇安通道触发，ATR 定止损止盈，适合波动放大后的趋势启动。",
    },
    "smc_combo": {
        "name": "SMC组合", "name_en": "SMC Combo",
        "indicators": ["ichimoku", "supertrend", "ema"],
        "default_params": {
            "tenkan_period": 9, "kijun_period": 26, "senkou_period": 52,
            "supertrend_period": 10, "supertrend_multiplier": 3.0,
            "atr_period": 14, "sl_atr_mult": 1.5, "tp_atr_mult": 3.0,
        },
        "description": "价格在云层上方/下方 + 超级趋势同向的结构型组合，过滤逆势信号。",
    },
}

COMBO_ALIASES: Dict[str, str] = {
    "trend": "trend_combo", "trend_combo": "trend_combo", "趋势": "trend_combo",
    "趋势组合": "trend_combo",
    "range": "range_combo", "range_combo": "range_combo",
    "oscillator": "range_combo", "oscillator_combo": "range_combo",
    "reversion": "range_combo", "mean_reversion": "range_combo",
    "震荡": "range_combo", "震荡组合": "range_combo",
    "breakout": "breakout_combo", "breakout_combo": "breakout_combo",
    "突破": "breakout_combo", "突破组合": "breakout_combo",
    "smc": "smc_combo", "smc_combo": "smc_combo", "SMC组合": "smc_combo",
}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _clean_float(value: Any) -> Optional[float]:
    """float -> JSON-safe float (NaN/inf -> None)."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def _json_safe(obj: Any) -> Any:
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        return _clean_float(obj)
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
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


def _time_pair(value: Any) -> Tuple[Optional[int], Optional[str]]:
    """Return (unix_seconds, iso_string) for any time-ish value."""
    if value is None:
        return None, None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        ts = _clean_float(value)
        if ts is None:
            return None, None
        # Heuristic: values that look like row indices / small ints are
        # kept as-is (synthetic data); real epochs convert cleanly.
        try:
            iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            iso = None
        return int(ts), iso
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return int(dt.timestamp()), dt.isoformat()
    text = str(value).strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp()), dt.isoformat()
    except ValueError:
        return None, text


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


def _coerce_df(df: Any):
    """Coerce DataFrame / list-of-dicts / routes-style payload to the
    contract OHLC DataFrame (time, open, high, low, close, volume)."""
    import pandas as pd

    if isinstance(df, pd.DataFrame):
        out = df.copy()
    elif isinstance(df, dict):
        routes = _try_import("app.api.routes") or _try_import("backend.app.api.routes")
        bars_to_df = getattr(routes, "bars_to_df", None) if routes else None
        if bars_to_df is not None:
            return bars_to_df(df)
        rows = df.get("bars") or df.get("data") or df.get("ohlc")
        if rows is None:
            raise ValueError("payload dict must include 'bars' (list of OHLC rows)")
        out = pd.DataFrame(rows)
    elif isinstance(df, (list, tuple)):
        out = pd.DataFrame(list(df))
    else:
        raise TypeError("df must be a DataFrame, a list of rows, or a payload dict")

    out.columns = [str(c).strip().lower() for c in out.columns]
    required = ["open", "high", "low", "close"]
    missing = [c for c in required if c not in out.columns]
    if missing:
        raise ValueError("bars missing required columns: %s" % ", ".join(missing))
    if "time" not in out.columns:
        out.insert(0, "time", range(len(out)))
    if "volume" not in out.columns:
        out["volume"] = 0
    for col in ("open", "high", "low", "close", "volume"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
    if len(out) < 2:
        raise ValueError("need at least 2 valid bars")
    return out[["time", "open", "high", "low", "close", "volume"]]


def _canonical_indicator(name: Any) -> Optional[str]:
    if name is None:
        return None
    key = str(name).strip().lower()
    if key in INDICATOR_META:
        return key
    return INDICATOR_ALIASES.get(key) or INDICATOR_ALIASES.get(str(name).strip())


def _canonical_combo(key: Any) -> Optional[str]:
    if key is None:
        return None
    text = str(key).strip()
    if text in COMBO_META:
        return text
    low = text.lower()
    if low in COMBO_META:
        return low
    alias = COMBO_ALIASES.get(low) or COMBO_ALIASES.get(text)
    if alias:
        return alias
    registry = _combos_registry() or {}
    return low if low in registry else None


def _merged_params(meta: Dict[str, Any], params: Optional[dict]) -> Dict[str, Any]:
    merged = dict(meta.get("default_params") or {})
    if params:
        merged.update(params)
    return merged


# ---------------------------------------------------------------------------
# Metadata handlers (frontend indicator menu)
# ---------------------------------------------------------------------------

def _library_meta() -> Optional[Dict[str, Dict[str, Any]]]:
    """Indicator metadata exposed by the library module, if any."""
    lib = _load_library()
    if lib is None:
        return None
    for attr in ("INDICATORS", "INDICATOR_META", "INDICATOR_REGISTRY", "REGISTRY"):
        reg = getattr(lib, attr, None)
        if isinstance(reg, dict) and reg:
            out: Dict[str, Dict[str, Any]] = {}
            for key, entry in reg.items():
                canon = _canonical_indicator(key) or str(key)
                if isinstance(entry, dict):
                    out[canon] = entry
                else:  # callable-only registry entry
                    out[canon] = {"default_params": {}, "outputs": ["value"]}
            return out
    fn = getattr(lib, "list_indicators", None)
    if callable(fn):
        try:
            rows = fn()
        except Exception:
            return None
        if isinstance(rows, list):
            out = {}
            for row in rows:
                if isinstance(row, dict) and row.get("key"):
                    out[str(row["key"])] = row
            return out or None
    return None


def _meta_entry(key: str, entry: Dict[str, Any]) -> Dict[str, Any]:
    base = INDICATOR_META.get(key, {})
    merged = dict(base)
    merged.update({k: v for k, v in entry.items() if v is not None})
    return _json_safe({
        "key": key,
        "name": merged.get("name") or merged.get("name_cn") or base.get("name", key),
        "name_en": merged.get("name_en") or base.get("name_en", key),
        "type": merged.get("type") or base.get("type", "overlay"),
        "default_params": merged.get("default_params") or {},
        "outputs": merged.get("outputs") or base.get("outputs", ["value"]),
        "description": merged.get("description", ""),
    })


def list_indicators(payload: Optional[dict] = None) -> Dict[str, Any]:
    """Metadata for every indicator the frontend menu can offer."""
    lib_meta = _library_meta()
    keys = list(INDICATOR_META.keys())
    if lib_meta:
        for key in lib_meta:
            if key not in keys:
                keys.append(key)
    indicators = []
    for key in keys:
        entry = (lib_meta or {}).get(key, {})
        indicators.append(_meta_entry(key, entry if isinstance(entry, dict) else {}))
    return {
        "ok": True,
        "source": "library" if lib_meta else "builtin",
        "count": len(indicators),
        "indicators": indicators,
    }


def _combos_registry() -> Optional[Dict[str, Any]]:
    mod = _load_combos_module()
    if mod is None:
        return None
    for attr in ("COMBOS", "COMBO_REGISTRY", "COMBO_PRESETS", "PRESETS", "REGISTRY"):
        reg = getattr(mod, attr, None)
        if isinstance(reg, dict) and reg:
            return reg
    fn = getattr(mod, "list_combos", None)
    if callable(fn):
        try:
            rows = fn()
        except Exception:
            return None
        if isinstance(rows, list):
            out = {}
            for row in rows:
                if isinstance(row, dict) and row.get("key"):
                    out[str(row["key"])] = row
            return out or None
    return None


def _combo_meta_entry(key: str, entry: Dict[str, Any]) -> Dict[str, Any]:
    base = COMBO_META.get(key, {})
    merged = dict(base)
    merged.update({k: v for k, v in entry.items() if v is not None})
    indicators = merged.get("indicators") or merged.get("uses") or base.get("indicators", [])
    return _json_safe({
        "key": key,
        "name": merged.get("name") or merged.get("name_cn") or base.get("name", key),
        "name_en": merged.get("name_en") or base.get("name_en", key),
        "type": "combo",
        "indicators": list(indicators),
        "default_params": merged.get("default_params") or {},
        "description": merged.get("description", ""),
    })


def list_combos(payload: Optional[dict] = None) -> Dict[str, Any]:
    """Metadata for every indicator-combo preset (frontend menu)."""
    reg = _combos_registry()
    keys = list(COMBO_META.keys())
    entries: Dict[str, Any] = {}
    if reg:
        for key, entry in reg.items():
            canon = _canonical_combo(key) or str(key)
            entries[canon] = entry if isinstance(entry, dict) else {}
            if canon not in keys:
                keys.append(canon)
    combos = [_combo_meta_entry(key, entries.get(key, {})) for key in keys]
    return {
        "ok": True,
        "source": "combos" if reg else "builtin",
        "count": len(combos),
        "combos": combos,
    }


# ---------------------------------------------------------------------------
# Local fallback indicator calculations (used ONLY when the library
# module is absent — the library is the source of truth when present).
# Each returns a DataFrame aligned with df, carrying the output columns.
# ---------------------------------------------------------------------------

def _fb_ema(df, period=20, **_kw):
    import pandas as pd

    return pd.DataFrame({"value": df["close"].ewm(span=int(period), adjust=False).mean()})


def _fb_sma(df, period=20, **_kw):
    import pandas as pd

    return pd.DataFrame({"value": df["close"].rolling(int(period)).mean()})


def _fb_rsi(df, period=14, **_kw):
    import pandas as pd

    delta = df["close"].diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1.0 / int(period), adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / int(period), adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-12)
    return pd.DataFrame({"value": 100.0 - 100.0 / (1.0 + rs)})


def _fb_atr(df, period=14, **_kw):
    import pandas as pd

    prev_close = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)
    return pd.DataFrame({"value": tr.ewm(alpha=1.0 / int(period), adjust=False).mean()})


def _fb_macd(df, fast_period=12, slow_period=26, signal_period=9, **kw):
    import pandas as pd

    fast = int(kw.get("fast", fast_period))
    slow = int(kw.get("slow", slow_period))
    signal_n = int(kw.get("signal", signal_period))
    ema_fast = df["close"].ewm(span=fast, adjust=False).mean()
    ema_slow = df["close"].ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal_n, adjust=False).mean()
    return pd.DataFrame({
        "macd": macd_line, "signal": signal_line, "hist": macd_line - signal_line,
    })


def _fb_bollinger(df, period=20, std=2.0, **kw):
    import pandas as pd

    n = int(period)
    mult = float(kw.get("num_std", std))
    mid = df["close"].rolling(n).mean()
    sd = df["close"].rolling(n).std()
    return pd.DataFrame({
        "upper": mid + mult * sd, "middle": mid, "lower": mid - mult * sd,
    })


def _fb_vwap(df, **_kw):
    import pandas as pd

    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    vol = df["volume"].astype(float)
    if float(vol.sum()) <= 0:
        return pd.DataFrame({"value": typical})
    cum_vol = vol.cumsum().replace(0, 1e-12)
    return pd.DataFrame({"value": (typical * vol).cumsum() / cum_vol})


def _fb_donchian(df, period=20, **_kw):
    import pandas as pd

    n = int(period)
    upper = df["high"].rolling(n).max()
    lower = df["low"].rolling(n).min()
    return pd.DataFrame({"upper": upper, "middle": (upper + lower) / 2.0, "lower": lower})


def _fb_supertrend(df, period=10, multiplier=3.0, **_kw):
    import numpy as np
    import pandas as pd

    atr = _fb_atr(df, period=int(period))["value"]
    hl2 = (df["high"] + df["low"]) / 2.0
    upper = hl2 + float(multiplier) * atr
    lower = hl2 - float(multiplier) * atr
    value = pd.Series(np.nan, index=df.index, dtype=float)
    direction = pd.Series(0, index=df.index, dtype=int)
    trend = 1
    for i in range(len(df)):
        if i == 0 or pd.isna(atr.iloc[i]):
            continue
        close = float(df["close"].iloc[i])
        prev = float(value.iloc[i - 1]) if not pd.isna(value.iloc[i - 1]) else float(lower.iloc[i])
        if trend == 1:
            cur = max(float(lower.iloc[i]), prev) if close >= prev else float(lower.iloc[i])
            if close < cur:
                trend = -1
                cur = float(upper.iloc[i])
        else:
            cur = min(float(upper.iloc[i]), prev) if close <= prev else float(upper.iloc[i])
            if close > cur:
                trend = 1
                cur = float(lower.iloc[i])
        value.iloc[i] = cur
        direction.iloc[i] = trend
    return pd.DataFrame({"value": value, "direction": direction})


def _fb_ichimoku(df, tenkan_period=9, kijun_period=26, senkou_period=52, **_kw):
    import pandas as pd

    def _mid(n):
        return (df["high"].rolling(int(n)).max() + df["low"].rolling(int(n)).min()) / 2.0

    tenkan = _mid(tenkan_period)
    kijun = _mid(kijun_period)
    senkou_a = ((tenkan + kijun) / 2.0).shift(int(kijun_period))
    senkou_b = _mid(senkou_period).shift(int(kijun_period))
    chikou = df["close"].shift(-int(kijun_period))
    return pd.DataFrame({
        "tenkan": tenkan, "kijun": kijun,
        "senkou_a": senkou_a, "senkou_b": senkou_b, "chikou": chikou,
    })


_FALLBACK_FUNCS: Dict[str, Callable] = {
    "ema": _fb_ema, "sma": _fb_sma, "rsi": _fb_rsi, "atr": _fb_atr,
    "macd": _fb_macd, "bollinger": _fb_bollinger, "vwap": _fb_vwap,
    "donchian": _fb_donchian, "supertrend": _fb_supertrend,
    "ichimoku": _fb_ichimoku,
}


# ---------------------------------------------------------------------------
# Indicator computation adapter (library first, local fallback second)
# ---------------------------------------------------------------------------

def _compute_indicator_df(df, key: str, params: Dict[str, Any]):
    """Return a DataFrame of indicator output columns aligned with df."""
    import pandas as pd

    lib = _load_library()
    if lib is not None:
        # Preferred: a single dispatcher entrypoint.
        for name in ("compute_indicator", "calculate_indicator", "compute",
                     "calculate", "indicator", "get_indicator"):
            fn = getattr(lib, name, None)
            if callable(fn):
                for args, kwargs in (
                    ((key, df), params),
                    ((df, key), params),
                    ((key, df, params), {}),
                ):
                    try:
                        result = _call_with_kwargs(fn, *args, **kwargs) \
                            if kwargs else fn(*args)
                    except TypeError:
                        continue
                    except Exception:
                        break
                    return _result_to_frame(result, df)
        # Otherwise: a per-indicator function.
        for fname in _LIBRARY_FUNCS.get(key, (key,)):
            fn = getattr(lib, fname, None)
            if callable(fn):
                result = _call_with_kwargs(fn, df=df, **params) \
                    if _accepts_kw(fn, "df") else _call_with_kwargs(fn, **params)
                return _result_to_frame(result, df)
    fallback = _FALLBACK_FUNCS.get(key)
    if fallback is None:
        raise KeyError("indicator %s unavailable (library missing, no fallback)" % key)
    return fallback(df, **params)


def _accepts_kw(fn: Callable, name: str) -> bool:
    import inspect

    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return True
    return name in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _result_to_frame(result: Any, df):
    """Normalise a library result (Series/DataFrame/dict) to a DataFrame
    whose columns are the indicator's output fields."""
    import pandas as pd

    if result is None:
        raise ValueError("indicator returned no data")
    if isinstance(result, pd.DataFrame):
        frame = result.copy()
    elif isinstance(result, pd.Series):
        frame = result.to_frame(name="value")
    elif isinstance(result, dict):
        frame = pd.DataFrame({str(k): v for k, v in result.items()})
    elif isinstance(result, (list, tuple)):
        frame = pd.DataFrame({"value": list(result)})
    else:
        frame = pd.DataFrame({"value": result})
    # Drop a duplicated time column from the result; df's time wins.
    frame = frame[[c for c in frame.columns if str(c).lower() != "time"]]
    frame = frame.reset_index(drop=True)
    if len(frame) != len(df):
        frame = frame.reindex(range(len(df)))
    frame.columns = [str(c).lower() for c in frame.columns]
    return frame


def indicator_series(df: Any, name: Any, params: Optional[dict] = None) -> List[Dict[str, Any]]:
    """One indicator as JSON-able chart points.

    Returns ``[{time, time_iso, value, ...}]`` — single-line indicators
    carry ``value``; multi-line ones carry their own fields (e.g.
    ``upper``/``middle``/``lower``). Warm-up rows where the indicator is
    not yet defined are skipped. Raises KeyError/ValueError on bad input
    (the payload handler converts those to ``{"ok": False, ...}``).
    """
    key = _canonical_indicator(name)
    if key is None:
        raise KeyError("unknown indicator: %s" % name)
    meta = INDICATOR_META.get(key, {})
    merged = _merged_params(meta, params)
    frame_in = _coerce_df(df)
    out_frame = _compute_indicator_df(frame_in, key, merged)

    points: List[Dict[str, Any]] = []
    for i in range(len(frame_in)):
        row: Dict[str, Any] = {}
        for col in out_frame.columns:
            val = _clean_float(out_frame.iloc[i][col])
            if val is not None:
                row[col] = val
        if not row:
            continue  # warm-up bar: indicator undefined
        unix, iso = _time_pair(frame_in.iloc[i]["time"])
        point: Dict[str, Any] = {"time": unix, "time_iso": iso}
        point.update(row)
        points.append(point)
    return points


# ---------------------------------------------------------------------------
# Combo signals adapter (combos module first, local fallback second)
# ---------------------------------------------------------------------------

def _signals_frame_to_rows(frame, df) -> List[Dict[str, Any]]:
    import pandas as pd

    if frame is None:
        return []
    if isinstance(frame, dict):
        rows_in = frame.get("signals") or frame.get("trades") or []
        out = []
        for r in rows_in:
            if not isinstance(r, dict):
                continue
            unix, iso = _time_pair(r.get("time"))
            out.append({
                "time": unix, "time_iso": iso,
                "signal": int(r.get("signal", 0) or 0),
                "sl_price": _clean_float(r.get("sl_price", r.get("sl"))),
                "tp_price": _clean_float(r.get("tp_price", r.get("tp"))),
            })
        return [r for r in out if r["signal"] != 0]
    if isinstance(frame, (list, tuple)):
        return _signals_frame_to_rows({"signals": list(frame)}, df)
    if not isinstance(frame, pd.DataFrame):
        return []
    cols = {str(c).lower(): c for c in frame.columns}
    if "signal" not in cols:
        return []
    out = []
    work = frame.reset_index(drop=True)
    for i in range(len(work)):
        sig = work.iloc[i][cols["signal"]]
        try:
            sig_int = int(sig) if sig == sig else 0  # NaN -> 0
        except (TypeError, ValueError):
            sig_int = 0
        if sig_int == 0:
            continue
        if "time" in cols:
            tval = work.iloc[i][cols["time"]]
        elif df is not None and i < len(df):
            tval = df.iloc[i]["time"]
        else:
            tval = i
        unix, iso = _time_pair(tval)
        sl = work.iloc[i][cols["sl_price"]] if "sl_price" in cols else (
            work.iloc[i][cols["sl"]] if "sl" in cols else None)
        tp = work.iloc[i][cols["tp_price"]] if "tp_price" in cols else (
            work.iloc[i][cols["tp"]] if "tp" in cols else None)
        out.append({
            "time": unix, "time_iso": iso, "signal": sig_int,
            "sl_price": _clean_float(sl), "tp_price": _clean_float(tp),
        })
    return out


def _combo_via_module(mod, df, key: str, params: Dict[str, Any]):
    """Try the combos module's own signal entrypoints. None = not usable."""
    for name in ("combo_signals", "generate_combo_signals", "generate_signals",
                 "compute_signals", "signals", "run_combo", "compute"):
        fn = getattr(mod, name, None)
        if callable(fn):
            for args in ((df, key, params), (key, df, params), (df, key), (key, df)):
                try:
                    result = fn(*args)
                except TypeError:
                    continue
                except Exception:
                    return None
                rows = _signals_frame_to_rows(result, df)
                if rows or result is not None:
                    return rows
            return None
    reg = _combos_registry()
    if reg:
        for reg_key, entry in reg.items():
            if (_canonical_combo(reg_key) or str(reg_key)) != key:
                continue
            if not isinstance(entry, dict):
                continue
            fn = entry.get("fn") or entry.get("func") or entry.get("callable") \
                or entry.get("signal_fn") or entry.get("signal")
            if callable(fn):
                if _accepts_kw(fn, "params"):
                    result = fn(df, params=params)
                else:
                    result = _call_with_kwargs(fn, df=df, **params)
                return _signals_frame_to_rows(result, df)
            cls = entry.get("cls") or entry.get("class")
            if cls is not None:
                for kwargs in ({"params": params}, {"params": params, "symbol": DEFAULT_SYMBOL}, {}):
                    try:
                        obj = cls(**kwargs)
                        break
                    except TypeError:
                        obj = None
                if obj is not None:
                    gen = getattr(obj, "generate_signals", None)
                    if callable(gen):
                        return _signals_frame_to_rows(gen(df), df)
            return None
    return None


def _fallback_combo_signals(df, key: str, params: Dict[str, Any]):
    """Local combo logic built on the fallback indicators (ATR SL/TP)."""
    import pandas as pd

    close = df["close"]
    atr = _fb_atr(df, period=int(params.get("atr_period", 14)))["value"]
    sl_mult = float(params.get("sl_atr_mult", 1.5))
    tp_mult = float(params.get("tp_atr_mult", 3.0))
    signal = pd.Series(0, index=df.index, dtype=int)

    if key == "trend_combo":
        fast = _fb_ema(df, period=int(params.get("ema_fast", 9)))["value"]
        slow = _fb_ema(df, period=int(params.get("ema_slow", 21)))["value"]
        macd = _fb_macd(df, fast_period=int(params.get("macd_fast", 12)),
                        slow_period=int(params.get("macd_slow", 26)),
                        signal_period=int(params.get("macd_signal", 9)))
        cross_up = (fast > slow) & (fast.shift(1) <= slow.shift(1))
        cross_down = (fast < slow) & (fast.shift(1) >= slow.shift(1))
        signal[cross_up & (macd["hist"] > 0)] = 1
        signal[cross_down & (macd["hist"] < 0)] = -1
    elif key == "range_combo":
        bb = _fb_bollinger(df, period=int(params.get("bollinger_period", 20)),
                           std=float(params.get("bollinger_std", 2.0)))
        rsi = _fb_rsi(df, period=int(params.get("rsi_period", 14)))["value"]
        tp_mult = float(params.get("tp_atr_mult", 2.0))
        signal[(close <= bb["lower"]) & (rsi <= float(params.get("rsi_oversold", 30)))] = 1
        signal[(close >= bb["upper"]) & (rsi >= float(params.get("rsi_overbought", 70)))] = -1
    elif key == "breakout_combo":
        dc = _fb_donchian(df, period=int(params.get("donchian_period", 20)))
        prev_upper = dc["upper"].shift(1)
        prev_lower = dc["lower"].shift(1)
        signal[close > prev_upper] = 1
        signal[close < prev_lower] = -1
    elif key == "smc_combo":
        st = _fb_supertrend(df, period=int(params.get("supertrend_period", 10)),
                            multiplier=float(params.get("supertrend_multiplier", 3.0)))
        ichi = _fb_ichimoku(df, tenkan_period=int(params.get("tenkan_period", 9)),
                            kijun_period=int(params.get("kijun_period", 26)),
                            senkou_period=int(params.get("senkou_period", 52)))
        cloud_top = pd.concat([ichi["senkou_a"], ichi["senkou_b"]], axis=1).max(axis=1)
        cloud_bottom = pd.concat([ichi["senkou_a"], ichi["senkou_b"]], axis=1).min(axis=1)
        flip_up = (st["direction"] == 1) & (st["direction"].shift(1) == -1)
        flip_down = (st["direction"] == -1) & (st["direction"].shift(1) == 1)
        signal[flip_up & (close > cloud_top)] = 1
        signal[flip_down & (close < cloud_bottom)] = -1
    else:
        raise KeyError("unknown combo: %s" % key)

    out = pd.DataFrame({
        "signal": signal,
        "sl_price": [None] * len(df),
        "tp_price": [None] * len(df),
    }, index=df.index, dtype=object)
    for i in range(len(df)):
        s = int(signal.iloc[i])
        if s == 0 or pd.isna(atr.iloc[i]):
            continue
        price = float(close.iloc[i])
        a = float(atr.iloc[i])
        if s == 1:
            out.iat[i, 1] = price - sl_mult * a
            out.iat[i, 2] = price + tp_mult * a
        else:
            out.iat[i, 1] = price + sl_mult * a
            out.iat[i, 2] = price - tp_mult * a
    return out


def combo_signals(df: Any, combo_key: Any, params: Optional[dict] = None) -> List[Dict[str, Any]]:
    """Signals for one combo preset: rows where signal != 0 only.

    Returns ``[{time, time_iso, signal, sl_price, tp_price}]`` — exactly
    what the chart needs to draw buy/sell arrows and SL/TP lines, and the
    same signal frame the auto-trader/backtest consume. Raises
    KeyError/ValueError on bad input.
    """
    key = _canonical_combo(combo_key)
    if key is None:
        raise KeyError("unknown combo: %s" % combo_key)
    meta = COMBO_META.get(key, {})
    reg = _combos_registry()
    reg_entry = {}
    if reg:
        for reg_key, entry in reg.items():
            if (_canonical_combo(reg_key) or str(reg_key)) == key and isinstance(entry, dict):
                reg_entry = entry
                break
    merged = dict(meta.get("default_params") or {})
    merged.update(reg_entry.get("default_params") or {})
    if params:
        merged.update(params)

    frame_in = _coerce_df(df)
    mod = _load_combos_module()
    if mod is not None:
        rows = _combo_via_module(mod, frame_in, key, merged)
        if rows is not None:
            return rows
    frame = _fallback_combo_signals(frame_in, key, merged)
    return _signals_frame_to_rows(frame, frame_in)


# ---------------------------------------------------------------------------
# Payload handlers (HTTP-shaped wrappers around the plain handlers)
# ---------------------------------------------------------------------------

def indicator_series_handler(payload: Optional[dict] = None) -> Dict[str, Any]:
    payload = dict(payload or {})
    name = payload.get("indicator") or payload.get("name") or payload.get("key")
    if not name:
        return {"ok": False, "error": "payload must include 'indicator' (indicator key)"}
    key = _canonical_indicator(name)
    if key is None:
        return {"ok": False, "error": "unknown indicator: %s" % name}
    try:
        df = _coerce_df(payload)
        points = indicator_series(df, key, payload.get("params"))
    except (ValueError, TypeError) as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": "indicator failed: %s" % exc}
    meta = _meta_entry(key, {})
    return _json_safe({
        "ok": True,
        "indicator": key,
        "name": meta["name"],
        "type": meta["type"],
        "outputs": meta["outputs"],
        "params": _merged_params(INDICATOR_META.get(key, {}), payload.get("params")),
        "count": len(points),
        "series": points,
    })


def combo_signals_handler(payload: Optional[dict] = None) -> Dict[str, Any]:
    payload = dict(payload or {})
    combo = payload.get("combo") or payload.get("combo_key") or payload.get("key")
    if not combo:
        return {"ok": False, "error": "payload must include 'combo' (combo key)"}
    key = _canonical_combo(combo)
    if key is None:
        return {"ok": False, "error": "unknown combo: %s" % combo}
    try:
        df = _coerce_df(payload)
        rows = combo_signals(df, key, payload.get("params"))
    except (ValueError, TypeError) as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": "combo failed: %s" % exc}
    meta = _combo_meta_entry(key, {})
    return _json_safe({
        "ok": True,
        "combo": key,
        "name": meta["name"],
        "indicators": meta["indicators"],
        "count": len(rows),
        "signals": rows,
    })


# ---------------------------------------------------------------------------
# Aliases
# ---------------------------------------------------------------------------

list_indicators_route = list_indicators
list_combos_route = list_combos
indicator_series_route = indicator_series_handler
combo_signals_route = combo_signals_handler


# ---------------------------------------------------------------------------
# Framework-free dispatch
# ---------------------------------------------------------------------------

HANDLERS = {
    ("GET", "/indicators"): list_indicators,
    ("GET", "/indicators/list"): list_indicators,
    ("GET", "/indicators/combos"): list_combos,
    ("GET", "/combos"): list_combos,
    ("POST", "/indicators/series"): indicator_series_handler,
    ("POST", "/indicators/combo-signals"): combo_signals_handler,
    ("POST", "/combos/signals"): combo_signals_handler,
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

    @router.get("/indicators")
    def _api_list_indicators():
        return list_indicators()

    @router.get("/indicators/combos")
    def _api_list_combos():
        return list_combos()

    @router.post("/indicators/series")
    def _api_indicator_series(payload: dict = Body(default={})):
        return indicator_series_handler(payload)

    @router.post("/indicators/combo-signals")
    def _api_combo_signals(payload: dict = Body(default={})):
        return combo_signals_handler(payload)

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
