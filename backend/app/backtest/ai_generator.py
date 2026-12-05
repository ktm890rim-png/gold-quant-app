"""AI strategy generator: natural language -> existing strategy + params,
plus a *text-only* strategy code generator.

SECURITY NOTE (read before touching this module):
- This module NEVER executes generated code. There is no exec(), eval(),
  compile-and-run, importlib loading, or subprocess anywhere in here, and
  there must never be. ``generate_strategy_code()`` returns a plain ``str``
  of Python source text for a human to review, save, and (only after review
  and after it passes the normal backtest / risk checks) place into the
  strategies package manually.
- The natural-language mapper only ever selects strategies that already
  exist in ``backend/app/strategies/registry.py`` and only ever sets
  parameters that already exist in that strategy's ``default_params``.
  Unknown words are ignored, never interpreted as code.
- Generated code templates follow the project safety rules: every signal
  carries a hard ATR stop-loss, lot sizing is NOT part of a strategy (the
  RiskManager enforces the 0.01 default / 0.03 hard cap), and nothing here
  places orders or imports anything from ~/workspace/mt5-trader.

Usage:
    from app.backtest.ai_generator import map_request, generate_strategy_code
    plan = map_request("我想做一个伦敦时段突破策略，带ATR移动止损")
    # plan -> {"strategy_key": "session_breakout", "params": {...},
    #          "matched_keywords": [...], "explanation": "...", ...}
    code_text = generate_strategy_code(plan["strategy_key"], plan["params"])
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

__all__ = [
    "map_request",
    "parse_intent",
    "generate_from_text",
    "generate_strategy_code",
    "describe_strategies",
    "STRATEGY_KEYWORDS",
    "FALLBACK_DEFAULTS",
]


# ---------------------------------------------------------------------------
# Fallback defaults (used only if the registry cannot be imported, e.g. when
# this module is loaded standalone). Keys mirror the registry strategy keys.
# ---------------------------------------------------------------------------
FALLBACK_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "ema_atr_trend": {
        "ema_fast": 20, "ema_slow": 50, "atr_period": 14,
        "sl_atr_mult": 2.0, "tp_atr_mult": 3.0,
        "require_trend_filter": True, "use_slope_filter": True,
    },
    "bollinger_reversion": {
        "bb_period": 20, "bb_std": 2.0, "rsi_period": 14,
        "use_rsi_filter": True, "rsi_oversold": 30.0, "rsi_overbought": 70.0,
        "atr_period": 14, "sl_atr_mult": 1.5, "tp_atr_mult": 2.0,
    },
    "orb_breakout": {
        "session_start": "08:00", "range_minutes": 30,
        "buffer_price": 0.0, "buffer_atr_mult": 0.0,
        "allow_long": True, "allow_short": True,
        "atr_period": 14, "sl_atr_mult": 1.5, "tp_atr_mult": 3.0,
    },
    "session_breakout": {
        "range_start_hour": 0, "range_end_hour": 7,
        "trade_start_hour": 7, "trade_end_hour": 22,
        "avoid_asia": True, "buffer_price": 0.10,
        "atr_period": 14, "sl_atr_mult": 1.5, "tp_atr_mult": 3.0,
    },
    "atr_trailing": {
        "atr_period": 14, "atr_multiplier": 2.0, "trail_mult": 2.0,
        "activation_atr_mult": 0.0, "min_step": 0.10,
        "use_breakeven": False, "breakeven_trigger_atr": 1.0,
    },
}

STRATEGY_NAMES_CN: Dict[str, str] = {
    "ema_atr_trend": "EMA均线趋势跟踪（ATR止损止盈）",
    "bollinger_reversion": "布林带均值回归",
    "orb_breakout": "开盘区间突破（ORB）",
    "session_breakout": "时段高低点突破（伦敦/纽约）",
    "atr_trailing": "ATR移动止损",
}

# Keyword table: strategy_key -> list of (keyword, weight). Matching is
# case-insensitive substring matching over the raw request text.
STRATEGY_KEYWORDS: Dict[str, List[tuple]] = {
    "ema_atr_trend": [
        ("ema", 3), ("均线", 3), ("趋势", 3), ("trend", 3),
        ("金叉", 2), ("死叉", 2), ("交叉", 1), ("cross", 2),
        ("moving average", 3), ("顺势", 2), ("追踪趋势", 3),
        ("快线", 1), ("慢线", 1),
    ],
    "bollinger_reversion": [
        ("布林", 3), ("bollinger", 3), ("均值回归", 3),
        ("mean reversion", 3), ("震荡", 2), ("回归", 2),
        ("超买", 2), ("超卖", 2), ("rsi", 2), ("反转", 1),
        ("抄底", 1), ("摸顶", 1), ("range", 1),
    ],
    "orb_breakout": [
        ("orb", 3), ("开盘区间", 3), ("开盘突破", 3),
        ("opening range", 3), ("开盘", 2), ("突破", 1),
        ("breakout", 1),
    ],
    "session_breakout": [
        ("时段", 3), ("伦敦", 3), ("纽约", 3), ("london", 3),
        ("new york", 3), ("session", 3), ("亚盘", 2), ("欧盘", 2),
        ("美盘", 2), ("asia", 1),
    ],
    "atr_trailing": [
        ("移动止损", 3), ("trailing", 3), ("追踪止损", 3),
        ("移动止盈", 2), ("保本", 2), ("breakeven", 2),
        ("atr", 1),
    ],
}

# Session keyword -> (range window, trade window) in UTC hours.
_SESSION_HINTS = {
    "伦敦": {"range_start_hour": 0, "range_end_hour": 7,
             "trade_start_hour": 7, "trade_end_hour": 16},
    "london": {"range_start_hour": 0, "range_end_hour": 7,
               "trade_start_hour": 7, "trade_end_hour": 16},
    "欧盘": {"range_start_hour": 0, "range_end_hour": 7,
             "trade_start_hour": 7, "trade_end_hour": 16},
    "纽约": {"range_start_hour": 7, "range_end_hour": 13,
             "trade_start_hour": 13, "trade_end_hour": 22},
    "new york": {"range_start_hour": 7, "range_end_hour": 13,
                 "trade_start_hour": 13, "trade_end_hour": 22},
    "美盘": {"range_start_hour": 7, "range_end_hour": 13,
             "trade_start_hour": 13, "trade_end_hour": 22},
    "亚盘": {"range_start_hour": 0, "range_end_hour": 9,
             "trade_start_hour": 0, "trade_end_hour": 9,
             "avoid_asia": False},
    "asia": {"range_start_hour": 0, "range_end_hour": 9,
             "trade_start_hour": 0, "trade_end_hour": 9,
             "avoid_asia": False},
}

_CONSERVATIVE_WORDS = ("保守", "稳健", "低风险", "conservative", "safe")
_AGGRESSIVE_WORDS = ("激进", "高风险", "aggressive", " aggressive")
_LONG_ONLY_WORDS = ("只做多", "只买", "做多为主", "long only", "only long")
_SHORT_ONLY_WORDS = ("只做空", "只卖", "做空为主", "short only", "only short")


def _registry_defaults() -> Dict[str, Dict[str, Any]]:
    """Best-effort live defaults from the strategy registry.

    Import is guarded: if the registry package is unavailable (standalone
    use), FALLBACK_DEFAULTS are used instead. The registry is only *read*;
    nothing from it is executed here beyond its own module import.
    """
    try:
        from app.strategies.registry import STRATEGIES  # type: ignore
        out: Dict[str, Dict[str, Any]] = {}
        for key, info in STRATEGIES.items():
            params = info.get("default_params") if isinstance(info, dict) \
                else None
            if isinstance(params, dict):
                out[str(key)] = dict(params)
        return out or dict(FALLBACK_DEFAULTS)
    except Exception:
        return {k: dict(v) for k, v in FALLBACK_DEFAULTS.items()}


def _first_number(patterns: List[str], text: str) -> Optional[float]:
    for pat in patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            try:
                return float(m.group(1))
            except (TypeError, ValueError):
                continue
    return None


def _extract_param_overrides(text: str, strategy_key: str) -> Dict[str, Any]:
    """Pull explicit numeric / directional settings out of the request."""
    low = text.lower()
    over: Dict[str, Any] = {}

    # EMA pair: "EMA 20/50", "ema20和ema50", "快线20 慢线50"
    m = re.search(r"ema\D{0,4}(\d{1,3})\D{1,4}(\d{1,3})", low)
    if m and strategy_key == "ema_atr_trend":
        fast, slow = int(m.group(1)), int(m.group(2))
        if fast < slow:
            over["ema_fast"], over["ema_slow"] = fast, slow
    fast_n = _first_number([r"快线\D{0,3}(\d{1,3})", r"fast\D{0,3}(\d{1,3})"],
                           text)
    slow_n = _first_number([r"慢线\D{0,3}(\d{1,3})", r"slow\D{0,3}(\d{1,3})"],
                           text)
    if strategy_key == "ema_atr_trend":
        if fast_n:
            over["ema_fast"] = int(fast_n)
        if slow_n:
            over["ema_slow"] = int(slow_n)

    atr_n = _first_number([r"atr\D{0,4}(\d{1,3})"], low)
    if atr_n and 2 <= atr_n <= 100:
        over["atr_period"] = int(atr_n)

    sl_mult = _first_number(
        [r"止损\D{0,6}?(\d+(?:\.\d+)?)\s*(?:倍|atr|x)", 
         r"sl\D{0,4}?(\d+(?:\.\d+)?)\s*(?:atr|x)?"], low)
    if sl_mult and 0.2 <= sl_mult <= 10:
        over["sl_atr_mult"] = float(sl_mult)
    tp_mult = _first_number(
        [r"止盈\D{0,6}?(\d+(?:\.\d+)?)\s*(?:倍|atr|x)",
         r"tp\D{0,4}?(\d+(?:\.\d+)?)\s*(?:atr|x)?"], low)
    if tp_mult and 0.2 <= tp_mult <= 20:
        over["tp_atr_mult"] = float(tp_mult)

    if strategy_key == "bollinger_reversion":
        bb = _first_number([r"布林\D{0,4}(\d{1,3})", r"bb\D{0,4}(\d{1,3})",
                            r"周期\D{0,3}(\d{1,3})"], low)
        if bb:
            over["bb_period"] = int(bb)
        std = _first_number([r"(\d+(?:\.\d+)?)\s*(?:倍标准差|标准差|sigma)",
                             r"std\D{0,3}(\d+(?:\.\d+)?)"], low)
        if std and 0.5 <= std <= 5:
            over["bb_std"] = float(std)
        rsi = _first_number([r"rsi\D{0,4}(\d{1,3})"], low)
        if rsi:
            over["rsi_period"] = int(rsi)

    if strategy_key == "orb_breakout":
        mins = _first_number([r"(\d{1,3})\s*(?:分钟|min)", 
                              r"range\D{0,4}(\d{1,3})"], low)
        if mins and 5 <= mins <= 240:
            over["range_minutes"] = int(mins)

    if strategy_key == "session_breakout":
        for word, hint in _SESSION_HINTS.items():
            if word in low:
                over.update(hint)
                break

    # Trailing / breakeven requests layer onto any strategy's params when
    # those keys exist, and force the atr_trailing component hint.
    if any(w in text or w in low for w in ("移动止损", "trailing", "追踪止损")):
        over["use_trailing"] = True
    if any(w in text for w in ("保本",)) or "breakeven" in low:
        over["use_breakeven"] = True

    # Direction restrictions where the strategy supports them.
    if any(w in text for w in _LONG_ONLY_WORDS) or \
            any(w in low for w in _LONG_ONLY_WORDS):
        over["allow_short"] = False
    if any(w in text for w in _SHORT_ONLY_WORDS) or \
            any(w in low for w in _SHORT_ONLY_WORDS):
        over["allow_long"] = False

    return over


def _risk_style_adjust(text: str, params: Dict[str, Any]) -> List[str]:
    """Conservative / aggressive wording nudges SL/TP multiples."""
    notes: List[str] = []
    low = text.lower()
    if any(w in text or w in low for w in _CONSERVATIVE_WORDS):
        if "sl_atr_mult" in params:
            params["sl_atr_mult"] = max(0.5, float(params["sl_atr_mult"]) * 0.75)
        if "tp_atr_mult" in params:
            params["tp_atr_mult"] = float(params["tp_atr_mult"]) * 1.0
        notes.append("检测到保守/稳健倾向：止损ATR倍数已收紧（×0.75）。")
    if any(w in low for w in _AGGRESSIVE_WORDS) or "激进" in text \
            or "高风险" in text:
        if "sl_atr_mult" in params:
            params["sl_atr_mult"] = float(params["sl_atr_mult"]) * 1.25
        if "tp_atr_mult" in params:
            params["tp_atr_mult"] = float(params["tp_atr_mult"]) * 1.25
        notes.append("检测到激进倾向：止损/止盈ATR倍数已放大（×1.25）；"
                     "注意风控硬上限（手数≤0.03、日亏3%熔断）不变。")
    return notes


def parse_intent(text: str) -> Dict[str, Any]:
    """Score every known strategy against the request text.

    Returns {"scores": {key: int}, "matched": {key: [keywords]},
             "best_key": str|None}.
    Pure keyword scoring — no model call, no code execution.
    """
    if not text or not str(text).strip():
        return {"scores": {}, "matched": {}, "best_key": None}
    low = str(text).lower()
    scores: Dict[str, int] = {}
    matched: Dict[str, List[str]] = {}
    for key, table in STRATEGY_KEYWORDS.items():
        score = 0
        hits: List[str] = []
        for kw, weight in table:
            if kw.lower() in low:
                score += weight
                hits.append(kw)
        if score > 0:
            scores[key] = score
            matched[key] = hits
    best_key = max(scores, key=lambda k: scores[k]) if scores else None
    return {"scores": scores, "matched": matched, "best_key": best_key}


def map_request(text: str, symbol: str = "XAUUSD") -> Dict[str, Any]:
    """Map a natural-language request to an existing strategy + params.

    Returns a plan dict:
        strategy_key   registry key (None if nothing matched)
        strategy_name  human-readable Chinese name
        symbol         passthrough (default XAUUSD)
        params         full param dict = registry defaults + extracted
                       overrides (unknown override keys are dropped unless
                       the strategy actually has that param, except the
                       explicit feature flags use_trailing / use_breakeven)
        matched_keywords  keywords that drove the choice
        scores         raw keyword scores for all matched strategies
        explanation    Chinese explanation of the mapping
        warnings       list of caveats (e.g. no match -> safest default)
    """
    defaults_map = _registry_defaults()
    intent = parse_intent(text or "")
    warnings: List[str] = []
    best_key = intent["best_key"]

    if best_key is None:
        best_key = "ema_atr_trend"
        warnings.append(
            "未识别出明确的策略关键词，已回退到最稳妥的默认策略 "
            "ema_atr_trend（EMA趋势+ATR硬止损）。请补充关键词如"
            "「布林回归」「开盘突破」「伦敦时段」以便精确匹配。")

    defaults = dict(defaults_map.get(best_key, FALLBACK_DEFAULTS[best_key]))
    overrides = _extract_param_overrides(text or "", best_key)

    params = dict(defaults)
    applied: Dict[str, Any] = {}
    for key, value in overrides.items():
        if key in params or key in ("use_trailing", "use_breakeven"):
            params[key] = value
            applied[key] = value
        else:
            warnings.append(f"参数 {key} 不属于策略 {best_key}，已忽略。")

    style_notes = _risk_style_adjust(text or "", params)
    warnings.extend(style_notes)

    if params.get("use_trailing"):
        warnings.append("请求包含移动止损：实盘由 atr_trailing 组件在 "
                        "on_tick 中执行，本策略参数已标记 use_trailing。")

    name_cn = STRATEGY_NAMES_CN.get(best_key, best_key)
    hits = intent["matched"].get(best_key, [])
    explanation = (
        f"识别为策略「{name_cn}」（registry key: {best_key}），"
        f"命中关键词：{('、'.join(hits) if hits else '无（默认回退）')}；"
        f"参数在注册表默认值基础上调整了 {len(applied)} 项："
        f"{applied if applied else '无'}。所有订单仍须带硬止损，"
        f"手数与日亏由 RiskManager 统一管控。")

    return {
        "strategy_key": best_key,
        "strategy_name": name_cn,
        "symbol": symbol or "XAUUSD",
        "params": params,
        "applied_overrides": applied,
        "matched_keywords": hits,
        "scores": intent["scores"],
        "explanation": explanation,
        "warnings": warnings,
    }


# Backwards/forwards-friendly alias.
generate_from_text = map_request


def describe_strategies() -> List[Dict[str, Any]]:
    """List the strategies this generator can map to (for UI display)."""
    defaults_map = _registry_defaults()
    return [
        {
            "strategy_key": key,
            "strategy_name": STRATEGY_NAMES_CN.get(key, key),
            "keywords": [kw for kw, _ in STRATEGY_KEYWORDS.get(key, [])],
            "default_params": defaults_map.get(key, {}),
        }
        for key in STRATEGY_KEYWORDS
    ]


# ---------------------------------------------------------------------------
# Code generation (TEXT ONLY — see the SECURITY NOTE in the module docstring)
# ---------------------------------------------------------------------------

_CODE_TEMPLATE = '''"""Auto-generated strategy draft — REVIEW BEFORE USE.

