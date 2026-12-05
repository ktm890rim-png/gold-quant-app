"""AI 全自动交易闭环服务（Package 67）。

把既有模块串成一条确定性流水线（全部 import-guarded，缺失时诚实降级，
绝不伪造成功）：

    闭合 K 线 (on_closed_bar)
      (1) 最新价喂执行器自带 SL/TP 引擎（模拟盘 PaperAccount.check_sltp）
      (2) SignalEngine 标准化信号（内置注册表策略，同源计算）
      (3) 逐信号：新闻过滤 → AI 研判 (Analyst.analyze_on_signal)
          → AI 确认门 (ai_gate) → RiskManager.check_order → 执行
      (4) orchestrator.orchestrate 持仓管理（保本/分批止盈/超时/篮子）
          并把动作真正应用到执行器
      (5) 成交/熔断走 core.notify 通知；每一步决策同时写
          core.audit_log 审计与 core.trade_journal 交易日志（平仓记录）

确定性与可测性：本服务**不自起线程、不设定时器**。外部调度器/网关
runner 负责在每根 K 线闭合时调用 :meth:`AiAutoLoop.on_closed_bar`
（或 :meth:`run_once` 批量喂多个品种），喂什么数据就处理什么数据。

决策流水：每一步都追加到有界决策日志（默认保留最近 200 条），条目为
``{ts, symbol, strategy, stage, outcome, reason, ...}``，
stage ∈ signal/news/ai/gate/risk/execute/manage，
UI 可据此精确展示「这单为什么开了 / 为什么没开」。

实盘安全（铁律）：
- 执行器默认是内置模拟盘 PaperAccount。
- 网关执行器只有在**被注入**且 ``config.live_gate_open`` 为 True 时才会被
  使用；``live_gate_open`` 只能由调用方在核对了环境变量
  ``GOLDQUANT_LIVE=1`` 与 App 内总开关（见 core.config 的
  GOLDQUANT_MASTER_LIVE_ENABLED / GOLDQUANT_DRY_RUN）之后置 True。
  **本闭环自身永远不打开实盘闸门**，也不读 env 去替调用方做这个决定。
- 每笔单必过 RiskManager（硬止损、手数硬顶 0.03、日亏熔断）。
- trading_mode 为 semi 时执行被路由到 PendingQueue 等用户确认；
  manual 时只记日志不开仓（config.trading_mode_respect 控制）。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import inspect
import math
import threading
from typing import Any, Dict, List, Optional

try:  # pandas 是后端既有依赖；缺失时信号引擎本身也不可用，诚实降级
    import pandas as pd
except Exception:  # pragma: no cover
    pd = None  # type: ignore[assignment]

__all__ = [
    "AiAutoConfig",
    "AiAutoLoop",
    "create_loop",
    "STAGES",
]

STAGES = ("signal", "news", "ai", "gate", "risk", "execute", "manage")

_COUNTER_KEYS = (
    "signals", "ai_checked", "blocked_news", "blocked_ai", "blocked_risk",
    "executed", "managed_actions",
)


# ---------------------------------------------------------------------------
# Guarded sibling-module loading (same pattern as the api/* route modules:
# relative package first so shared singletons/state stay identical).
# ---------------------------------------------------------------------------

_MODULE_CACHE: Dict[str, Any] = {}


def _load_module(name: str, packages: tuple) -> Any:
    """Import ``<pkg>.<name>`` for the first pkg that works; None if all fail."""
    if name in _MODULE_CACHE:
        return _MODULE_CACHE[name]
    import importlib

    prefixes: List[str] = []
    if __package__:
        parent = __package__.rsplit(".", 1)[0]
        prefixes.append(parent)
    for prefix in ("app", "backend.app"):
        if prefix not in prefixes:
            prefixes.append(prefix)
    module = None
    for prefix in prefixes:
        for pkg in packages:
            try:
                module = importlib.import_module(f"{prefix}.{pkg}.{name}")
                break
            except Exception:
                continue
        if module is not None:
            break
    _MODULE_CACHE[name] = module
    return module


def _core(name: str) -> Any:
    return _load_module(name, ("core",))


def _analyst_module() -> Any:
    return _load_module("analyst", ("ai",))


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

@dataclass
class AiAutoConfig:
    """AI 全自动闭环配置。"""

    enabled_strategies: Optional[List[str]] = None  # None = 注册表全部内置策略
    symbols: List[str] = field(default_factory=lambda: ["XAUUSD"])
    timeframe: str = "M5"
    ai_enabled: bool = True
    ai_stage: str = "analyst"          # analyst | council
    gate_mode: str = "confirm"          # AI 确认门默认 confirm（AI 全自动口径）
    trading_mode_respect: bool = True   # 尊重 core/trading_mode 的 semi/manual
    max_orders_per_bar: int = 1         # 每根 K 线最多新开仓数（执行+入队合计）
    live_gate_open: bool = False        # 只能由调用方核对 env+总开关后置 True
    lot: Optional[float] = None         # None = 用风控配置的 default_lot
    orchestrator_configs: Any = None    # 透传给 orchestrator.orchestrate
    news_json_path: Optional[str] = None
    decision_log_size: int = 200

    def __post_init__(self) -> None:
        if self.ai_stage not in ("analyst", "council"):
            raise ValueError("ai_stage must be analyst or council")

    @classmethod
    def from_any(cls, cfg: Any) -> "AiAutoConfig":
        if cfg is None:
            return cls()
        if isinstance(cfg, cls):
            return cfg
        if isinstance(cfg, dict):
            known = set(cls.__dataclass_fields__)
            return cls(**{k: v for k, v in cfg.items() if k in known})
        raise TypeError("config must be AiAutoConfig, dict or None")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _f(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out


def _result_ok(raw: Any) -> bool:
    """Normalise an executor result of unknown shape to a boolean."""
    if isinstance(raw, dict):
        if "ok" in raw:
            return bool(raw["ok"])
        if raw.get("error"):
            return False
        retcode = raw.get("retcode")
        if retcode is not None:
            try:
                return int(retcode) in (10008, 10009, 10010, 10011)
            except (TypeError, ValueError):
                return False
        return True
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return False
    ok = getattr(raw, "ok", None)
    if ok is not None:
        return bool(ok)
    return True


def _result_reason(raw: Any, default: str = "") -> str:
    if isinstance(raw, dict):
        for key in ("error", "reason", "message", "comment"):
            value = raw.get(key)
            if value:
                return str(value)
    return default


def _call_flex(fn: Any, shapes: List[Any]) -> Any:
    """Try call shapes in order; a TypeError moves to the next shape."""
    last_exc: Optional[Exception] = None
    for shape in shapes:
        try:
            return shape()
        except TypeError as exc:
            last_exc = exc
    if last_exc is not None:
        raise last_exc
    raise TypeError("no callable shape")


# ---------------------------------------------------------------------------
# Semi-auto fallback: adapt this loop's executor to ManualTrader's
# send_order interface (used only when no shared PendingQueue exists —
# the app-wired shared queue is always preferred).
# ---------------------------------------------------------------------------

class _ManualExecutorAdapter:
    """Expose the loop executor through ManualTrader's duck-typed API."""

    def __init__(self, loop: "AiAutoLoop") -> None:
        self._loop = loop

    def send_order(self, action: Any, volume: Any, sl_price: Any = None,
                   tp_price: Any = None, magic: Any = 0) -> Any:
        loop = self._loop
        direction = 1 if str(action).strip().lower() in (
            "buy", "long", "b", "1") else -1
        ctx = loop._adapter_context or {}
        symbol = str(ctx.get("symbol") or "XAUUSD")
        price = ctx.get("price")
        if price is None:
            price = loop._last_prices.get(symbol)
        result = loop._execute_order(
            symbol=symbol, direction=direction, lot=float(volume or 0),
            sl_price=sl_price, tp_price=tp_price, price=price,
            magic=int(magic or 0), strategy="semi_approved")
        return result

    def get_positions(self) -> List[dict]:
        return self._loop._positions()

    def close_position(self, ticket: Any, price: Any = None) -> Any:
        loop = self._loop
        price = price if price is not None else loop._last_prices.get("XAUUSD")
        return loop._executor_close(ticket, price)


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------

