"""策略总管智能体（Package 75）：策略全生命周期管理。

职责：给注册表里的**每一个既有策略**记成绩单、管生命周期，只提建议
和（在模拟盘里）执行硬规则自动暂停。它**不新增任何策略**（用户冻结
令：策略库只许用户亲自给），不下单，不碰风控参数。

数据来源（全部 import 守卫，任一缺失就降级为空，绝不崩）：
- 内置模拟盘的已平仓交易（core.paper_account 单例的 get_trades()）
- 交易日志汇总（core.trade_journal.summarize 同口径的交易记录，
  由接线层通过 set_trades_provider() 注入，或 review(trades=...) 直传）
- reports/ 下的历史回测报告 report.json（只作参考成绩单，不与实盘/
  模拟盘成绩混算）
- db store（若将来出现 list_trades/get_trades 之类的读取方法则鸭子
  类型读取；当前 store 无此方法，自动跳过）

成绩单 SCORECARD（每策略一张）：
    {key, magic, name, trades, win_rate_pct, profit_factor, net_pnl,
     max_drawdown_pct, recent_trades, recent_pf, decay_flag,
     last_trade_at, backtest:{...}|None}
recent_* 取最近 recent_window 笔；decay_flag = 近期 PF 明显低于
终身 PF（recent_pf < lifetime_pf * decay_ratio 且样本足够）。

生命周期状态：active | observe | paused | retired
- 默认 active；用户手动设定（set_state，source='owner'）**永远优先**：
  管理器不覆盖、不自动变更用户设定的状态，只照常出建议。
- 硬规则（仅 context='paper' 时生效）：模拟盘最大回撤 > 8% 或
  最近 >= 20 笔的 recent_pf < 0.7 → **自动暂停**：状态落盘
  （backend/data/strategy_manager_state.json，原子写）+ 审计 + 通知，
  并通过 paused_strategies() 暴露给自动交易接线层遵守。
- 其余全部是软信号：只出建议 RECOMMENDATIONS
  {key, action: keep|promote_observe|demote_observe|pause|retire|resume,
   reason（中文，引用具体数字）, severity: info|warning|high|critical}，
  升降级、退役、恢复的最终决定权在用户。

可选 AI 点评：供应商可用时做**一次**有界调用，请 AI 对成绩单写一段
简短中文点评；AI 缺席/失败时规则输出原样保留，并注明 AI 不可用。

本模块只用标准库。
"""

from __future__ import annotations

import glob
import json
import math
import os
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

__all__ = [
    "StrategyManagerAgent",
    "StrategyManagerConfig",
    "LIFECYCLE_STATES",
    "RECOMMENDATION_ACTIONS",
    "get_manager",
    "set_trades_provider",
    "reset_manager",
]

LIFECYCLE_STATES = ("active", "observe", "paused", "retired")
RECOMMENDATION_ACTIONS = (
    "keep", "promote_observe", "demote_observe", "pause", "retire", "resume",
)

# ---------------------------------------------------------------------------
# Guarded imports — every sibling is optional at runtime.
# ---------------------------------------------------------------------------

try:  # package import (backend on sys.path as `app`)
    from ..strategies.registry import STRATEGIES as _STRATEGIES
except Exception:  # pragma: no cover - fallback import shapes
    try:
        from app.strategies.registry import STRATEGIES as _STRATEGIES  # type: ignore
    except Exception:
        _STRATEGIES = {}  # type: ignore[assignment]

try:
    from ..core.paper_account import get_paper_account as _get_paper_account
except Exception:
    try:
        from app.core.paper_account import get_paper_account as _get_paper_account  # type: ignore
    except Exception:
        _get_paper_account = None  # type: ignore[assignment]

try:
    from ..core.audit_log import AuditLog as _AuditLog
except Exception:
    try:
        from app.core.audit_log import AuditLog as _AuditLog  # type: ignore
    except Exception:
        _AuditLog = None  # type: ignore[assignment]

try:
    from ..core.notify import notify as _notify
except Exception:
    try:
        from app.core.notify import notify as _notify  # type: ignore
    except Exception:
        _notify = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