Generated by backend/app/backtest/ai_generator.py from a natural-language
request. This file is TEXT produced for human review: it was never executed
by the generator. Before enabling it anywhere:
  1. Read every line; confirm the logic matches your intent.
  2. Backtest it (backtest/engine.py) and check the metrics.
  3. Register it in strategies/registry.py with a UNIQUE magic number
     (51001+) only after the review above.
Safety rules baked in: every signal carries a hard ATR stop-loss; lot size
is decided by RiskManager (default 0.01, hard max 0.03), never here.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from app.strategies.base import BaseStrategy


class {class_name}(BaseStrategy):
    """{doc_line}"""

    name = "{strategy_key}_generated"
    description = "{description}"
    default_params = {params_repr}

    def generate_signals(self, df):
        out = self.empty_signals(df)
        if df is None or len(df) == 0:
            return out
        close = df["close"].astype(float)
        atr_s = self.atr(df, int(self.get_param("atr_period", 14)))
{signal_body}
        out["signal"] = signal.fillna(0).astype(int)
        out["sl_price"] = sl
        out["tp_price"] = tp
        return self.finalize_signals(out)
'''

_SIGNAL_BODIES: Dict[str, str] = {
    "ema_atr_trend": '''        fast = self.ema(close, int(self.get_param("ema_fast", 20)))
        slow = self.ema(close, int(self.get_param("ema_slow", 50)))
        signal = pd.Series(0, index=df.index, dtype=float)
        cross_up = (fast > slow) & (fast.shift(1) <= slow.shift(1))
        cross_dn = (fast < slow) & (fast.shift(1) >= slow.shift(1))
        signal[cross_up] = 1
        signal[cross_dn] = -1
        sl = pd.Series(np.nan, index=df.index, dtype=float)
        tp = pd.Series(np.nan, index=df.index, dtype=float)
        for idx in df.index[signal != 0]:
            s, t = self.sl_tp_from_atr(
                float(close.loc[idx]), float(atr_s.loc[idx]),
                int(signal.loc[idx]),
                float(self.get_param("sl_atr_mult", 2.0)),
                float(self.get_param("tp_atr_mult", 3.0)))
            sl.loc[idx], tp.loc[idx] = s, t''',
    "bollinger_reversion": '''        period = int(self.get_param("bb_period", 20))
        std_mult = float(self.get_param("bb_std", 2.0))
        mid = close.rolling(period, min_periods=period).mean()
        sd = close.rolling(period, min_periods=period).std()
        upper, lower = mid + std_mult * sd, mid - std_mult * sd
        signal = pd.Series(0, index=df.index, dtype=float)
        # Re-entry: close back inside the band after touching outside it.
        long_sig = (close > lower) & (close.shift(1) <= lower.shift(1))
        short_sig = (close < upper) & (close.shift(1) >= upper.shift(1))
        signal[long_sig] = 1
        signal[short_sig] = -1
        sl = pd.Series(np.nan, index=df.index, dtype=float)
        tp = pd.Series(np.nan, index=df.index, dtype=float)
        for idx in df.index[signal != 0]:
            s, _ = self.sl_tp_from_atr(
                float(close.loc[idx]), float(atr_s.loc[idx]),
                int(signal.loc[idx]),
                float(self.get_param("sl_atr_mult", 1.5)),
                float(self.get_param("tp_atr_mult", 2.0)))
            sl.loc[idx] = s
            tp.loc[idx] = float(mid.loc[idx])  # TP at the mean (middle band)''',
    "orb_breakout": '''        # Simplified ORB: break of the day-so-far opening-range high/low.
        # (The production orb_breakout strategy uses the configured session
        # start; this draft uses the first `range_minutes` worth of bars per
        # calendar day in the df time column.)
        minutes = int(self.get_param("range_minutes", 30))
        times = pd.to_datetime(df["time"], errors="coerce")
        day = times.dt.date
        bars_per_range = max(1, minutes // 5)  # assumes M5 bars
        grp = df.groupby(day)
        range_high = grp["high"].transform(
            lambda s: s.expanding().max().shift(bars_per_range))
        range_low = grp["low"].transform(
            lambda s: s.expanding().min().shift(bars_per_range))
        signal = pd.Series(0, index=df.index, dtype=float)
        signal[close > range_high] = 1
        signal[close < range_low] = -1
        sl = pd.Series(np.nan, index=df.index, dtype=float)
        tp = pd.Series(np.nan, index=df.index, dtype=float)
        for idx in df.index[signal != 0]:
            s, t = self.sl_tp_from_atr(
                float(close.loc[idx]), float(atr_s.loc[idx]),
                int(signal.loc[idx]),
                float(self.get_param("sl_atr_mult", 1.5)),
                float(self.get_param("tp_atr_mult", 3.0)))
            sl.loc[idx], tp.loc[idx] = s, t''',
    "session_breakout": '''        # Simplified session breakout: break of the pre-session range.
        start_h = int(self.get_param("range_start_hour", 0))
        end_h = int(self.get_param("range_end_hour", 7))
        in_range = self.session_mask(df, start_h, end_h)
        in_trade = self.session_mask(
            df, int(self.get_param("trade_start_hour", 7)),
            int(self.get_param("trade_end_hour", 22)))
        times = pd.to_datetime(df["time"], errors="coerce")
        day = times.dt.date
        range_high = df["high"].where(in_range).groupby(day).transform("max")
        range_low = df["low"].where(in_range).groupby(day).transform("min")
        buf = float(self.get_param("buffer_price", 0.10))
        signal = pd.Series(0, index=df.index, dtype=float)
        signal[in_trade & (close > range_high + buf)] = 1
        signal[in_trade & (close < range_low - buf)] = -1
        sl = pd.Series(np.nan, index=df.index, dtype=float)
        tp = pd.Series(np.nan, index=df.index, dtype=float)
        for idx in df.index[signal != 0]:
            s, t = self.sl_tp_from_atr(
                float(close.loc[idx]), float(atr_s.loc[idx]),
                int(signal.loc[idx]),
                float(self.get_param("sl_atr_mult", 1.5)),
                float(self.get_param("tp_atr_mult", 3.0)))
            sl.loc[idx], tp.loc[idx] = s, t''',
    "atr_trailing": '''        # ATR trailing is primarily an on_tick component; as a standalone
        # entry strategy this draft enters on EMA direction and relies on
        # the ATR trailing stop (see atr_trailing.py) to manage exits.
        fast = self.ema(close, 20)
        signal = pd.Series(0, index=df.index, dtype=float)
        signal[(close > fast) & (close.shift(1) <= fast.shift(1))] = 1
        signal[(close < fast) & (close.shift(1) >= fast.shift(1))] = -1
        sl = pd.Series(np.nan, index=df.index, dtype=float)
        tp = pd.Series(np.nan, index=df.index, dtype=float)
        mult = float(self.get_param("atr_multiplier", 2.0))
        for idx in df.index[signal != 0]:
            s, t = self.sl_tp_from_atr(
                float(close.loc[idx]), float(atr_s.loc[idx]),
                int(signal.loc[idx]), mult, mult * 2.0)
            sl.loc[idx], tp.loc[idx] = s, t''',
}