class AiAutoLoop:
    """Closed-bar AI auto-trading loop over the existing modules.

    All collaborators are injectable (tests drive it with fakes); every
    default is built from the real modules behind import guards, and a
    missing module degrades that one stage honestly instead of faking
    success.
    """

    def __init__(self, config: Any = None, *,
                 signal_engine: Any = None,
                 strategies: Optional[Dict[str, Any]] = None,
                 analyst: Any = None,
                 council: Any = None,
                 news_filter: Any = None,
                 risk_manager: Any = None,
                 executor: Any = None,
                 audit: Any = None,
                 pending_queue: Any = None) -> None:
        self.config = AiAutoConfig.from_any(config)
        self.council = council
        self._active_council = None
        self._quality_precheck = None
        self._lock = threading.RLock()
        self._running = False
        self._decisions: deque = deque(
            maxlen=max(10, int(self.config.decision_log_size)))
        self._counters: Dict[str, int] = {k: 0 for k in _COUNTER_KEYS}
        self._counters["bars_processed"] = 0
        self._counters["sltp_closed"] = 0
        self._counters["queued_semi"] = 0
        self._last_bar_time: Optional[str] = None
        self._last_prices: Dict[str, float] = {}
        self._journal_trades: List[Dict[str, Any]] = []
        self._halt_notified = False
        self._adapter_context: Dict[str, Any] = {}

        # -- signal engine -------------------------------------------------
        self._engine_injected = signal_engine
        self._strategies_injected = strategies
        self._engines: Dict[str, Any] = {}

        # -- analyst -------------------------------------------------------
        if analyst is not None:
            self.analyst = analyst
        else:
            self.analyst = self._build_analyst()

        # -- news filter ---------------------------------------------------
        if news_filter is not None:
            self.news_filter = news_filter
        else:
            self.news_filter = self._build_news_filter()

        # -- risk manager --------------------------------------------------
        if risk_manager is not None:
            self.risk = risk_manager
        else:
            self.risk = self._build_risk_manager()

        # -- executor (paper by default) ------------------------------------
        if executor is not None:
            self.executor = executor
            self._executor_defaulted = False
        else:
            self.executor = self._build_paper_executor()
            self._executor_defaulted = True

        # -- audit -----------------------------------------------------------
        if audit is not None:
            self.audit = audit
        else:
            self.audit = self._build_audit()

        self._queue_cache = pending_queue

    # ------------------------------------------------------------------
    # Default builders (all guarded)
    # ------------------------------------------------------------------

    @staticmethod
    def _build_analyst() -> Any:
        mod = _analyst_module()
        cls = getattr(mod, "Analyst", None) if mod is not None else None
        if cls is None:
            return None
        try:
            return cls()
        except Exception:
            return None

    def _build_news_filter(self) -> Any:
        mod = _core("news_filter")
        cls = getattr(mod, "NewsFilter", None) if mod is not None else None
        if cls is None:
            return None
        try:
            if self.config.news_json_path:
                return cls(json_path=self.config.news_json_path)
            return cls()
        except Exception:
            return None

    @staticmethod
    def _build_risk_manager() -> Any:
        mod = _core("risk_manager")
        cls = getattr(mod, "RiskManager", None) if mod is not None else None
        if cls is None:
            return None
        try:
            return cls()
        except Exception:
            return None

    @staticmethod
    def _build_paper_executor() -> Any:
        mod = _core("paper_account")
        if mod is None:
            return None
        getter = getattr(mod, "get_paper_account", None)
        if callable(getter):
            try:
                return getter()
            except Exception:
                pass
        cls = getattr(mod, "PaperAccount", None)
        if cls is not None:
            try:
                return cls(state_path=":memory:")
            except Exception:
                return None
        return None

    @staticmethod
    def _build_audit() -> Any:
        mod = _core("audit_log")
        cls = getattr(mod, "AuditLog", None) if mod is not None else None
        if cls is None:
            return None
        try:
            return cls(actor="ai_auto_loop")
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Lifecycle / status
    # ------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> Dict[str, Any]:
        with self._lock:
            self._running = True
            self._audit("system", "AI 全自动闭环已启动", payload={
                "executor": self.executor_kind(),
                "gate_mode": self.config.gate_mode,
                "ai_enabled": self.config.ai_enabled,
            })
            return self.status()

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            self._running = False
            self._audit("system", "AI 全自动闭环已停止")
            return self.status()

    def configure(self, overrides: Optional[dict]) -> Dict[str, Any]:
        """Apply whitelisted config overrides (used by /auto/start)."""
        if not overrides:
            return {"applied": {}}
        cfg = self.config
        applied: Dict[str, Any] = {}
        for key, value in overrides.items():
            if key not in AiAutoConfig.__dataclass_fields__ or value is None:
                continue
            if key in ("symbols", "enabled_strategies"):
                value = [str(v) for v in value]
            elif key in ("ai_enabled", "trading_mode_respect", "live_gate_open"):
                value = bool(value)
            elif key == "max_orders_per_bar":
                value = max(0, int(value))
            elif key == "lot":
                value = float(value)
            elif key == "ai_stage" and value not in ("analyst", "council"):
                raise ValueError("ai_stage must be analyst or council")
            setattr(cfg, key, value)
            applied[key] = value
        if any(k in applied for k in ("enabled_strategies", "symbols",
                                      "timeframe")):
            self._engines = {}
        if "news_json_path" in applied and self.news_filter is not None:
            reload_fn = getattr(self.news_filter, "reload", None)
            if callable(reload_fn):
                try:
                    reload_fn(applied["news_json_path"])
                except Exception:
                    pass
        return {"applied": applied}

    def executor_kind(self) -> str:
        if self.executor is None:
            return "none"
        if type(self.executor).__name__ == "PaperAccount":
            return "paper"
        return "gateway"

    def decisions(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._decisions)
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 50
        if limit <= 0:
            return []
        return items[-limit:]

    def status(self) -> Dict[str, Any]:
        with self._lock:
            positions = self._positions()
            account = self._account_snapshot()
            return {
                "running": self._running,
                "executor": self.executor_kind(),
                "live_gate_open": bool(self.config.live_gate_open),
                "symbols": list(self.config.symbols),
                "timeframe": self.config.timeframe,
                "enabled_strategies": self.config.enabled_strategies,
                "ai_enabled": bool(self.config.ai_enabled),
                "ai_stage": self.config.ai_stage,
                "gate_mode": self.config.gate_mode,
                "trading_mode": self._current_trading_mode(),
                "ai_providers": self._provider_status(),
                "decisions_tail": self.decisions(20),
                "counters": dict(self._counters),
                "last_bar_time": self._last_bar_time,
                "open_positions": len(positions),
                "account": account,
                "risk": self._risk_status(),
                "journal_summary": self._journal_summary(),
            }

    # ------------------------------------------------------------------
    # Decision log + audit + notify (all best-effort, never raise)
    # ------------------------------------------------------------------

    def _log(self, stage: str, outcome: str, reason: str, *,
             symbol: Optional[str] = None, strategy: Optional[str] = None,
             bar_sink: Optional[List[Dict[str, Any]]] = None,
             **extra: Any) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "ts": _now_iso(),
            "symbol": symbol,
            "strategy": strategy,
            "stage": stage,
            "outcome": outcome,
            "reason": reason,
        }
        for key, value in extra.items():
            if value is not None:
                entry[key] = value
        with self._lock:
            self._decisions.append(entry)
        if bar_sink is not None:
            bar_sink.append(entry)
        self._audit_for(stage, outcome, reason, symbol=symbol,
                        strategy=strategy, entry=entry)
        return entry

    def _audit_for(self, stage: str, outcome: str, reason: str, *,
                   symbol: Optional[str], strategy: Optional[str],
                   entry: Dict[str, Any]) -> None:
        if outcome in ("executed", "applied"):
            event = "order"
        elif outcome in ("sltp_close",):
            event = "fill"
        elif outcome.startswith("blocked") or outcome in (
                "failed", "skipped_duplicate", "blocked_live_gate"):
            event = "reject"
        elif stage == "ai" and outcome == "analyzed":
            event = "ai"
        elif stage == "risk":
            event = "risk"
        elif stage in ("signal", "news", "gate", "manage"):
            event = "signal" if stage != "manage" else "order"
        else:
            event = "system"
        self._audit(event, f"[{stage}/{outcome}] {reason}", symbol=symbol,
                    payload={"stage": stage, "outcome": outcome,
                             "strategy": strategy, "entry": entry})

    def _audit(self, event_type: str, message: str, *,
               symbol: Optional[str] = None, magic: Optional[int] = None,
               payload: Optional[Dict[str, Any]] = None) -> None:
        if self.audit is None:
            return
        try:
            self.audit.log(event_type, message, symbol=symbol,
                           magic=magic, payload=payload)
        except Exception:
            pass  # auditing must never take the loop down

    def _notify(self, event_type: str, title: str, body: str,
                level: str = "info") -> None:
        mod = _core("notify")
        fn = getattr(mod, "notify", None) if mod is not None else None
        if not callable(fn):
            return
        try:
            fn(event_type, title, body, level)
        except Exception:
            pass  # notifications are best-effort by design

    # ------------------------------------------------------------------
    # Executor access (duck-typed, paper + gateway shapes)
    # ------------------------------------------------------------------

    def _positions(self) -> List[Dict[str, Any]]:
        ex = self.executor
        if ex is None:
            return []
        for attr in ("get_open_positions", "fetch_positions", "get_positions"):
            fn = getattr(ex, attr, None)
            if callable(fn):
                try:
                    positions = fn()
                except Exception:
                    positions = None
                if positions is not None:
                    return [dict(p) for p in positions]
        attr_positions = getattr(ex, "open_positions", None)
        if isinstance(attr_positions, list):
            return [dict(p) for p in attr_positions]
        return []

    def _account_snapshot(self) -> Optional[Dict[str, Any]]:
        ex = self.executor
        if ex is None:
            return None
        fn = getattr(ex, "get_account", None)
        if callable(fn):
            try:
                account = fn()
                if isinstance(account, dict):
                    return account
            except Exception:
                return None
        return None

    def _execute_order(self, *, symbol: str, direction: int, lot: float,
                       sl_price: Optional[float], tp_price: Optional[float],
                       price: Optional[float], magic: int,
                       strategy: Optional[str],
                       cost_per_trade: Optional[float] = None) -> Dict[str, Any]:
        """Send one order through the active executor; normalised result.

        Returns {ok, ticket, raw} or {ok: False, error}. The live gate
        is enforced here: a gateway executor is only used when the
        caller opened config.live_gate_open (see module docstring).
        """
        ex = self.executor
        if ex is None:
            return {"ok": False, "error": "no executor available (执行器不可用)"}
        if self.executor_kind() == "gateway" and not self.config.live_gate_open:
            return {
                "ok": False,
                "error": ("gateway executor present but live gate is closed "
                          "(live_gate_open=False): caller must verify "
                          "GOLDQUANT_LIVE=1 + app master switch first "
                          "(实盘闸门未开，拒绝经网关下单)"),
            }
        action = "buy" if direction > 0 else "sell"
        try:
            if callable(getattr(ex, "open_position", None)):
                open_position = ex.open_position
                kwargs = {"sl": sl_price, "tp": tp_price,
                          "magic": magic, "symbol": symbol}
                if cost_per_trade is not None:
                    try:
                        parameters = inspect.signature(open_position).parameters.values()
                    except (TypeError, ValueError):
                        parameters = ()
                    if any(parameter.name == "cost_per_trade" or
                           parameter.kind == inspect.Parameter.VAR_KEYWORD
                           for parameter in parameters):
                        kwargs["cost_per_trade"] = cost_per_trade
                raw = open_position(direction, lot, price, **kwargs)
            elif callable(getattr(ex, "send_market_order", None)):
                raw = ex.send_market_order(action, lot, sl_price, tp_price,
                                           magic)
            elif callable(getattr(ex, "send_order", None)):
                raw = _call_flex(ex.send_order, [
                    lambda: ex.send_order(action, lot, sl_price, tp_price,
                                          magic),
                    lambda: ex.send_order(symbol, action, lot, sl_price,
                                          tp_price),
                    lambda: ex.send_order({"symbol": symbol, "action": action,
                                           "lot": lot, "sl_price": sl_price,
                                           "tp_price": tp_price, "price": price,
                                           "magic": magic}),
                ])
            elif callable(ex):
                raw = ex(action, lot, sl_price, tp_price, magic)
            else:
                return {"ok": False,
                        "error": "executor exposes no order entry point"}
        except Exception as exc:
            return {"ok": False, "error": f"executor raised: {exc}"}
        ok = _result_ok(raw)
        out: Dict[str, Any] = {"ok": ok, "raw": raw}
        if isinstance(raw, dict):
            ticket = raw.get("ticket")
            if ticket is None and isinstance(raw.get("position"), dict):
                ticket = raw["position"].get("ticket")
            if ticket is None:
                ticket = raw.get("order") or raw.get("deal")
            out["ticket"] = ticket
            if not ok:
                out["error"] = _result_reason(raw, "executor rejected the order")
        return out

    def _executor_close(self, ticket: Any, price: Optional[float],
                        position: Optional[dict] = None) -> Dict[str, Any]:
        ex = self.executor
        if ex is None:
            return {"ok": False, "error": "no executor available"}
        fn = getattr(ex, "close_position", None) or getattr(ex, "close", None)
        if not callable(fn):
            return {"ok": False, "error": "executor exposes no close_position"}
        shapes = []
        if position is not None:
            shapes.append(lambda: fn(position))
        shapes += [
            lambda: fn(ticket, price),
            lambda: fn(ticket),
            lambda: fn(ticket=ticket),
        ]
        try:
            raw = _call_flex(fn, shapes)
        except Exception as exc:
            return {"ok": False, "error": f"close failed: {exc}"}
        ok = _result_ok(raw)
        out: Dict[str, Any] = {"ok": ok, "raw": raw}
        if isinstance(raw, dict):
            if isinstance(raw.get("trade"), dict):
                out["trade"] = raw["trade"]
            if not ok:
                out["error"] = _result_reason(raw, "executor rejected the close")
        return out

    def _executor_modify(self, ticket: Any, new_sl: Optional[float],
                         action: Dict[str, Any]) -> Dict[str, Any]:
        ex = self.executor
        if ex is None:
            return {"ok": False, "error": "no executor available"}
        try:
            fn = getattr(ex, "modify_sltp", None)
            if callable(fn):
                raw = fn(ticket, sl=new_sl)
                return {"ok": _result_ok(raw), "raw": raw}
            fn = getattr(ex, "modify_position", None)
            if callable(fn):
                raw = _call_flex(fn, [
                    lambda: fn(action),
                    lambda: fn(ticket, new_sl),
                ])
                return {"ok": _result_ok(raw), "raw": raw}
            fn = getattr(ex, "modify", None)
            if callable(fn):
                raw = _call_flex(fn, [
                    lambda: fn(ticket, new_sl),
                    lambda: fn(ticket=ticket, sl_price=new_sl),
                ])
                return {"ok": _result_ok(raw), "raw": raw}
        except Exception as exc:
            return {"ok": False, "error": f"modify failed: {exc}"}
        return {"ok": False, "error": "executor exposes no modify method"}

    # ------------------------------------------------------------------
    # Signal engine (built per symbol from the built-in registry)
    # ------------------------------------------------------------------

    def _engine_for(self, symbol: str) -> Any:
        if self._engine_injected is not None:
            return self._engine_injected
        if symbol in self._engines:
            return self._engines[symbol]
        engine = self._build_engine(symbol)
        self._engines[symbol] = engine
        return engine

    def _build_engine(self, symbol: str) -> Any:
        mod = _core("signal_engine")
        engine_cls = getattr(mod, "SignalEngine", None) if mod else None
        if engine_cls is None:
            return None
        strategies: Dict[str, Any] = {}
        if self._strategies_injected is not None:
            strategies = dict(self._strategies_injected)
        else:
            registry_mod = _load_module("registry", ("strategies",))
            create = getattr(registry_mod, "create_strategy", None) \
                if registry_mod is not None else None
            listing = getattr(registry_mod, "STRATEGIES", None) \
                if registry_mod is not None else None
            if not callable(create) or not isinstance(listing, dict):
                return None
            keys = self.config.enabled_strategies or list(listing.keys())
            for key in keys:
                if key not in listing:
                    continue
                try:
                    strategies[key] = create(key, symbol=symbol)
                except Exception:
                    continue
        if not strategies:
            return None
        try:
            return engine_cls(strategies=strategies,
                              timeframe=self.config.timeframe, symbol=symbol)
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Bar helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _bar_time(df: Any) -> Any:
        """(datetime|None, iso-string) for the last bar of df."""
        raw = None
        try:
            if "time" in df.columns:
                raw = df["time"].iloc[-1]
            elif pd is not None and isinstance(df.index, pd.DatetimeIndex):
                raw = df.index[-1]
        except Exception:
            raw = None
        if raw is None:
            return None, _now_iso()
        if pd is not None:
            try:
                ts = pd.to_datetime(raw, utc=True)
                if not pd.isna(ts):
                    return ts.to_pydatetime(), ts.isoformat()
            except Exception:
                pass
        if isinstance(raw, datetime):
            dt = raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
            return dt, dt.isoformat()
        return None, str(raw)

    @staticmethod
    def _last_close(df: Any, tick: Any) -> Optional[float]:
        if isinstance(tick, dict):
            for key in ("price", "mid", "last", "close"):
                value = _f(tick.get(key))
                if value is not None:
                    return value
            bid, ask = _f(tick.get("bid")), _f(tick.get("ask"))
            if bid is not None and ask is not None:
                return (bid + ask) / 2.0
        if isinstance(tick, (int, float)):
            return float(tick)
        try:
            return float(df["close"].iloc[-1])
        except Exception:
            return None

    def _spread_points(self, tick: Any) -> Optional[float]:
        if not isinstance(tick, dict) or self.risk is None:
            return None
        bid, ask = _f(tick.get("bid")), _f(tick.get("ask"))
        if bid is None or ask is None:
            return None
        fn = getattr(self.risk, "spread_points", None)
        if not callable(fn):
            return None
        try:
            return float(fn(bid, ask))
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Pipeline stages
    # ------------------------------------------------------------------

    def _run_sltp(self, symbol: str, price_map: Dict[str, float],
                  sink: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Stage 1: feed the latest price to the executor's SL/TP engine."""
        ex = self.executor
        fn = getattr(ex, "check_sltp", None) if ex is not None else None
        if not callable(fn):
            return []
        try:
            closed = fn(price_map) or []
        except Exception as exc:
            self._log("manage", "sltp_error", f"SL/TP 引擎执行失败：{exc}",
                      symbol=symbol, bar_sink=sink)
            return []
        for trade in closed:
            if not isinstance(trade, dict):
                continue
            self._counters["sltp_closed"] += 1
            pnl = _f(trade.get("profit", trade.get("pnl")))
            reason = (f"持仓 #{trade.get('ticket')} 被 {trade.get('close_reason', 'sltp')} "
                      f"自动平仓，盈亏 {pnl}")
            self._log("manage", "sltp_close", reason, symbol=symbol,
                      bar_sink=sink, ticket=trade.get("ticket"),
                      magic=trade.get("magic"))
            self._record_closed_trade(trade, symbol)
            self._notify("order_closed", "模拟盘自动平仓",
                         f"{symbol} ticket={trade.get('ticket')} "
                         f"reason={trade.get('close_reason')} pnl={pnl}")
        return list(closed)

    def _record_closed_trade(self, trade: Dict[str, Any], symbol: str) -> None:
        pnl = _f(trade.get("profit", trade.get("pnl")))
        if pnl is not None and self.risk is not None:
            record = getattr(self.risk, "record_trade_result", None)
            if callable(record):
                try:
                    record(pnl)
                except Exception:
                    pass
        self._journal_trades.append({
            "exit_time": trade.get("close_time") or _now_iso(),
            "pnl": pnl if pnl is not None else 0.0,
            "strategy": str(trade.get("magic", "")),
            "exit_reason": trade.get("close_reason", ""),
            "symbol": trade.get("symbol", symbol),
            "ticket": trade.get("ticket"),
            "volume": trade.get("volume"),
            "entry_price": trade.get("entry_price"),
            "exit_price": trade.get("exit_price"),
        })

    def _signals_for(self, symbol: str, df: Any,
                     bar_time_str: str) -> List[Dict[str, Any]]:
        engine = self._engine_for(symbol)
        if engine is None:
            return []
        try:
            signals = engine.generate(df, timeframe=self.config.timeframe,
                                      include_blocked=True)
        except Exception:
            return []
        out = []
        for sig in signals or []:
            if not isinstance(sig, dict):
                continue
            if str(sig.get("symbol") or symbol).upper() != symbol:
                continue
            if sig.get("created_at") is not None and \
                    str(sig.get("created_at")) != bar_time_str:
                continue  # only the just-closed bar may trigger action
            out.append(sig)
        return out

    def _provider_status(self) -> List[Dict[str, Any]]:
        if self.analyst is None:
            return []
        fn = getattr(self.analyst, "provider_status", None)
        if not callable(fn):
            return []
        try:
            return list(fn())
        except Exception:
            return []

    def _ai_available(self) -> bool:
        status = self._provider_status()
        if not status:
            return self.analyst is not None
        return any(bool(s.get("available")) for s in status
                   if isinstance(s, dict))

    def _current_trading_mode(self) -> Optional[str]:
        mod = _core("trading_mode")
        fn = getattr(mod, "get_mode", None) if mod is not None else None
        if not callable(fn):
            return None
        try:
            return str(fn())
        except Exception:
            return None

    def _pending_queue(self) -> Any:
        if self._queue_cache is not None:
            return self._queue_cache
        # Prefer the app-wired shared queue (auto_trader attachment point,
        # then the manual routes holder) so the UI sees the same entries.
        at_mod = _core("auto_trader")
        getter = getattr(at_mod, "get_pending_queue", None) \
            if at_mod is not None else None
        if callable(getter):
            try:
                queue = getter()
            except Exception:
                queue = None
            if queue is not None:
                self._queue_cache = queue
                return queue
        mr_mod = _load_module("manual_routes", ("api",))
        getter = getattr(mr_mod, "get_pending_queue", None) \
            if mr_mod is not None else None
        if callable(getter):
            try:
                queue = getter()
            except Exception:
                queue = None
            if queue is not None:
                self._queue_cache = queue
                return queue
        # Fallback: our own queue bound to a ManualTrader over this
        # loop's executor (symbol/price context is the latest bar's;
        # sl/tp/lot/direction come from the queued signal itself).
        mt_mod = _core("manual_trader")
        trader_cls = getattr(mt_mod, "ManualTrader", None) \
            if mt_mod is not None else None
        queue_cls = getattr(mt_mod, "PendingQueue", None) \
            if mt_mod is not None else None
        if trader_cls is None or queue_cls is None:
            return None
        try:
            trader = trader_cls(_ManualExecutorAdapter(self),
                                risk_manager=self.risk)
            queue = queue_cls(trader=trader)
        except Exception:
            return None
        self._queue_cache = queue
        # Attach to the shared holders (without overriding an existing
        # queue) so the manual desk UI can see/approve these entries.
        for mod, setter_name in ((at_mod, "set_pending_queue"),
                                 (mr_mod, "set_pending_queue")):
            setter = getattr(mod, setter_name, None) if mod is not None else None
            if callable(setter):
                try:
                    setter(queue)
                except Exception:
                    pass
        return queue

    # ------------------------------------------------------------------
    # Main entry: one closed bar
    # ------------------------------------------------------------------

    def _prepare_council(self, symbol, df, spread_points, sink):
        """Resolve optional council and run the bar's independent precheck."""
        self._active_council = None
        self._quality_precheck = None
        if not self.config.ai_enabled or self.config.ai_stage != "council":
            return False
        try:
            mod = _load_module("agents", ("ai",))
            council = self.council
            if council is None and mod is not None:
                council = mod.get_default_council()
            if not callable(getattr(council, "discuss", None)):
                raise ValueError("council unavailable")
            self._active_council = council
        except Exception as exc:
            self._log("ai", "unavailable", f"议会未加载，回退 analyst：{exc}",
                      symbol=symbol, bar_sink=sink)
            return False
        try:
            routes = _load_module("agent_routes", ("api",))
            extra = _load_module("agents_extra", ("ai",))
            if routes is None or extra is None:
                raise ValueError("data-quality runner unavailable")
            context = {"symbol": symbol, "timeframe": self.config.timeframe,
                       "bars": df.tail(100).to_dict(orient="records"),
                       "positions": self._positions(),
                       "account": self._account_snapshot()}
            health = {"bar_count": len(df), "spread_points": spread_points,
                      "missing_values": int(df.isna().sum().sum())}
            check = routes.data_quality_precheck(context, health, council=council)
            self._quality_precheck = check
            blocked = extra.should_abstain_council(check)
            self._log("ai", "blocked_data_quality" if blocked else "precheck",
                      "数据质检未通过：" + str(check.get("comment", "")) if blocked
                      else "数据质检：" + str(check.get("comment", "未取得结论")),
                      symbol=symbol, bar_sink=sink, precheck=check)
            return blocked
        except Exception as exc:
            self._log("ai", "precheck_unavailable",
                      f"未取得质检结论，议会继续：{exc}", symbol=symbol, bar_sink=sink)
            return False

    def on_closed_bar(self, symbol: str, df: Any, tick: Any = None) \
            -> Dict[str, Any]:
        symbol = str(symbol or "XAUUSD").upper()
        result: Dict[str, Any] = {
            "ok": True, "symbol": symbol, "timeframe": self.config.timeframe,
            "bar_time": None, "signals": 0, "executed": 0, "queued": 0,
            "managed_actions": 0, "sltp_closed": 0, "decisions": [],
        }
        with self._lock:
            if not self._running:
                result["ok"] = False
                result["skipped"] = True
                result["reason"] = ("ai auto loop is stopped "
                                    "(未启动：先 POST /auto/start)")
                return result
            if df is None or len(df) == 0:
                result["ok"] = False
                result["reason"] = "no bars supplied (未提供K线)"
                return result

            sink: List[Dict[str, Any]] = result["decisions"]
            bar_dt, bar_time_str = self._bar_time(df)
            result["bar_time"] = bar_time_str
            self._last_bar_time = bar_time_str
            self._counters["bars_processed"] += 1

            last_price = self._last_close(df, tick)
            if last_price is None:
                result["ok"] = False
                result["reason"] = "no usable price in bars/tick"
                return result
            self._last_prices[symbol] = last_price
            price_map = {symbol: last_price}
            spread_points = self._spread_points(tick)

            # (1) SL/TP engine on the executor (paper account).
            closed = self._run_sltp(symbol, price_map, sink)
            result["sltp_closed"] = len(closed)

            # Risk equity sync (daily-loss / drawdown breakers).
            self._sync_risk_equity()

            # (2) Standardized signals on the just-closed bar.
            signals = self._signals_for(symbol, df, bar_time_str)
            result["signals"] = len(signals)

            if signals and self._prepare_council(symbol, df, spread_points, sink):
                self._counters["signals"] += len(signals)
                self._counters["blocked_ai"] += len(signals)
                result["skipped"] = True
                result["reason"] = "数据质检未通过：" + str(
                    (self._quality_precheck or {}).get("comment", "data_unreliable"))
                self._log("gate", "blocked", result["reason"],
                          symbol=symbol, bar_sink=sink)
                signals = []

            open_now = self._positions()
            bar_orders = 0
            for signal in signals:
                self._counters["signals"] += 1
                consumed = self._process_signal(
                    signal, symbol=symbol, df=df, bar_dt=bar_dt,
                    tick=tick, last_price=last_price,
                    spread_points=spread_points, open_now=open_now,
                    bar_orders=bar_orders, sink=sink)
                if consumed:
                    bar_orders += 1
                    result["executed"] = self._counters["executed"]
                    result["queued"] = self._counters["queued_semi"]

            # (4) Position management via the orchestrator.
            applied = self._manage_positions(symbol, tick, last_price, sink)
            result["managed_actions"] = applied
            result["counters"] = dict(self._counters)
            return result

    # ------------------------------------------------------------------
    # Per-signal pipeline: news -> AI -> gate -> mode -> risk -> execute
    # ------------------------------------------------------------------

    def _process_signal(self, signal: Dict[str, Any], *, symbol: str,
                        df: Any, bar_dt: Optional[datetime], tick: Any,
                        last_price: float, spread_points: Optional[float],
                        open_now: List[Dict[str, Any]], bar_orders: int,
                        sink: List[Dict[str, Any]]) -> bool:
        """Run one standardized signal down the pipeline.

        Returns True when the signal consumed this bar's order slot
        (executed or queued for confirmation).
        """
        strategy = str(signal.get("strategy") or "")
        direction = int(signal.get("direction") or 0)
        magic = int(signal.get("magic") or 0)
        entry = _f(signal.get("entry_price")) or last_price
        sl_price = _f(signal.get("sl_price"))
        tp_price = _f(signal.get("tp_price"))
        lot = self._lot_for_signal(signal)
        lot_hint = self._lot_hint_for_signal(signal)

        # Engine-level block (no hard SL / dead volatility / low confidence).
        if signal.get("blocked"):
            self._log("signal", "blocked_engine",
                      f"信号引擎拦截：{signal.get('block_reason', '未知原因')}",
                      symbol=symbol, strategy=strategy, bar_sink=sink,
                      magic=magic, direction=direction)
            return False
        self._log("signal", "generated",
                  f"{strategy} 出信号：{'做多' if direction > 0 else '做空'} "
                  f"入场 {entry} SL {sl_price} TP {tp_price} "
                  f"置信度 {signal.get('confidence')}",
                  symbol=symbol, strategy=strategy, bar_sink=sink,
                  magic=magic, direction=direction)

        # Bar order-slot limit.
        if bar_orders >= max(0, int(self.config.max_orders_per_bar)):
            self._log("execute", "skipped_bar_limit",
                      f"本根K线订单额度已满（max_orders_per_bar="
                      f"{self.config.max_orders_per_bar}）",
                      symbol=symbol, strategy=strategy, bar_sink=sink,
                      magic=magic, direction=direction)
            return False

        # Magic isolation: one open position per strategy + symbol.
        for pos in open_now:
            try:
                pos_magic = int(pos.get("magic"))
            except (TypeError, ValueError):
                continue
            if pos_magic == magic and \
                    str(pos.get("symbol", symbol)).upper() == symbol:
                self._log("execute", "skipped_duplicate",
                          "该策略已有同品种持仓（Magic 隔离），跳过重复开仓",
                          symbol=symbol, strategy=strategy, bar_sink=sink,
                          magic=magic, direction=direction)
                return False

        # (3a) News filter.
        if self.news_filter is not None:
            try:
                blocked, event = self.news_filter.check(bar_dt)
            except Exception as exc:
                blocked, event = False, None
                self._log("news", "error_pass",
                          f"新闻过滤器异常，按放行处理：{exc}",
                          symbol=symbol, strategy=strategy, bar_sink=sink,
                          magic=magic)
            if blocked:
                self._counters["blocked_news"] += 1
                name = getattr(event, "name", "高影响新闻")
                self._log("news", "blocked",
                          f"新闻禁开单窗口：{name} 前后暂停开新仓",
                          symbol=symbol, strategy=strategy, bar_sink=sink,
                          magic=magic, direction=direction)
                return False
            self._log("news", "passed", "不在新闻禁开单窗口内",
                      symbol=symbol, strategy=strategy, bar_sink=sink,
                      magic=magic)
        else:
            self._log("news", "unavailable_pass",
                      "新闻过滤器未加载，不拦截（降级）",
                      symbol=symbol, strategy=strategy, bar_sink=sink,
                      magic=magic)

        # (3b) AI analysis (only when enabled and a provider is usable).
        analysis: Optional[Dict[str, Any]] = None
        council_gate = None
        if self.config.ai_enabled and self.config.ai_stage == "council" \
                and self._active_council is not None:
            try:
                transcript = self._active_council.discuss(
                    symbol, df, signal=signal, positions=open_now,
                    account=self._account_snapshot(), timeframe=self.config.timeframe,
                    indicators_snapshot={"data_quality": self._quality_precheck})
                decision = transcript.get("decision", {})
                action = decision.get("action", "skip")
                expected = {1: "execute_long", -1: "execute_short"}.get(direction)
                allowed = bool(expected and action == expected and not transcript.get("veto"))
                reason = str(decision.get("reason") or "议会未给出放行理由")
                council_gate = (allowed, f"议会 {action}：{reason}")
                self._counters["ai_checked"] += 1
                self._log("ai", "analyzed", council_gate[1], symbol=symbol,
                          strategy=strategy, bar_sink=sink, transcript=transcript,
                          precheck=self._quality_precheck)
            except Exception as exc:
                self._log("ai", "error", f"议会异常，回退 analyst：{exc}",
                          symbol=symbol, strategy=strategy, bar_sink=sink)
        if not self.config.ai_enabled:
            self._log("ai", "disabled", "AI 研判已关闭（ai_enabled=False）",
                      symbol=symbol, strategy=strategy, bar_sink=sink,
                      magic=magic)
        elif council_gate is not None:
            pass
        elif self.analyst is None:
            self._log("ai", "unavailable",
                      "AI 分析模块未加载，跳过研判（降级）",
                      symbol=symbol, strategy=strategy, bar_sink=sink,
                      magic=magic)
        elif not self._ai_available():
            self._log("ai", "unavailable",
                      "无可用 AI 供应商（未配 key），跳过研判",
                      symbol=symbol, strategy=strategy, bar_sink=sink,
                      magic=magic)
        else:
            try:
                analysis = self.analyst.analyze_on_signal(
                    signal, df, positions=open_now,
                    account=self._account_snapshot(),
                    timeframe=self.config.timeframe)
            except Exception as exc:
                analysis = None
                self._log("ai", "error", f"AI 研判异常，按无分析处理：{exc}",
                          symbol=symbol, strategy=strategy, bar_sink=sink,
                          magic=magic)
            if isinstance(analysis, dict) and analysis.get("provider"):
                self._counters["ai_checked"] += 1
                self._log("ai", "analyzed",
                          f"AI 研判：趋势 {analysis.get('trend')} 判断 "
                          f"{analysis.get('verdict')} 置信度 "
                          f"{analysis.get('confidence')} 建议 "
                          f"{analysis.get('suggestion')}（{analysis.get('provider')}）："
                          f"{analysis.get('reason', '')}",
                          symbol=symbol, strategy=strategy, bar_sink=sink,
                          magic=magic)
            elif isinstance(analysis, dict):
                self._log("ai", "unavailable",
                          f"AI 未给出真实研判：{analysis.get('note') or analysis.get('reason', '')}",
                          symbol=symbol, strategy=strategy, bar_sink=sink,
                          magic=magic)
                analysis = None

        # (3c) AI gate.
        allowed, gate_reason = council_gate if council_gate is not None \
            else self._run_gate(signal, analysis)
        if not allowed:
            self._counters["blocked_ai"] += 1
            self._log("gate", "blocked", f"AI 确认门拦截：{gate_reason}",
                      symbol=symbol, strategy=strategy, bar_sink=sink,
                      magic=magic, direction=direction)
            return False
        self._log("gate", "passed", f"AI 确认门放行：{gate_reason}",
                  symbol=symbol, strategy=strategy, bar_sink=sink,
                  magic=magic)

        # Trading mode (semi -> queue, manual -> log only).
        if self.config.trading_mode_respect:
            mode = self._current_trading_mode()
            if mode == "manual":
                self._log("execute", "skipped_manual",
                          "交易模式=manual：只提示不开仓",
                          symbol=symbol, strategy=strategy, bar_sink=sink,
                          magic=magic, direction=direction)
                return False
            if mode == "semi":
                return self._queue_semi(signal, symbol=symbol,
                                        strategy=strategy, direction=direction,
                                        lot=lot, entry=entry, sl_price=sl_price,
                                        tp_price=tp_price, magic=magic,
                                        sink=sink)

        # (3d) Risk gate.
        if self.risk is not None and callable(
                getattr(self.risk, "check_order", None)):
            open_count = len(open_now)
            open_lot = sum(_f(p.get("volume", p.get("lot"))) or 0.0
                           for p in open_now)
            ok, reason = self.risk.check_order(
                direction, lot, sl_price, entry,
                open_positions_count=open_count, open_total_lot=open_lot,
                spread_points=spread_points)
            if not ok:
                self._counters["blocked_risk"] += 1
                self._log("risk", "blocked", f"风控拒绝：{reason}",
                          symbol=symbol, strategy=strategy, bar_sink=sink,
                          magic=magic, direction=direction)
                self._maybe_notify_halt()
                return False
            self._log("risk", "passed", "风控过检",
                      symbol=symbol, strategy=strategy, bar_sink=sink,
                      magic=magic)
        else:
            # No risk manager: the hard-SL iron rule still applies.
            if sl_price is None or sl_price <= 0:
                self._counters["blocked_risk"] += 1
                self._log("risk", "blocked",
                          "无风控模块且信号缺硬止损，按铁律拒绝",
                          symbol=symbol, strategy=strategy, bar_sink=sink,
                          magic=magic, direction=direction)
                return False
            self._log("risk", "passed_degraded",
                      "风控模块未加载，仅按硬止损铁律放行（降级）",
                      symbol=symbol, strategy=strategy, bar_sink=sink,
                      magic=magic)

        # (3e) Execute.
        return self._execute_signal(symbol=symbol, strategy=strategy,
                                    direction=direction, lot=lot, entry=entry,
                                    sl_price=sl_price, tp_price=tp_price,
                                    magic=magic, open_now=open_now, sink=sink,
                                    cost_per_trade=(0.36 * (lot / 0.02)
                                                    if lot_hint is not None else None))

    def _run_gate(self, signal: Dict[str, Any],
                  analysis: Optional[Dict[str, Any]]) -> Any:
        mod = _analyst_module()
        gate_fn = getattr(mod, "ai_gate", None) if mod is not None else None
        if not callable(gate_fn) and self.analyst is not None:
            gate_fn = getattr(self.analyst, "ai_gate", None)
        if not callable(gate_fn):
            return True, "AI 门不可用，不拦截（降级）"
        try:
            return gate_fn(signal, analysis, self.config.gate_mode)
        except Exception as exc:
            return True, f"AI 门异常，按放行处理：{exc}"

    def _queue_semi(self, signal: Dict[str, Any], *, symbol: str,
                    strategy: str, direction: int, lot: float, entry: float,
                    sl_price: Optional[float], tp_price: Optional[float],
                    magic: int, sink: List[Dict[str, Any]]) -> bool:
        queue = self._pending_queue()
        if queue is None or not callable(getattr(queue, "enqueue", None)):
            self._log("execute", "skipped_no_queue",
                      "交易模式=semi 但待确认队列不可用，信号跳过",
                      symbol=symbol, strategy=strategy, bar_sink=sink,
                      magic=magic, direction=direction)
            return False
        self._adapter_context = {"symbol": symbol, "price": entry}
        payload = dict(signal)
        payload.update({
            "action": "buy" if direction > 0 else "sell",
            "lot": lot, "price": entry, "source": "ai_auto_loop",
        })
        try:
            pending_id = queue.enqueue(payload)
        except Exception as exc:
            self._log("execute", "failed", f"入队待确认失败：{exc}",
                      symbol=symbol, strategy=strategy, bar_sink=sink,
                      magic=magic, direction=direction)
            return False
        self._counters["queued_semi"] += 1
        self._log("execute", "queued_semi",
                  f"交易模式=semi：信号已入待确认队列 #{pending_id}，等用户确认",
                  symbol=symbol, strategy=strategy, bar_sink=sink,
                  magic=magic, direction=direction, pending_id=pending_id)
        return True

    def _execute_signal(self, *, symbol: str, strategy: str, direction: int,
                        lot: float, entry: float,
                        sl_price: Optional[float], tp_price: Optional[float],
                        magic: int, open_now: List[Dict[str, Any]],
                        sink: List[Dict[str, Any]],
                        cost_per_trade: Optional[float] = None) -> bool:
        result = self._execute_order(
            symbol=symbol, direction=direction, lot=lot, sl_price=sl_price,
            tp_price=tp_price, price=entry, magic=magic, strategy=strategy,
            cost_per_trade=cost_per_trade)
        if not result.get("ok"):
            outcome = "blocked_live_gate" if "live gate" in str(
                result.get("error", "")) else "failed"
            self._log("execute", outcome,
                      f"执行失败：{result.get('error', '未知原因')}",
                      symbol=symbol, strategy=strategy, bar_sink=sink,
                      magic=magic, direction=direction)
            return False
        self._counters["executed"] += 1
        ticket = result.get("ticket")
        self._log("execute", "executed",
                  f"已开仓（{self.executor_kind()}）："
                  f"{'做多' if direction > 0 else '做空'} {lot} 手 @ {entry}，"
                  f"SL {sl_price} TP {tp_price}，ticket={ticket}",
                  symbol=symbol, strategy=strategy, bar_sink=sink,
                  magic=magic, direction=direction, ticket=ticket)
        open_now.append({"magic": magic, "symbol": symbol,
                         "action": direction, "volume": lot,
                         "entry_price": entry, "sl_price": sl_price,
                         "tp_price": tp_price, "ticket": ticket})
        self._notify("order_opened", "AI 全自动开仓",
                     f"{symbol} {'做多' if direction > 0 else '做空'} {lot} 手 "
                     f"@ {entry} SL {sl_price} TP {tp_price} "
                     f"策略 {strategy} ticket {ticket}")
        return True

    # ------------------------------------------------------------------
    # Position management (orchestrator)
    # ------------------------------------------------------------------

    def _manage_positions(self, symbol: str, tick: Any, last_price: float,
                          sink: List[Dict[str, Any]]) -> int:
        mod = _core("orchestrator")
        orchestrate = getattr(mod, "orchestrate", None) if mod else None
        if not callable(orchestrate):
            return 0
        positions = self._positions()
        if not positions:
            return 0
        orch_tick: Any = tick if tick is not None else last_price
        try:
            actions = orchestrate(positions, orch_tick,
                                  self.config.orchestrator_configs) or []
        except Exception as exc:
            self._log("manage", "error", f"订单编排异常：{exc}",
                      symbol=symbol, bar_sink=sink)
            return 0
        applied = 0
        for action in actions:
            if not isinstance(action, dict):
                continue
            ok, detail = self._apply_manage_action(action, positions,
                                                   last_price)
            ticket = action.get("ticket")
            if ok:
                applied += 1
                self._counters["managed_actions"] += 1
                self._log("manage", "applied",
                          f"管仓动作 {action.get('type')} 已执行"
                          f"（ticket={ticket}）：{action.get('reason', '')}",
                          symbol=str(action.get("symbol") or symbol),
                          bar_sink=sink, ticket=ticket,
                          magic=action.get("magic"))
                trade = detail.get("trade") if isinstance(detail, dict) \
                    else None
                if isinstance(trade, dict):
                    self._record_closed_trade(trade, symbol)
                    self._notify("order_closed", "管仓平仓",
                                 f"{symbol} ticket={ticket} "
                                 f"pnl={trade.get('profit')}")
            else:
                self._log("manage", "failed",
                          f"管仓动作 {action.get('type')} 未执行"
                          f"（ticket={ticket}）：{detail}",
                          symbol=str(action.get("symbol") or symbol),
                          bar_sink=sink, ticket=ticket,
                          magic=action.get("magic"))
        return applied

    def _apply_manage_action(self, action: Dict[str, Any],
                             positions: List[Dict[str, Any]],
                             last_price: float) -> Any:
        """Apply one orchestrator action to the executor.

        Returns (ok, detail) where detail is a reason string on failure
        or the executor result dict on success.
        """
        atype = action.get("type")
        ticket = action.get("ticket")
        price = _f(action.get("price")) or last_price
        if atype == "modify_sl":
            result = self._executor_modify(ticket, _f(action.get("new_sl")),
                                           action)
            if result.get("ok"):
                return True, result
            return False, result.get("error", "modify rejected")
        if atype == "close_all":
            position = self._find_position(positions, ticket)
            result = self._executor_close(ticket, price, position)
            if result.get("ok"):
                return True, result
            return False, result.get("error", "close rejected")
        if atype == "close_partial":
            volume = _f(action.get("volume")) or 0.0
            position = self._find_position(positions, ticket)
            pos_volume = _f((position or {}).get(
                "volume", (position or {}).get("lot"))) or 0.0
            ex = self.executor
            partial = getattr(ex, "close_partial", None) \
                if ex is not None else None
            if callable(partial):
                try:
                    raw = partial(ticket, volume, price)
                except Exception as exc:
                    return False, f"partial close failed: {exc}"
                if _result_ok(raw):
                    return True, {"raw": raw}
                return False, _result_reason(raw, "partial close rejected")
            if pos_volume > 0 and volume >= pos_volume - 1e-9:
                result = self._executor_close(ticket, price, position)
                if result.get("ok"):
                    return True, result
                return False, result.get("error", "close rejected")
            return False, ("executor does not support partial close; "
                           "position left untouched (执行器不支持部分平仓)")
        return False, f"unknown orchestrator action type {atype!r}"

    @staticmethod
    def _find_position(positions: List[Dict[str, Any]], ticket: Any) \
            -> Optional[Dict[str, Any]]:
        for pos in positions:
            if str(pos.get("ticket", pos.get("id"))) == str(ticket):
                return pos
        return None

    # ------------------------------------------------------------------
    # Risk / journal helpers
    # ------------------------------------------------------------------

    def _lot(self) -> float:
        if self.config.lot is not None:
            return float(self.config.lot)
        cfg = getattr(self.risk, "config", None) if self.risk else None
        default = getattr(cfg, "default_lot", None)
        try:
            return float(default) if default else 0.01
        except (TypeError, ValueError):
            return 0.01

    @staticmethod
    def _lot_hint_for_signal(signal: Dict[str, Any]) -> Optional[float]:
        requested = _f(signal.get("requested_lot"))
        if requested is not None and math.isfinite(requested):
            return requested
        intended = _f(signal.get("intended_lot"))
        return intended if intended is not None and math.isfinite(intended) else None

    def _lot_for_signal(self, signal: Dict[str, Any]) -> float:
        """Use an optional strategy lot hint, then retain normal risk gating."""
        requested = self._lot_hint_for_signal(signal)
        if requested is None or not math.isfinite(requested):
            return self._lot()
        config = getattr(self.risk, "config", None) if self.risk else None
        upper = 0.03
        if config is not None:
            for name in ("hard_max_lot", "max_total_lot"):
                configured = _f(getattr(config, name, None))
                if configured is not None and configured > 0:
                    upper = min(upper, configured)
        if upper < 0.01:
            return 0.0
        return min(upper, max(0.01, requested))

    def _sync_risk_equity(self) -> None:
        if self.risk is None:
            return
        account = self._account_snapshot()
        if not account:
            return
        equity = _f(account.get("equity", account.get("balance")))
        if equity is None:
            return
        update = getattr(self.risk, "update_equity", None)
        if callable(update):
            try:
                update(equity)
            except Exception:
                pass

    def _maybe_notify_halt(self) -> None:
        halted = bool(getattr(self.risk, "halted", False)) if self.risk \
            else False
        if halted and not self._halt_notified:
            self._halt_notified = True
            reason = getattr(self.risk, "halt_reason", "")
            self._audit("risk", f"风控熔断：{reason}")
            self._notify("risk_halt", "风控熔断停机",
                         f"AI 全自动闭环被风控拦截：{reason}", level="warning")
        elif not halted:
            self._halt_notified = False

    def _risk_status(self) -> Optional[Dict[str, Any]]:
        if self.risk is None:
            return None
        fn = getattr(self.risk, "status", None)
        if not callable(fn):
            return None
        try:
            return fn()
        except Exception:
            return None

    def _journal_summary(self) -> Optional[Dict[str, Any]]:
        if not self._journal_trades:
            return None
        mod = _core("trade_journal")
        fn = getattr(mod, "summarize", None) if mod is not None else None
        if not callable(fn):
            return None
        try:
            summary = fn(list(self._journal_trades))
        except Exception:
            return None
        if isinstance(summary, dict):
            summary.pop("best_trade", None)
            summary.pop("worst_trade", None)
        return summary

    # ------------------------------------------------------------------
    # Batch feed
    # ------------------------------------------------------------------

    def run_once(self, df_map: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Run one closed bar per symbol: {symbol: df | (df, tick) |
        {"df": df, "tick": tick} | [bar, ...]} -> {symbol: result}."""
        out: Dict[str, Any] = {}
        for symbol, value in (df_map or {}).items():
            df, tick = value, None
            if isinstance(value, dict):
                df = value.get("df", value.get("bars_df"))
                tick = value.get("tick")
            elif isinstance(value, (tuple, list)) and len(value) == 2 \
                    and not isinstance(value, list):
                df, tick = value
            elif isinstance(value, list) and pd is not None:
                try:
                    df = pd.DataFrame(value)
                except Exception:
                    df = value
            out[str(symbol).upper()] = self.on_closed_bar(symbol, df, tick)
        return out


def create_loop(config: Any = None, **kwargs: Any) -> AiAutoLoop:
    """Factory mirroring the constructor (handy for routes/tests)."""
    return AiAutoLoop(config, **kwargs)