@dataclass
class StrategyManagerConfig:
    """策略总管的规则阈值（全部可调；改阈值不改铁律本身）。"""

    context: str = "paper"               # 只有 'paper' 才允许硬规则自动暂停
    reference_balance: float = 10000.0    # 回撤百分比的参考权益基数
    recent_window: int = 20               # recent_* 统计窗口（最近 N 笔）
    decay_min_recent: int = 10            # 判衰减所需的最少近期笔数
    decay_ratio: float = 0.7              # recent_pf < lifetime_pf * 该值 = 衰减
    # 硬规则（自动暂停，仅 paper）
    hard_max_drawdown_pct: float = 8.0
    hard_recent_pf: float = 0.7
    hard_min_recent_trades: int = 20
    # 软规则（只出建议）
    retire_pf_below: float = 0.8
    retire_min_trades: int = 50
    promote_pf_at_least: float = 1.3
    promote_min_trades: int = 30
    resume_recent_pf_at_least: float = 1.0
    resume_min_recent_trades: int = 10
    # AI 点评
    ai_commentary: bool = True
    ai_timeout_s: float = 60.0

    @classmethod
    def from_env(cls) -> "StrategyManagerConfig":
        cfg = cls()
        ctx = os.environ.get("GOLDQUANT_SM_CONTEXT", "").strip().lower()
        if ctx in ("paper", "live"):
            cfg.context = ctx
        return cfg


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_state_path() -> Path:
    env = os.environ.get("GOLDQUANT_SM_STATE", "").strip()
    if env:
        return Path(env)
    # backend/app/ai/strategy_manager.py -> parents[2] == backend/
    return Path(__file__).resolve().parents[2] / "data" / "strategy_manager_state.json"


def _parse_time(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)):
        try:
            parsed = datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _trade_pnl(trade: Dict[str, Any]) -> Optional[float]:
    if str(trade.get("status", "")).lower() in ("open", "pending"):
        return None
    for key in ("pnl", "profit", "net_pnl", "realized_pnl"):
        value = trade.get(key)
        if value is not None:
            try:
                pnl = float(value)
                if math.isfinite(pnl):
                    return pnl
            except (TypeError, ValueError):
                continue
    return None


def _profit_factor(pnls: List[float]) -> Optional[float]:
    gross_win = sum(p for p in pnls if p > 0)
    gross_loss = -sum(p for p in pnls if p < 0)
    if gross_loss > 0:
        return gross_win / gross_loss
    if gross_win > 0:
        return None  # 无亏损：PF 无穷大，用 None 表示「未定义（无亏损）」
    return 0.0 if pnls else None


def _max_drawdown_pct(pnls: List[float], reference_balance: float) -> float:
    equity = float(reference_balance)
    peak = equity
    max_dd = 0.0
    for pnl in pnls:
        equity += pnl
        if equity > peak:
            peak = equity
        if peak > 0:
            dd = (peak - equity) / peak * 100.0
            if dd > max_dd:
                max_dd = dd
    return max_dd


def _round(value: Optional[float], digits: int = 2) -> Optional[float]:
    if value is None:
        return None
    return round(float(value), digits)


# ---------------------------------------------------------------------------
# The manager agent
# ---------------------------------------------------------------------------