def _class_name_for(strategy_key: str) -> str:
    parts = [p for p in re.split(r"[^0-9a-zA-Z]+", strategy_key) if p]
    return "".join(p[:1].upper() + p[1:] for p in parts) + "GeneratedStrategy"


def generate_strategy_code(strategy_key: str,
                           params: Optional[dict] = None,
                           class_name: Optional[str] = None) -> str:
    """Return strategy .py source TEXT for `strategy_key`.

    SECURITY: the returned string is data. This function does not write it
    to disk, import it, compile it, exec it, or eval it — ever. Callers must
    treat it as an unreviewed draft (see the module docstring).

    Raises ValueError for an unknown strategy_key.
    """
    if strategy_key not in _SIGNAL_BODIES:
        raise ValueError(
            f"unknown strategy_key: {strategy_key!r}; "
            f"known: {sorted(_SIGNAL_BODIES)}")
    defaults_map = _registry_defaults()
    merged = dict(defaults_map.get(strategy_key,
                                   FALLBACK_DEFAULTS[strategy_key]))
    if params:
        merged.update(params)
    # Only plain literal params go into the generated source repr.
    safe_params = {k: v for k, v in merged.items()
                   if isinstance(v, (int, float, str, bool)) or v is None}
    name_cn = STRATEGY_NAMES_CN.get(strategy_key, strategy_key)
    return _CODE_TEMPLATE.format(
        class_name=class_name or _class_name_for(strategy_key),
        strategy_key=strategy_key,
        doc_line=f"Generated draft for {name_cn} ({strategy_key}).",
        description=f"AI-generated draft: {name_cn}. Review before use.",
        params_repr=repr(safe_params),
        signal_body=_SIGNAL_BODIES[strategy_key],
    )
