"""实时 AI 分析服务（Package 54）。

职责：在闭合 K 线或策略信号事件时，把「行情统计 + 指标快照 + 持仓 + 账户」
组装成一段有界的紧凑文本上下文，交给 AI 供应商（见 providers.py：Codex /
Grok / Muse / 兼容端点）做结构化判断，解析成统一的 dict 返回给信号面板
与可选的 AI 确认门使用。

安全边界（铁律）：
- AI 只做分析与建议，**永远不下单**。本模块没有任何下单代码路径。
  真实订单仍然只能走 core/risk_manager.RiskManager 风控过检 +
  mt5-gateway 执行器（硬止损、手数上限、日亏损熔断），AI 门（confirm 模式）
  最多只能「拦下」一个信号，不能「放行」一个被风控拒绝的信号。
- 限流 + 缓存：同一 (symbol, timeframe, 最后一根 K 线时间) 在 TTL 内只调
  一次 AI；每小时调用次数有上限，超限返回上次结果并注明，绝不逐 tick 烧钱。
- 供应商全部不可用时返回中性的 wait/observe 结果并注明原因，绝不抛异常
  打断交易主循环。

只用标准库 + pandas。
"""

from __future__ import annotations

import json
import math
import re
import inspect
import threading
import time
from copy import deepcopy
from functools import wraps
from collections import deque
from typing import Any, Callable, Optional

from .providers import redact_secrets

try:  # pandas 是后端既有依赖；缺失时 build_context 退化为无统计模式
    import pandas as pd
except Exception:  # pragma: no cover
    pd = None  # type: ignore

__all__ = [
    "ANALYST_PROMPT",
    "Analyst",
    "build_context",
    "ai_gate",
    "parse_analysis",
    "load_providers",
]


# ---------------------------------------------------------------------------
# 提示词：要求 AI 严格输出 JSON，不许夹带解释文字
# ---------------------------------------------------------------------------

ANALYST_PROMPT = """你是一名黄金/外汇量化交易的风险分析师，只做行情研判，不下单、不承诺收益。
根据下面给出的行情统计、指标读数、当前持仓与账户状态，判断当前市场状态。

【输出要求】只输出一个 JSON 对象，不要输出任何其他文字、不要用 markdown 代码块包裹。
JSON 字段固定如下：
{
  "trend": "up" | "down" | "range",
  "confidence": 0.0 到 1.0 的数字,
  "verdict": "long" | "short" | "wait",
  "risks": ["风险点1", "风险点2"],
  "suggestion": "open_paper" | "observe" | "avoid",
  "reason": "一句话中文理由（不超过60字）"
}
字段说明：
- trend：当前趋势方向（上涨 up / 下跌 down / 震荡 range）。
- confidence：你对该判断的置信度，数据互相矛盾时必须给低分。
- verdict：方向倾向（做多 long / 做空 short / 观望 wait）。
- risks：当前最值得警惕的风险（如点差过大、临近数据公布、逆势、波动异常），没有则给空数组。
- suggestion：open_paper=可按信号在模拟盘执行；observe=只观察不执行；avoid=明确回避。
- 若指标互相打架、点差异常或处于亚盘低流动性时段，优先给 wait + observe，不要硬凑方向。
"""


# ---------------------------------------------------------------------------
# 供应商加载（providers.py 由 Package 53 提供；此处全程 import-guard）
# ---------------------------------------------------------------------------