class StrategyManagerAgent:
    """策略总管：成绩单 + 生命周期建议 + （模拟盘）硬规则自动暂停。"""

    def __init__(
        self,
        config: Optional[StrategyManagerConfig] = None,
        state_path: Optional[Any] = None,
        trades_provider: Optional[Callable[[], List[Dict[str, Any]]]] = None,
        paper_account: Any = None,
        audit_log: Any = None,
        project_root: Optional[Any] = None,
    ) -> None:
        self.config = config or StrategyManagerConfig.from_env()
        self.state_path = (
            Path(state_path) if state_path is not None else _default_state_path()
        )
        self._trades_provider = trades_provider
        self._paper_account = paper_account
        self._audit = audit_log
        # backend/app/ai/x.py -> parents[3] == project root (gold-quant-app/)
        self._project_root = (
            Path(project_root) if project_root is not None
            else Path(__file__).resolve().parents[3]
        )
        self._lock = threading.RLock()
        self._state: Dict[str, Dict[str, Any]] = {}
        self._last_review: Dict[str, Any] = {}
        self._load_state()

    # ------------------------------------------------------------------
    # Registry view
    # ------------------------------------------------------------------

    def strategies(self) -> Dict[str, Dict[str, Any]]:
        """注册表快照：key -> {key, magic, name}（类对象不外泄）。"""
        out: Dict[str, Dict[str, Any]] = {}
        for key, entry in (_STRATEGIES or {}).items():
            if not isinstance(entry, dict):
                continue
            out[str(key)] = {
                "key": str(key),
                "magic": entry.get("magic"),
                "name": entry.get("name") or str(key),
            }
        return out

    # ------------------------------------------------------------------
    # Lifecycle state persistence (atomic JSON)
    # ------------------------------------------------------------------

    def _load_state(self) -> None:
        try:
            if self.state_path.exists():
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    states = data.get("strategies", data)
                    if isinstance(states, dict):
                        self._state = {
                            str(k): dict(v) for k, v in states.items()
                            if isinstance(v, dict)
                        }
        except Exception:
            self._state = {}

    def _save_state(self) -> bool:
        payload = {
            "version": 1,
            "updated_at": _utcnow(),
            "strategies": self._state,
        }
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(
                dir=str(self.state_path.parent),
                prefix=self.state_path.name + ".",
                suffix=".tmp",
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh, ensure_ascii=False, indent=2)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.state_path)
                return True
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except Exception:
            # Keep the in-memory safety decision, but never claim durability.
            return False

    def lifecycle(self, key: str) -> Dict[str, Any]:
        """某策略的生命周期记录（未设定过则为默认 active）。"""
        record = self._state.get(key)
        if record is None:
            return {
                "key": key,
                "state": "active",
                "source": "default",
                "since": None,
                "note": "默认启用（从未被调整）",
            }
        return {
            "key": key,
            "state": record.get("state", "active"),
            "source": record.get("source", "default"),
            "since": record.get("since"),
            "note": record.get("note", ""),
        }

    def set_state(self, key: str, state: str, *,
                  source: str = "owner", note: str = "") -> Dict[str, Any]:
        """设定生命周期状态。用户手动设定（source='owner'）永远优先，
        管理器之后不会自动覆盖它。"""
        registry = self.strategies()
        if key not in registry:
            return {"ok": False, "error": f"unknown strategy key: {key}",
                    "reason": f"未知策略：{key}"}
        if state not in LIFECYCLE_STATES:
            return {"ok": False,
                    "error": f"invalid state {state!r}; expected one of {LIFECYCLE_STATES}",
                    "reason": f"状态不合法：{state}，应为 {'/'.join(LIFECYCLE_STATES)}"}
        with self._lock:
            current = self.lifecycle(key)
            if source not in ("owner", "auto"):
                return {"ok": False, "error": "source must be owner or auto"}
            if source != "owner":
                if current["source"] == "owner":
                    return {"ok": False, "error": "owner state takes precedence",
                            "lifecycle": current}
                if (self.config.context != "paper" or state != "paused"
                        or current["state"] == "retired"):
                    return {"ok": False, "error": "automatic changes are paper-only pauses"}
            self._state[key] = {
                "state": state,
                "source": source,
                "since": _utcnow(),
                "note": note or ("用户手动设定" if source == "owner" else "策略总管自动设定"),
            }
            persisted = self._save_state()
            record = self.lifecycle(key)
        self._audit_event(
            "system",
            f"策略 {key} 生命周期设为 {state}（来源：{source}）",
            magic=registry[key].get("magic"),
            payload={"strategy": key, "state": state, "source": source,
                     "note": note},
        )
        if not persisted:
            return {"ok": False, "persisted": False, "lifecycle": record,
                    "error": "state changed in memory but persistence failed"}
        return {"ok": True, "persisted": True, "lifecycle": record}

    def paused_strategies(self) -> List[str]:
        """当前处于 paused 的策略 key 列表（供自动交易接线层遵守）。"""
        keys = []
        for key in self.strategies():
            if self.lifecycle(key)["state"] == "paused":
                keys.append(key)
        return sorted(keys)

    def is_paused(self, key: str) -> bool:
        return self.lifecycle(key)["state"] == "paused"

    # ------------------------------------------------------------------
    # Trade collection (all sources guarded)
    # ------------------------------------------------------------------

    def _collect_trades(self,
                        extra: Optional[List[Dict[str, Any]]] = None
                        ) -> List[Dict[str, Any]]:
        trades: List[Dict[str, Any]] = []
        seen = set()

        def _absorb(rows: Any) -> None:
            if not rows:
                return
            try:
                for row in rows:
                    if isinstance(row, dict):
                        context = row.get("context") or row.get("mode")
                        if context and str(context).lower() != self.config.context:
                            continue
                        if row.get("is_live") is True and self.config.context == "paper":
                            continue
                        trade_id = row.get("deal") or row.get("trade_id") or row.get("ticket")
                        if trade_id is not None:
                            identity = tuple(str(v) for v in (
                                row.get("account_id"), row.get("magic"), trade_id,
                                row.get("exit_time") or row.get("close_time")
                                or row.get("closed_at"),
                            ))
                            if identity in seen:
                                continue
                            seen.add(identity)
                        trades.append(dict(row))
            except TypeError:
                return

        # An explicit review sample is authoritative; never mix it with the
        # current account or count the same journal sample twice.
        if extra is not None:
            _absorb(extra)
            return trades
        if self._trades_provider is not None:
            try:
                _absorb(self._trades_provider())
            except Exception:
                pass
        # 内置模拟盘
        account = self._paper_account
        if (account is None and self.config.context == "paper"
                and _get_paper_account is not None):
            try:
                account = _get_paper_account()
            except Exception:
                account = None
        if account is not None and self.config.context == "paper":
            try:
                _absorb(account.get_trades())
            except Exception:
                pass
        # db store（当前无读交易方法 → 鸭子类型探测，读不到就跳过）
        try:
            from ..db.store import Store  # noqa: F401  (presence probe only)
        except Exception:
            Store = None  # type: ignore
        # 说明：Store 目前只有 insert_trade / recent_audit，没有已平仓
        # 交易的读取接口；这里不硬凑 SQL，接线层若有交易清单请走
        # set_trades_provider 注入。
        return trades

    def _attribute(self, trades: List[Dict[str, Any]]
                   ) -> Dict[str, List[Dict[str, Any]]]:
        """把交易按策略归组：优先 magic，其次 strategy 字段对 key/name 的匹配。"""
        registry = self.strategies()
        by_magic: Dict[Any, str] = {}
        by_label: Dict[str, str] = {}
        for key, info in registry.items():
            if info.get("magic") is not None:
                by_magic[info["magic"]] = key
                try:
                    by_magic[int(info["magic"])] = key
                except (TypeError, ValueError):
                    pass
            by_label[key.lower()] = key
            by_label[str(info.get("name", "")).lower()] = key
        grouped: Dict[str, List[Dict[str, Any]]] = {key: [] for key in registry}
        for trade in trades:
            key = None
            magic = trade.get("magic")
            if magic is not None:
                key = by_magic.get(magic)
                if key is None:
                    try:
                        key = by_magic.get(int(magic))
                    except (TypeError, ValueError):
                        key = None
            if key is None:
                label = trade.get("strategy") or trade.get("strategy_key")
                if label is not None:
                    key = by_label.get(str(label).strip().lower())
            if key is not None:
                grouped[key].append(trade)
        return grouped

    # ------------------------------------------------------------------
    # Backtest report reference stats (reports/**/report.json)
    # ------------------------------------------------------------------

    def _backtest_stats(self) -> Dict[str, Dict[str, Any]]:
        stats: Dict[str, Dict[str, Any]] = {}
        patterns = [
            str(self._project_root / "reports" / "**" / "report.json"),
            str(self._project_root / "backend" / "reports" / "**" / "report.json"),
        ]
        files: List[str] = []
        for pattern in patterns:
            files.extend(sorted(glob.glob(pattern, recursive=True)))
        for path in files:
            try:
                data = json.loads(Path(path).read_text(encoding="utf-8"))
            except Exception:
                continue
            rows = data.get("strategies") if isinstance(data, dict) else None
            if isinstance(rows, dict):
                rows = list(rows.values())
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict) or not row.get("key"):
                    continue
                metrics = row.get("metrics") or {}
                # 取生成时间最新的一份报告为准
                generated = str(data.get("generated_at") or "")
                key = str(row["key"])
                existing = stats.get(key)
                if existing and str(existing.get("generated_at") or "") > generated:
                    continue
                stats[key] = {
                    "trades": metrics.get("trades"),
                    "win_rate_pct": metrics.get("win_rate_pct"),
                    "profit_factor": metrics.get("profit_factor"),
                    "net_return_pct": metrics.get("total_return_pct"),
                    "max_drawdown_pct": metrics.get("max_drawdown_pct"),
                    "recommendation": (row.get("recommendation") or {}).get("label"),
                    "report": path,
                    "generated_at": generated or None,
                }
        return stats

    # ------------------------------------------------------------------
    # Scorecards
    # ------------------------------------------------------------------

    def scorecard(self, key: str, trades: List[Dict[str, Any]],
                  backtest: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        info = self.strategies().get(key, {"key": key, "magic": None, "name": key})
        prepared = []
        for trade in trades:
            pnl = _trade_pnl(trade)
            if pnl is None:
                continue
            when = _parse_time(
                trade.get("exit_time") or trade.get("close_time")
                or trade.get("closed_at") or trade.get("time")
            )
            prepared.append((when, pnl))
        # 无时间的排前面，有时间的按时间升序（recent 取尾部）
        prepared.sort(key=lambda item: (item[0] is not None, item[0] or datetime.min.replace(tzinfo=timezone.utc)))
        pnls = [pnl for _, pnl in prepared]
        window = max(1, int(self.config.recent_window))
        recent_pnls = pnls[-window:] if pnls else []
        lifetime_pf = _profit_factor(pnls)
        recent_pf = _profit_factor(recent_pnls) if recent_pnls else None
        decay = False
        if (
            lifetime_pf is not None and lifetime_pf > 0
            and recent_pf is not None
            and len(recent_pnls) >= int(self.config.decay_min_recent)
            and len(pnls) > len(recent_pnls)
        ):
            decay = recent_pf < lifetime_pf * float(self.config.decay_ratio)
        wins = sum(1 for p in pnls if p > 0)
        last_trade_at = None
        for when, _ in reversed(prepared):
            if when is not None:
                last_trade_at = when.isoformat()
                break
        return {
            "key": key,
            "magic": info.get("magic"),
            "name": info.get("name"),
            "trades": len(pnls),
            "win_rate_pct": _round(100.0 * wins / len(pnls)) if pnls else 0.0,
            "profit_factor": _round(lifetime_pf),
            "net_pnl": _round(sum(pnls)),
            "max_drawdown_pct": _round(
                _max_drawdown_pct(pnls, float(self.config.reference_balance))
            ),
            "recent_trades": len(recent_pnls),
            "recent_pf": _round(recent_pf),
            "decay_flag": decay,
            "last_trade_at": last_trade_at,
            "backtest": backtest,
        }

    def scorecards(self,
                   trades: Optional[List[Dict[str, Any]]] = None
                   ) -> List[Dict[str, Any]]:
        grouped = self._attribute(self._collect_trades(trades))
        backtest = self._backtest_stats()
        return [
            self.scorecard(key, grouped.get(key, []), backtest.get(key))
            for key in self.strategies()
        ]

    # ------------------------------------------------------------------
    # Recommendations
    # ------------------------------------------------------------------

    def _hard_breach(self, card: Dict[str, Any]) -> Optional[str]:
        cfg = self.config
        dd = card.get("max_drawdown_pct") or 0.0
        if dd > float(cfg.hard_max_drawdown_pct):
            return (
                f"模拟盘最大回撤 {dd:.2f}% 已超过硬线 "
                f"{cfg.hard_max_drawdown_pct:.0f}%"
            )
        recent_pf = card.get("recent_pf")
        if (
            recent_pf is not None
            and recent_pf < float(cfg.hard_recent_pf)
            and int(card.get("recent_trades") or 0) >= int(cfg.hard_min_recent_trades)
        ):
            return (
                f"最近 {card['recent_trades']} 笔 PF {recent_pf:.2f} "
                f"已跌破硬线 {cfg.hard_recent_pf:.2f}"
            )
        return None

    def _recommendation(self, card: Dict[str, Any],
                        life: Dict[str, Any]) -> Dict[str, Any]:
        cfg = self.config
        key = card["key"]
        state = life["state"]
        owner_locked = life.get("source") == "owner"
        trades = int(card.get("trades") or 0)
        pf = card.get("profit_factor")
        recent_pf = card.get("recent_pf")
        recent_n = int(card.get("recent_trades") or 0)
        dd = card.get("max_drawdown_pct") or 0.0

        def rec(action: str, reason: str, severity: str) -> Dict[str, Any]:
            return {"key": key, "action": action, "reason": reason,
                    "severity": severity, "state": state,
                    "owner_locked": owner_locked}

        if state == "retired":
            return rec("keep", "策略已退役，重新启用由用户决定。", "info")

        breach = self._hard_breach(card)
        if breach:
            if owner_locked:
                return rec(
                    "pause",
                    f"{breach}；但该策略状态由用户手动设定，管理器不自动暂停，"
                    f"建议立即人工暂停。",
                    "critical",
                )
            if state != "paused":
                return rec("pause", f"{breach}，触发硬规则自动暂停（仅模拟盘）。",
                           "critical")
            return rec("keep", f"{breach}；已处于暂停状态，维持暂停。", "high")

        if trades == 0:
            return rec("keep", "暂无已平仓交易样本，无成绩可评，保持现状继续观察。",
                       "info")

        if state == "paused":
            if (
                recent_pf is not None
                and recent_pf >= float(cfg.resume_recent_pf_at_least)
                and recent_n >= int(cfg.resume_min_recent_trades)
                and dd <= float(cfg.hard_max_drawdown_pct)
            ):
                return rec(
                    "resume",
                    f"暂停后最近 {recent_n} 笔 PF {recent_pf:.2f} 已回到 "
                    f"{cfg.resume_recent_pf_at_least:.2f} 以上、回撤 {dd:.2f}% 在线内，"
                    f"建议由用户决定是否恢复。",
                    "warning",
                )
            return rec("keep", "仍在暂停中且成绩未见恢复证据，维持暂停。", "info")

        if (
            pf is not None and pf < float(cfg.retire_pf_below)
            and trades >= int(cfg.retire_min_trades)
            and (card.get("net_pnl") or 0.0) < 0
        ):
            return rec(
                "retire",
                f"终身 PF {pf:.2f} 低于 {cfg.retire_pf_below:.2f}、共 {trades} 笔、"
                f"净盈亏 {card['net_pnl']:.2f}，长期不合格，建议退役（决定权在用户）。",
                "high",
            )

        if card.get("decay_flag") and state == "active":
            return rec(
                "demote_observe",
                f"近期衰减：最近 {recent_n} 笔 PF {recent_pf:.2f}，明显低于终身 "
                f"PF {pf:.2f}（低于 {cfg.decay_ratio:.0%}），建议降级为观察。",
                "warning",
            )

        if state == "observe" and pf is not None \
                and pf >= float(cfg.promote_pf_at_least) \
                and trades >= int(cfg.promote_min_trades) \
                and dd <= float(cfg.hard_max_drawdown_pct):
            return rec(
                "promote_observe",
                f"观察期成绩达标：终身 PF {pf:.2f} ≥ {cfg.promote_pf_at_least:.2f}、"
                f"{trades} 笔、回撤 {dd:.2f}%，建议升级回启用（决定权在用户）。",
                "warning",
            )

        return rec(
            "keep",
            f"成绩在线内：{trades} 笔、PF "
            f"{('%.2f' % pf) if pf is not None else '—'}、"
            f"胜率 {card.get('win_rate_pct', 0):.1f}%、回撤 {dd:.2f}%，保持现状。",
            "info",
        )

    # ------------------------------------------------------------------
    # Review cycle
    # ------------------------------------------------------------------

    def review(self,
               trades: Optional[List[Dict[str, Any]]] = None,
               with_ai: Optional[bool] = None) -> Dict[str, Any]:
        """跑一轮评审：成绩单 → 建议 → （模拟盘硬规则）自动暂停 → 可选 AI 点评。"""
        cards = self.scorecards(trades)
        recommendations: List[Dict[str, Any]] = []
        auto_paused: List[Dict[str, Any]] = []
        with self._lock:
            for card in cards:
                life = self.lifecycle(card["key"])
                rec = self._recommendation(card, life)
                recommendations.append(rec)
                if (
                    rec["action"] == "pause"
                    and rec["severity"] == "critical"
                    and not rec.get("owner_locked")
                    and self.config.context == "paper"
                    and life["state"] != "paused"
                ):
                    result = self.set_state(
                        card["key"], "paused", source="auto",
                        note=f"策略总管硬规则自动暂停：{rec['reason']}",
                    )
                    if result.get("ok") or result.get("persisted") is False:
                        self._audit_event(
                            "risk", rec["reason"], magic=card.get("magic"),
                            payload={"strategy": card["key"], "state": "paused",
                                     "source": "auto", "context": "paper",
                                     "scorecard": card},
                        )
                        auto_paused.append({
                            "key": card["key"],
                            "reason": rec["reason"],
                            "scorecard": card,
                            "persisted": result.get("persisted", True),
                        })
                        self._notify_event(
                            "strategy_auto_paused",
                            f"策略自动暂停：{card['name']}",
                            rec["reason"],
                            level="warning",
                        )
            status = {
                "ok": True,
                "reviewed_at": _utcnow(),
                "context": self.config.context,
                "scorecards": cards,
                "lifecycle": {c["key"]: self.lifecycle(c["key"]) for c in cards},
                "recommendations": recommendations,
                "auto_paused": auto_paused,
                "paused_strategies": self.paused_strategies(),
            }
            self._last_review = status
        want_ai = self.config.ai_commentary if with_ai is None else bool(with_ai)
        if want_ai:
            commentary, note = self._ai_commentary(cards, recommendations)
            status["ai_commentary"] = commentary
            status["ai_note"] = note
        else:
            status["ai_commentary"] = None
            status["ai_note"] = "AI 点评已在配置中关闭，本轮只出规则结论。"
        return status

    def status(self,
               trades: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """只读状态：成绩单 + 生命周期 + 当前暂停名单（不跑评审、不改状态）。"""
        cards = self.scorecards(trades)
        return {
            "ok": True,
            "checked_at": _utcnow(),
            "context": self.config.context,
            "scorecards": cards,
            "lifecycle": {c["key"]: self.lifecycle(c["key"]) for c in cards},
            "paused_strategies": self.paused_strategies(),
            "last_review": self._last_review or None,
        }

    def recommendations(self) -> Dict[str, Any]:
        """Read recommendations without mutating lifecycle state on a GET."""
        if not self._last_review:
            return {"ok": True, "reviewed_at": None,
                    "recommendations": [self._recommendation(c, self.lifecycle(c["key"]))
                                        for c in self.scorecards()],
                    "auto_paused": []}
        return {
            "ok": True,
            "reviewed_at": self._last_review.get("reviewed_at"),
            "recommendations": self._last_review.get("recommendations", []),
            "auto_paused": self._last_review.get("auto_paused", []),
        }

    # ------------------------------------------------------------------
    # Audit / notify (guarded, never raise)
    # ------------------------------------------------------------------

    def _audit_event(self, event_type: str, message: str, *,
                     magic: Optional[int] = None,
                     payload: Optional[Dict[str, Any]] = None) -> None:
        try:
            log = self._audit
            if log is None and _AuditLog is not None:
                log = _AuditLog(path=self.state_path.with_suffix(".audit.jsonl"),
                                actor="strategy_manager")
                self._audit = log
            if log is not None:
                log.log(event_type, message, magic=magic,
                        actor="strategy_manager", payload=payload)
        except Exception:
            pass

    def _notify_event(self, event_type: str, title: str, body: str,
                      level: str = "info") -> None:
        try:
            if _notify is not None:
                _notify(event_type, title, body, level=level)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Optional AI commentary — ONE bounded call; failure changes nothing.
    # ------------------------------------------------------------------

    def _ai_commentary(self, cards: List[Dict[str, Any]],
                       recommendations: List[Dict[str, Any]]
                       ) -> tuple[Optional[str], str]:
        try:
            analyst = None
            try:
                from . import analyst as analyst  # type: ignore
            except Exception:
                try:
                    from app.ai import analyst  # type: ignore
                except Exception:
                    analyst = None
            if analyst is None:
                return None, "AI 点评不可用：ai.analyst 模块未能加载，本轮只出规则结论。"
            providers = analyst.load_providers()
            available = [p for p in providers if analyst._provider_available(p)]
            if not available:
                return None, "AI 点评不可用：没有已配置可用的 AI 供应商，本轮只出规则结论。"
            lines = [
                "你是策略总管助理。下面是黄金量化各策略的成绩单与规则建议，"
                "请用中文写一段不超过 200 字的点评：点名表现最好和最差的策略、"
                "指出衰减或回撤风险，只点评、不下单、不改任何结论。",
                "",
            ]
            rec_by_key = {r["key"]: r for r in recommendations}
            for card in cards:
                rec = rec_by_key.get(card["key"], {})
                lines.append(
                    f"- {card['name']}（{card['key']}）：{card['trades']} 笔，"
                    f"胜率 {card['win_rate_pct']}%，PF {card['profit_factor']}，"
                    f"净盈亏 {card['net_pnl']}，最大回撤 {card['max_drawdown_pct']}%，"
                    f"最近 {card['recent_trades']} 笔 PF {card['recent_pf']}，"
                    f"衰减={card['decay_flag']}，规则建议={rec.get('action', 'keep')}"
                )
            prompt = "\n".join(lines)
            raw = analyst._call_provider(
                available[0], prompt, "你只输出中文点评正文，不输出 JSON。",
                timeout_s=self.config.ai_timeout_s,
            )
            text = analyst._provider_text(raw).strip()
            if not text:
                return None, "AI 点评不可用：供应商返回为空，本轮只出规则结论。"
            return text[:600], f"AI 点评来自供应商 {analyst._provider_name(available[0])}（仅供参考，不改变规则结论）。"
        except Exception:
            return None, "AI 点评不可用：调用失败，本轮只出规则结论。"


# ---------------------------------------------------------------------------
# Module-level singleton + injection points (wiring / tests)
# ---------------------------------------------------------------------------

_MANAGER: Optional[StrategyManagerAgent] = None
_MANAGER_LOCK = threading.Lock()
_INJECTED_TRADES_PROVIDER: Optional[Callable[[], List[Dict[str, Any]]]] = None


def set_trades_provider(provider: Optional[Callable[[], List[Dict[str, Any]]]]) -> None:
    """注入已平仓交易来源（如 journal 汇总的读取函数）。"""
    global _INJECTED_TRADES_PROVIDER
    _INJECTED_TRADES_PROVIDER = provider


def get_manager() -> StrategyManagerAgent:
    global _MANAGER
    with _MANAGER_LOCK:
        if _MANAGER is None:
            def _provider() -> List[Dict[str, Any]]:
                fn = _INJECTED_TRADES_PROVIDER
                return list(fn()) if fn is not None else []

            _MANAGER = StrategyManagerAgent(trades_provider=_provider)
        return _MANAGER


def reset_manager() -> None:
    global _MANAGER
    with _MANAGER_LOCK:
        _MANAGER = None