def load_providers() -> list:
    """尽力从同包 providers.py 拿到供应商实例列表；拿不到就返回空列表。

    兼容 providers.py 的多种可能形态：
    - 工厂函数：get_providers() / build_providers() / default_providers() /
      create_providers() / list_providers()
    - 集合变量：PROVIDERS / AVAILABLE_PROVIDERS / DEFAULT_PROVIDERS
      （list 或 dict，dict 时取 values）
    - 供应商类：CodexProvider / GrokProvider / ClaudeProvider /
      CompatProvider / OpenAICompatProvider（无参可构造时才实例化）
    """
    module = None
    try:
        from . import providers as module  # 包内相对导入（正常路径）
    except Exception:
        module = None
    if module is None:
        try:
            from app.ai import providers as module  # type: ignore
        except Exception:
            module = None
    if module is None:
        # 最后兜底：按文件路径直接加载同目录的 providers.py
        try:
            import importlib.util
            import pathlib

            path = pathlib.Path(__file__).with_name("providers.py")
            if path.exists():
                spec = importlib.util.spec_from_file_location(
                    "goldquant_ai_providers", str(path)
                )
                if spec and spec.loader:
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)  # type: ignore[union-attr]
        except Exception:
            module = None
    if module is None:
        return []

    for factory_name in (
        "providers_from_env",
        "get_providers",
        "build_providers",
        "default_providers",
        "create_providers",
        "list_providers",
    ):
        factory = getattr(module, factory_name, None)
        if callable(factory):
            try:
                result = factory()
            except Exception:
                continue
            providers = _coerce_provider_list(result)
            if providers:
                return providers

    for var_name in ("PROVIDERS", "AVAILABLE_PROVIDERS", "DEFAULT_PROVIDERS"):
        value = getattr(module, var_name, None)
        providers = _coerce_provider_list(value)
        if providers:
            return providers

    providers = []
    for cls_name in (
        "CodexProvider",
        "GrokProvider",
        "ClaudeProvider",
        "CompatProvider",
        "OpenAICompatProvider",
    ):
        cls = getattr(module, cls_name, None)
        if isinstance(cls, type):
            try:
                providers.append(cls())
            except Exception:
                continue
    return providers


def _coerce_provider_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, dict):
        return [v for v in value.values() if v is not None]
    if isinstance(value, (list, tuple)):
        return [v for v in value if v is not None]
    return [value]


def _provider_name(provider: Any) -> str:
    for attr in ("name", "provider_name", "key", "id", "label"):
        value = getattr(provider, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return type(provider).__name__


def _provider_available(provider: Any) -> bool:
    """供应商自报不可用（未配 key 等）时跳过；没有自报则默认可用。"""
    for attr in ("available", "enabled", "is_available", "configured"):
        value = getattr(provider, attr, None)
        if value is None:
            continue
        try:
            return bool(value() if callable(value) else value)
        except Exception:
            return False
    return True


_PROVIDER_METHODS = ("analyze", "chat", "complete", "generate", "ask", "run", "query")


def _call_provider(provider: Any, full_prompt: str, system_prompt: str,
                   timeout_s: Optional[float] = None) -> Any:
    """以鸭子类型调用供应商：依次尝试常见方法名与参数形态。"""
    method: Optional[Callable] = None
    for name in _PROVIDER_METHODS:
        candidate = getattr(provider, name, None)
        if callable(candidate):
            method = candidate
            break
    if method is None and callable(provider):
        method = provider  # type: ignore[assignment]
    if method is None:
        raise TypeError(f"供应商 {_provider_name(provider)} 没有可调用的分析方法")

    attempts = (
        ((full_prompt,), {}),
        ((), {"prompt": full_prompt}),
        ((full_prompt, system_prompt), {}),
        ((), {"context": full_prompt, "system": system_prompt}),
    )
    signature = inspect.signature(method)
    for args, kwargs in attempts:
        if timeout_s is not None and "timeout_s" in signature.parameters:
            kwargs["timeout_s"] = timeout_s
        try:
            signature.bind(*args, **kwargs)
        except TypeError:
            continue
        # An internal TypeError is a failed request, never a reason to bill again.
        return redact_secrets(method(*args, **kwargs))
    raise TypeError("供应商调用签名不兼容")


def _provider_text(raw: Any) -> str:
    """把供应商的各种返回形态统一成文本。"""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        for key in ("text", "content", "response", "output", "message", "result"):
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                return value
        return json.dumps(raw, ensure_ascii=False)
    for attr in ("text", "content", "response", "output"):
        value = getattr(raw, attr, None)
        if isinstance(value, str) and value.strip():
            return value
    return str(raw)


# ---------------------------------------------------------------------------
# JSON 解析与结果规范化
# ---------------------------------------------------------------------------

def _extract_json_block(text: str) -> Optional[dict]:
    """从文本里抠出第一个完整的 {...} JSON 对象（容忍代码围栏与前后废话）。"""
    if not text:
        return None
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escape = False
        for idx in range(start, len(text)):
            ch = text[idx]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidate = text[start : idx + 1]
                    try:
                        parsed = json.loads(candidate)
                    except Exception:
                        break
                    return parsed if isinstance(parsed, dict) else None
        start = text.find("{", start + 1)
    return None


_TRENDS = {"up", "down", "range"}
_VERDICTS = {"long", "short", "wait"}
_SUGGESTIONS = {"open_paper", "observe", "avoid"}


def parse_analysis(raw: Any) -> Optional[dict]:
    """Validate a complete JSON verdict; malformed or incomplete output abstains."""
    if isinstance(raw, dict) and ("verdict" in raw or "trend" in raw):
        data = raw
    else:
        try:
            def unique_object(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError("duplicate JSON field")
                    result[key] = value
                return result
            data = json.loads(_provider_text(raw), object_pairs_hook=unique_object)
        except (ValueError, TypeError):
            return None
    required = {"trend", "confidence", "verdict", "risks", "suggestion", "reason"}
    if not isinstance(data, dict) or not required.issubset(data):
        return None

    trend = str(data.get("trend", "range")).strip().lower()
    trend = {"bullish": "up", "bearish": "down", "long": "up", "short": "down",
             "uptrend": "up", "downtrend": "down", "sideways": "range"}.get(trend, trend)
    if trend not in _TRENDS:
        return None
    verdict = str(data.get("verdict", "wait")).strip().lower()
    if verdict not in _VERDICTS:
        return None
    suggestion = str(data.get("suggestion", "observe")).strip().lower()
    if suggestion not in _SUGGESTIONS:
        return None
    confidence = data["confidence"]
    if (isinstance(confidence, bool) or not isinstance(confidence, (int, float))
            or not math.isfinite(confidence) or not 0 <= confidence <= 1):
        return None
    risks = data["risks"]
    if not isinstance(risks, list) or not all(isinstance(r, str) for r in risks):
        return None
    if not isinstance(data["reason"], str):
        return None
    risks = [r[:300] for r in risks[:8]]
    reason = data["reason"].strip()[:200]

    return redact_secrets({
        "trend": trend,
        "confidence": round(confidence, 3),
        "verdict": verdict,
        "risks": risks,
        "suggestion": suggestion,
        "reason": reason,
    })


def _neutral_result(note: str) -> dict:
    """AI 不可用 / 被限流且无历史结果时的中性结果：观望 + 观察。"""
    return {
        "trend": "range",
        "confidence": 0.0,
        "verdict": "wait",
        "risks": [note],
        "suggestion": "observe",
        "reason": note,
    }


# ---------------------------------------------------------------------------
# 上下文组装：只给统计与最新读数，不倾倒全量历史
# ---------------------------------------------------------------------------

def _fmt(value: Any, digits: int = 2) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if math.isnan(number) or math.isinf(number):
        return "n/a"
    return f"{number:.{digits}f}"


def _session_label(hour_utc: int) -> str:
    if 0 <= hour_utc < 7:
        return "亚盘（低流动性）"
    if 7 <= hour_utc < 12:
        return "伦敦盘"
    if 12 <= hour_utc < 17:
        return "伦敦/纽约重叠"
    if 17 <= hour_utc < 21:
        return "纽约盘"
    return "纽约尾盘"


def _last_bar_time(df: Any) -> str:
    """取 DataFrame 最后一根 K 线的时间字符串（time 列或时间索引）。"""
    try:
        if df is None or len(df) == 0:
            return ""
        if "time" in getattr(df, "columns", []):
            return str(df["time"].iloc[-1])
        return str(df.index[-1])
    except Exception:
        return ""


def _df_stats(df: Any, max_bars: int) -> dict:
    """从 bars DataFrame 算紧凑统计：斜率、涨跌幅、区间、ATR 估算、最近收盘。"""
    stats: dict = {"bars_used": 0}
    if df is None or pd is None:
        return stats
    try:
        frame = df.tail(max_bars) if len(df) > max_bars else df
        closes = frame["close"].astype(float)
        highs = frame["high"].astype(float)
        lows = frame["low"].astype(float)
        n = len(frame)
        stats["bars_used"] = int(n)
        if n == 0:
            return stats
        stats["last_close"] = float(closes.iloc[-1])
        stats["window_high"] = float(highs.max())
        stats["window_low"] = float(lows.min())
        first_close = float(closes.iloc[0])
        if first_close:
            stats["change_pct"] = (stats["last_close"] - first_close) / first_close * 100.0
        if n >= 3:
            xs = list(range(n))
            ys = [float(v) for v in closes]
            mean_x = sum(xs) / n
            mean_y = sum(ys) / n
            num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
            den = sum((x - mean_x) ** 2 for x in xs)
            stats["slope_per_bar"] = num / den if den else 0.0
            trs = []
            prev_close = None
            for high, low, close in zip(highs, lows, closes):
                if prev_close is None:
                    trs.append(float(high) - float(low))
                else:
                    trs.append(max(
                        float(high) - float(low),
                        abs(float(high) - prev_close),
                        abs(float(low) - prev_close),
                    ))
                prev_close = float(close)
            stats["atr_est"] = sum(trs[-14:]) / len(trs[-14:]) if trs else 0.0
        stats["recent_closes"] = [round(float(v), 2) for v in closes.tail(10)]
        stats["last_time"] = _last_bar_time(df)
    except Exception:
        pass
    return stats


def _flatten_snapshot(snapshot: Any, prefix: str = "") -> list:
    """把指标快照 dict 压成「名=值」短行；嵌套 dict 只下钻一层，列表取最后一值。"""
    lines: list = []
    if not isinstance(snapshot, dict):
        return lines
    for key, value in snapshot.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            lines.extend(_flatten_snapshot(value, prefix=f"{name}."))
        elif isinstance(value, (list, tuple)):
            if value:
                lines.append(f"{name}={_fmt(value[-1], 3)}")
        elif isinstance(value, (int, float)):
            lines.append(f"{name}={_fmt(value, 3)}")
        elif value is not None:
            lines.append(f"{name}={value}")
    return lines


def build_context(
    symbol: str,
    df: Any = None,
    indicators_snapshot: Optional[dict] = None,
    positions: Optional[list] = None,
    account: Optional[dict] = None,
    timeframe: str = "M5",
    spread: Optional[float] = None,
    session: Optional[str] = None,
    max_bars: int = 60,
) -> str:
    """组装给 AI 的紧凑文本上下文（有界：只含统计与最新读数，不含全量历史）。

    - df：bars DataFrame（time, open, high, low, close, volume），只取尾部
      max_bars 根算统计，并附最近 10 根收盘价。
    - indicators_snapshot：指标最新读数 dict（如 {"rsi": 58.2, "macd": {...}}），
      由调用方从指标库算好传入，本函数只做格式化。
    - positions / account：当前持仓列表与账户 dict，只取关键字段。
    """
    lines: list = [f"品种: {symbol}  周期: {timeframe}"]

    stats = _df_stats(df, max_bars)
    if stats.get("bars_used"):
        lines.append(
            "行情统计（最近 {n} 根）: 收盘 {close}，区间高 {high} / 低 {low}，"
            "区间涨跌 {chg}%，趋势斜率 {slope}/根，ATR估算 {atr}".format(
                n=stats["bars_used"],
                close=_fmt(stats.get("last_close")),
                high=_fmt(stats.get("window_high")),
                low=_fmt(stats.get("window_low")),
                chg=_fmt(stats.get("change_pct"), 3),
                slope=_fmt(stats.get("slope_per_bar"), 3),
                atr=_fmt(stats.get("atr_est"), 2),
            )
        )
        if stats.get("recent_closes"):
            lines.append("最近10根收盘: " + ", ".join(str(v) for v in stats["recent_closes"]))
        if stats.get("last_time"):
            lines.append(f"最新K线时间: {stats['last_time']}")

    session_text = session
    if not session_text and stats.get("last_time"):
        match = re.search(r"(\d{1,2}):\d{2}", str(stats["last_time"]))
        if match:
            session_text = _session_label(int(match.group(1)))
    if session_text:
        lines.append(f"时段: {session_text}")

    if spread is not None:
        lines.append(f"当前点差: {_fmt(spread, 1)} 点")
    elif isinstance(account, dict) and account.get("spread") is not None:
        lines.append(f"当前点差: {_fmt(account.get('spread'), 1)} 点")

    indicator_lines = _flatten_snapshot(indicators_snapshot or {})
    if indicator_lines:
        lines.append("指标最新读数: " + "，".join(indicator_lines[:24]))

    open_positions = positions or []
    if open_positions:
        parts = []
        for pos in open_positions[:10]:
            if not isinstance(pos, dict):
                continue
            side = pos.get("type", pos.get("direction", pos.get("action", "?")))
            parts.append(
                "#{ticket} {side} {lot}手 @ {price} 浮盈 {pnl}".format(
                    ticket=pos.get("ticket", "?"),
                    side=side,
                    lot=_fmt(pos.get("volume", pos.get("lot", 0)), 2),
                    price=_fmt(pos.get("price_open", pos.get("entry_price", 0))),
                    pnl=_fmt(pos.get("profit", pos.get("pnl", 0))),
                )
            )
        lines.append(f"当前持仓 {len(open_positions)} 单: " + "；".join(parts))
    else:
        lines.append("当前持仓: 无")

    if isinstance(account, dict) and account:
        acc_parts = []
        for label, key in (
            ("净值", "equity"),
            ("余额", "balance"),
            ("可用保证金", "margin_free"),
            ("今日盈亏", "today_pnl"),
        ):
            if account.get(key) is not None:
                acc_parts.append(f"{label} {_fmt(account.get(key))}")
        if acc_parts:
            lines.append("账户: " + "，".join(acc_parts))

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# AI 确认门
# ---------------------------------------------------------------------------

def _signal_direction(signal: Any) -> Optional[str]:
    """把信号 dict 的方向字段统一成 long / short；认不出来返回 None。"""
    if not isinstance(signal, dict):
        signal = {"direction": signal}
    for key in ("direction", "verdict", "side", "action", "type"):
        value = signal.get(key)
        if value is None:
            continue
        if isinstance(value, (int, float)):
            if value > 0:
                return "long"
            if value < 0:
                return "short"
            continue
        text = str(value).strip().lower()
        if text in ("long", "buy", "多", "做多", "1"):
            return "long"
        if text in ("short", "sell", "空", "做空", "-1"):
            return "short"
    value = signal.get("signal")
    if isinstance(value, (int, float)):
        if value > 0:
            return "long"
        if value < 0:
            return "short"
    return None


def ai_gate(signal: dict, analysis: Optional[dict], mode: str = "off") -> tuple:
    """AI 门：返回 (allowed: bool, reason: str)。

    - mode="off" / "advisory"：永不拦截（advisory 只把分析展示给人看）。
    - mode="confirm"：仅在以下情况拦截——
        1) analysis.suggestion == "avoid"；
        2) analysis.verdict 与信号方向明确相反（多 vs 空）。
      verdict="wait" 本身不算「相反」，不单独拦截（按规格字面执行）。
    - analysis 缺失/为空：confirm 模式下也不拦截（AI 挂了不能把系统堵死），
      但 reason 会注明未经 AI 确认。是否执行最终仍由风控 RiskManager 决定，
      本门只有否决权、没有放行权。
    """
    mode = str(mode or "off").strip().lower()
    if mode != "confirm":
        return True, f"AI门模式={mode}，不拦截"
    if not isinstance(analysis, dict) or not analysis:
        return True, "AI门=confirm，但暂无分析结果，不拦截（请注意未经AI确认）"
    if analysis.get("suggestion") == "avoid":
        return False, f"AI建议回避(avoid)：{analysis.get('reason', '')}".strip()
    direction = _signal_direction(signal)
    verdict = analysis.get("verdict")
    if direction and verdict in ("long", "short") and verdict != direction:
        return False, (
            f"AI判断方向({verdict})与信号方向({direction})相反："
            f"{analysis.get('reason', '')}"
        ).strip()
    return True, "AI门=confirm 通过"


# ---------------------------------------------------------------------------
# Analyst 主类
# ---------------------------------------------------------------------------

def _serialized(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapped

class Analyst:
    """实时 AI 分析服务。

    用法：
        analyst = Analyst()                       # 自动加载 providers.py
        result = analyst.analyze("XAUUSD", df, indicators_snapshot=snap,
                                 positions=pos, account=acc, timeframe="M5")
        result = analyst.analyze_on_signal(signal, df, ...)
        allowed, why = analyst.ai_gate(signal, result, mode="advisory")

    result 在 parse_analysis 的规范化字段之外，还带 meta：
    {provider, latency_ms, cached, note, ts, symbol, timeframe}。
    """

    def __init__(
        self,
        providers: Optional[list] = None,
        ttl_seconds: float = 300.0,
        max_calls_per_hour: int = 12,
        context_bars: int = 60,
        clock: Optional[Callable[[], float]] = None,
    ):
        # providers=None 表示「用时再从 providers.py 加载」，便于注入假供应商测试
        self._providers_arg = providers
        self._providers_cache: Optional[list] = None
        self.ttl_seconds = float(ttl_seconds)
        self.max_calls_per_hour = int(max_calls_per_hour)
        self.context_bars = int(context_bars)
        self._clock = clock or time.time
        self._cache: dict = {}  # key -> (cached_at, result_dict)
        self._call_times: deque = deque()  # 真实调用 AI 的时间戳（滑动 1 小时）
        self._last_result: Optional[dict] = None
        self.last_latency_ms: Optional[float] = None
        self._lock = threading.RLock()

    # -- 供应商 ------------------------------------------------------------
    def _providers(self) -> list:
        if self._providers_arg is not None:
            return list(self._providers_arg)
        if self._providers_cache is None:
            self._providers_cache = load_providers()
        return list(self._providers_cache)

    def provider_status(self) -> list:
        """各供应商的名称与可用状态（给状态接口/面板用）。"""
        status = []
        for provider in self._providers():
            status.append({
                "name": _provider_name(provider),
                "available": _provider_available(provider),
            })
        return status

    # -- 缓存 / 限流 ---------------------------------------------------------
    def _cache_get(self, key: tuple) -> Optional[dict]:
        entry = self._cache.get(key)
        if entry is None:
            return None
        cached_at, result = entry
        if self._clock() - cached_at < self.ttl_seconds:
            return deepcopy(result)
        self._cache.pop(key, None)
        return None

    def _rate_limited(self) -> bool:
        now = self._clock()
        while self._call_times and now - self._call_times[0] >= 3600.0:
            self._call_times.popleft()
        return len(self._call_times) >= self.max_calls_per_hour

    # -- 主入口 --------------------------------------------------------------
    @_serialized
    def analyze(
        self,
        symbol: str,
        df: Any = None,
        indicators_snapshot: Optional[dict] = None,
        positions: Optional[list] = None,
        account: Optional[dict] = None,
        timeframe: str = "M5",
        spread: Optional[float] = None,
        session: Optional[str] = None,
        force: bool = False,
        extra_context: str = "",
        cache_suffix: str = "",
    ) -> dict:
        """对当前行情做一次 AI 分析（带缓存与限流）。永不抛异常。"""
        last_bar = _last_bar_time(df)
        cache_key = (symbol, timeframe, last_bar, cache_suffix)
        if not force:
            cached = self._cache_get(cache_key)
            if cached is not None:
                result = dict(cached)
                result["cached"] = True
                result["note"] = "命中缓存（TTL 内同一根K线不重复调用AI）"
                return result

        if self._rate_limited():
            previous = self._cache.get(cache_key)
            if previous is not None:
                result = deepcopy(previous[1])
                result["cached"] = True
                result["note"] = f"已达每小时调用上限({self.max_calls_per_hour})，返回上次分析结果"
                return result
            result = _neutral_result("已达每小时AI调用上限且无历史结果，先观望")
            result.update(self._meta(symbol, timeframe, provider=None, latency_ms=None))
            result["cached"] = False
            result["note"] = "限流且无历史结果"
            return result

        context = build_context(
            symbol,
            df,
            indicators_snapshot=indicators_snapshot,
            positions=positions,
            account=account,
            timeframe=timeframe,
            spread=spread,
            session=session,
            max_bars=self.context_bars,
        )
        if extra_context:
            context = context + "\n" + extra_context
        full_prompt = ANALYST_PROMPT + "\n\n【当前数据】\n" + context

        providers = [p for p in self._providers() if _provider_available(p)]
        if not providers:
            result = _neutral_result("AI供应商未配置或全部不可用，仅按规则信号运行")
            result.update(self._meta(symbol, timeframe, provider=None, latency_ms=None))
            result["cached"] = False
            result["note"] = "无可用AI供应商"
            return result

        errors: list = []
        for provider in providers:
            if self._rate_limited():
                errors.append("每小时AI调用上限已达")
                break
            name = _provider_name(provider)
            started = time.perf_counter()
            try:
                self._call_times.append(self._clock())
                raw = _call_provider(provider, full_prompt, ANALYST_PROMPT)
            except Exception:
                errors.append(f"{name}: 供应商调用失败")
                continue
            latency_ms = (time.perf_counter() - started) * 1000.0
            self.last_latency_ms = latency_ms
            parsed = parse_analysis(raw)
            if parsed is None:
                errors.append(f"{name}: 返回无法解析为规定的JSON")
                continue
            result = dict(parsed)
            result["parse_failed"] = False
            result.update(self._meta(symbol, timeframe, provider=name, latency_ms=latency_ms))
            result["cached"] = False
            result["note"] = ""
            self._cache = {k: v for k, v in self._cache.items()
                           if self._clock() - v[0] < self.ttl_seconds}
            self._cache[cache_key] = (self._clock(), deepcopy(result))
            self._last_result = deepcopy(result)
            return result

        result = _neutral_result("全部AI供应商调用失败，先观望：" + "；".join(errors)[:160])
        if any("无法解析" in e for e in errors):
            result["parse_failed"] = True
        result.update(self._meta(symbol, timeframe, provider=None, latency_ms=None))
        result["cached"] = False
        result["note"] = "供应商全部失败"
        self._cache[cache_key] = (self._clock(), deepcopy(result))
        return result

    def analyze_on_signal(
        self,
        signal: dict,
        df: Any = None,
        indicators_snapshot: Optional[dict] = None,
        positions: Optional[list] = None,
        account: Optional[dict] = None,
        timeframe: str = "M5",
        spread: Optional[float] = None,
    ) -> dict:
        """信号事件触发的分析：上下文里附上信号本身（方向/入场/SL/TP/策略/RR）。"""
        symbol = str(signal.get("symbol", "XAUUSD")) if isinstance(signal, dict) else "XAUUSD"
        direction = _signal_direction(signal) or "?"
        strat = signal.get("strategy", signal.get("name", "?")) if isinstance(signal, dict) else "?"
        parts = [f"【触发信号】方向={direction}，策略={strat}，周期={timeframe}"]
        if isinstance(signal, dict):
            for label, key in (
                ("入场", "entry_price"),
                ("止损", "sl_price"),
                ("止盈", "tp_price"),
                ("风险回报比", "rr"),
                ("置信度", "confidence"),
                ("理由", "reason"),
            ):
                value = signal.get(key)
                if value is not None:
                    parts.append(f"{label}={value}")
            if signal.get("magic") is not None:
                parts.append(f"Magic={signal.get('magic')}")
        suffix_parts = []
        if isinstance(signal, dict):
            suffix_parts = [str(signal.get(k, "")) for k in ("strategy", "time", "entry_time")]
        cache_suffix = "signal:" + direction + ":" + ":".join(suffix_parts)
        return self.analyze(
            symbol,
            df,
            indicators_snapshot=indicators_snapshot,
            positions=positions,
            account=account,
            timeframe=timeframe,
            spread=spread,
            extra_context="，".join(parts),
            cache_suffix=cache_suffix,
        )

    # -- AI 门（方法版，委托给模块级函数） -------------------------------------
    def ai_gate(self, signal: dict, analysis: Optional[dict], mode: str = "off") -> tuple:
        return ai_gate(signal, analysis, mode)

    # -- 内部 ------------------------------------------------------------------
    def _meta(
        self,
        symbol: str,
        timeframe: str,
        provider: Optional[str],
        latency_ms: Optional[float],
    ) -> dict:
        return {
            "symbol": symbol,
            "timeframe": timeframe,
            "provider": provider,
            "latency_ms": round(latency_ms, 1) if latency_ms is not None else None,
            "ts": self._clock(),
        }
