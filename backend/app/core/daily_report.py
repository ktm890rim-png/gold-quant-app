"""Pure end-of-day reporting helpers for the gold trading app.

The module deliberately accepts plain mappings rather than importing a journal,
account, council, or risk implementation.  This keeps report generation useful
in a backtest, a paper account, and a partially installed application alike.
All timestamps are attributed by their UTC calendar date.  Invalid optional
records are ignored; an empty or incomplete input still produces a report.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta, timezone
import math
from pathlib import Path
from typing import Any, Optional

__all__ = [
    "build_daily_report",
    "daily_report",
    "generate_daily_report",
    "generate_report",
    "render_daily_report",
    "summarize_daily_report",
    "write_report",
]

# Optional sibling imports are intentionally guarded.  The implementation has
# a small local fallback so importing this module never requires FastAPI,
# pandas, MT5, or any of the AI integrations.
try:  # package import
    from .trade_journal import summarize as _journal_summarize
except Exception:  # pragma: no cover - optional at runtime
    _journal_summarize = None

UTC = timezone.utc
def _number(value: Any, default: Optional[float] = None) -> Optional[float]:
    """Return a finite float, accepting common numeric scalar wrappers."""
    if value is None or isinstance(value, bool):
        return default
    try:
        if hasattr(value, "item") and callable(value.item):
            value = value.item()
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if math.isfinite(result) else default


def _timestamp(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, datetime.min.time())
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            parsed = datetime.fromtimestamp(float(value), tz=UTC)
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
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _report_day(value: Any, rows: list[dict[str, Any]]) -> date:
    parsed = _timestamp(value)
    if parsed is not None:
        return parsed.date()
    if isinstance(value, date):
        return value
    dated = [_timestamp(row.get("_exit_time")) for row in rows]
    dated = [item for item in dated if item is not None]
    return (max(dated).date() if dated else datetime.now(UTC).date())


def _trade_pnl(row: Mapping[str, Any]) -> Optional[float]:
    for key in ("pnl", "profit", "net_pnl", "realized_pnl"):
        value = _number(row.get(key))
        if value is not None:
            return value
    return None


def _trade_time(row: Mapping[str, Any]) -> Optional[datetime]:
    for key in ("exit_time", "close_time", "closed_at", "time", "timestamp"):
        parsed = _timestamp(row.get(key))
        if parsed is not None:
            return parsed
    return None


def _prepare_trades(trades: Optional[Iterable[Mapping[str, Any]]]) -> list[dict[str, Any]]:
    """Copy usable records and add private normalized fields."""
    result: list[dict[str, Any]] = []
    if trades is None:
        return result
    try:
        iterator = iter(trades)
    except TypeError:
        return result
    for item in iterator:
        if not isinstance(item, Mapping):
            continue
        pnl = _trade_pnl(item)
        when = _trade_time(item)
        if pnl is None:
            continue
        record = dict(item)
        record["pnl"] = pnl
        record["_exit_time"] = when
        result.append(record)
    return result


def _factor(values: Iterable[float]) -> Optional[float]:
    gains = sum(value for value in values if value > 0)
    losses = -sum(value for value in values if value < 0)
    if losses > 0:
        return gains / losses
    if gains > 0:
        return math.inf
    return None


def _trade_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    values = [row["pnl"] for row in rows]
    wins = sum(value for value in values if value > 0)
    losses = -sum(value for value in values if value < 0)
    return {
        "trade_count": len(values),
        "total_trades": len(values),
        "winning_trades": sum(value > 0 for value in values),
        "losing_trades": sum(value < 0 for value in values),
        "breakeven_trades": sum(value == 0 for value in values),
        "win_rate": (sum(value > 0 for value in values) / len(values)) if values else 0.0,
        "net_pnl": round(sum(values), 10),
        "gross_win": round(wins, 10),
        "gross_loss": round(losses, 10),
        "profit_factor": _factor(values),
    }


def _journal_metrics(rows: list[dict[str, Any]]) -> Optional[Mapping[str, Any]]:
    if not callable(_journal_summarize):
        return None
    try:
        return _journal_summarize(rows)
    except Exception:
        # Alternate journal-compatible records may use close_time/profit;
        # local calculations below intentionally handle those shapes too.
        return None


def _snapshot_value(snapshot: Mapping[str, Any], *keys: str) -> Optional[float]:
    for key in keys:
        value = _number(snapshot.get(key))
        if value is not None:
            return value
    return None


def _equity_points(
    rows: list[dict[str, Any]], snapshot: Mapping[str, Any],
) -> tuple[list[float], Optional[float]]:
    """Build an equity path and return it with its starting equity."""
    start = _snapshot_value(
        snapshot,
        "daily_start_equity", "opening_equity", "start_equity",
        "starting_equity", "initial_equity", "opening_balance", "initial_balance",
    )
    ending = _snapshot_value(snapshot, "equity", "current_equity", "ending_equity", "balance", "current_balance")
    raw_curve = snapshot.get("equity_curve", snapshot.get("equity_history"))
    curve: list[float] = []
    if isinstance(raw_curve, Iterable) and not isinstance(raw_curve, (str, bytes, Mapping)):
        for item in raw_curve:
            value = item.get("equity") if isinstance(item, Mapping) else item
            value = _number(value)
            if value is not None:
                curve.append(value)
    if curve:
        if start is None:
            start = curve[0]
        return curve, start
    if start is None:
        if ending is not None:
            start = ending - sum(row["pnl"] for row in rows)
        else:
            start = _snapshot_value(snapshot, "starting_balance", "start_balance", "balance")
    if start is None:
        # PnL-only input still yields a meaningful amount drawdown; percentage
        # stays zero because no account base was supplied.
        start = 0.0
    points = [start]
    points.extend(start + sum(row["pnl"] for row in rows[: index + 1]) for index in range(len(rows)))
    return points, start


def _drawdown(rows: list[dict[str, Any]], snapshot: Mapping[str, Any]) -> dict[str, Any]:
    points, start = _equity_points(rows, snapshot)
    peak = points[0] if points else (start or 0.0)
    maximum = 0.0
    for value in points:
        peak = max(peak, value)
        maximum = max(maximum, peak - value)
    supplied_amount = _snapshot_value(snapshot, "max_drawdown", "max_drawdown_amount", "drawdown_amount")
    if supplied_amount is not None:
        maximum = max(maximum, abs(supplied_amount))
    supplied_pct = _snapshot_value(snapshot, "max_drawdown_pct", "drawdown_pct")
    base = abs(start) if start is not None else 0.0
    pct = maximum / base * 100.0 if base > 0 else 0.0
    if supplied_pct is not None:
        pct = max(pct, abs(supplied_pct))
    ending = _snapshot_value(snapshot, "equity", "current_equity", "ending_equity", "balance", "current_balance")
    if ending is None:
        ending = points[-1] if points else start
    return {
        "max_drawdown": round(maximum, 10),
        "max_drawdown_pct": round(pct, 10),
        "starting_equity": start,
        "ending_equity": ending,
    }


def _strategy_name(row: Mapping[str, Any]) -> str:
    for key in ("strategy", "strategy_name", "strategy_key", "name"):
        value = row.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return "未知"


def _strategy_contributions(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[_strategy_name(row)].append(row)
    total = sum(row["pnl"] for row in rows)
    result: dict[str, dict[str, Any]] = {}
    for name in sorted(groups):
        metrics = _trade_metrics(groups[name])
        contribution = (metrics["net_pnl"] / total * 100.0) if total else None
        metrics["contribution_pct"] = round(contribution, 10) if contribution is not None else None
        metrics["contribution"] = metrics["net_pnl"]
        result[name] = metrics
    return result


def _as_records(value: Any, keys: tuple[str, ...]) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        for key in keys:
            if key in value:
                return _as_records(value[key], keys)
        # A single decision/event mapping is useful input too.
        return [value]
    if isinstance(value, (str, bytes)):
        return [value]
    try:
        return list(value)
    except TypeError:
        return [value]


def _council_stats(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping) and any(
        key in value for key in ("total", "total_decisions", "execute", "executed", "skip", "skipped")
    ) and not any(key in value for key in ("action", "decision", "verdict", "decisions", "results")):
        total = int(_number(value.get("total", value.get("total_decisions")), 0) or 0)
        execute = int(_number(value.get("execute", value.get("executed")), 0) or 0)
        skip = int(_number(value.get("skip", value.get("skipped")), 0) or 0)
        abstain = int(_number(value.get("abstain", value.get("abstained")), 0) or 0)
        veto = int(_number(value.get("veto", value.get("vetoes")), 0) or 0)
        actions = value.get("by_action", value.get("actions", {}))
        return {"total": total, "execute": execute, "skip": skip,
                "abstain": abstain, "veto": veto,
                "by_action": dict(actions) if isinstance(actions, Mapping) else {}}
    records = _as_records(value, ("decisions", "verdicts", "results", "records", "history", "decision"))
    counts = Counter()
    by_action: Counter[str] = Counter()
    for record in records:
        if isinstance(record, Mapping):
            action = record.get("action", record.get("verdict", record.get("decision", record.get("裁决", "unknown"))))
            decision_details = action if isinstance(action, Mapping) else {}
            if isinstance(action, Mapping):
                action = action.get("action", action.get("verdict", "unknown"))
            text = str(action).strip().lower()
            if (record.get("veto") is True or decision_details.get("decided_by") == "veto"
                    or str(record.get("decided_by", "")).lower() in {"veto", "risk_officer"}):
                counts["veto"] += 1
            if "execute" in text or text in {"buy", "sell", "long", "short", "放行", "通过"}:
                bucket = "execute"
            elif "abstain" in text or text in {"弃权", "abstained"}:
                bucket = "abstain"
            elif "skip" in text or "wait" in text or text in {"观望", "跳过", "拦截"}:
                bucket = "skip"
            else:
                bucket = text or "unknown"
        else:
            bucket = str(record).strip().lower() or "unknown"
        by_action[bucket] += 1
        counts[bucket] += 1
    return {
        "total": len(records),
        "execute": counts["execute"],
        "skip": counts["skip"],
        "abstain": counts["abstain"],
        "veto": counts["veto"],
        "by_action": dict(sorted(by_action.items())),
    }


def _risk_stats(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping) and any(key in value for key in ("total", "total_intercepts", "count")) \
            and not any(key in value for key in ("reason", "message", "event_type")):
        total = int(_number(value.get("total", value.get("total_intercepts", value.get("count"))), 0) or 0)
        reasons = value.get("by_reason", value.get("reasons", {}))
        stages = value.get("by_stage", value.get("stages", {}))
        return {"total": total,
                "by_reason": dict(reasons) if isinstance(reasons, Mapping) else {},
                "by_stage": dict(stages) if isinstance(stages, Mapping) else {}}
    records = _as_records(value, ("intercepts", "risk_intercepts", "events", "records", "history"))
    by_reason: Counter[str] = Counter()
    by_stage: Counter[str] = Counter()
    total = 0
    for record in records:
        if isinstance(record, Mapping):
            event_type = str(record.get("event_type", "")).strip().lower()
            if event_type and event_type not in {"risk", "reject", "rejected"}:
                continue
            payload = record.get("payload") if isinstance(record.get("payload"), Mapping) else {}
            entry = payload.get("entry") if isinstance(payload.get("entry"), Mapping) else {}
            outcome = str(record.get("outcome", entry.get("outcome", payload.get("outcome", "")))).strip().lower()
            if outcome and not (
                outcome.startswith("blocked") or outcome in {"reject", "rejected", "failed", "intercept", "intercepted"}
            ):
                continue
            reason = record.get("reason", record.get("block_reason", record.get("error", record.get("message", "未知原因"))))
            stage = record.get("stage", entry.get("stage", payload.get("stage", record.get("event_type", record.get("source", "risk")))))
        else:
            reason, stage = record, "risk"
        total += 1
        by_reason[str(reason).strip() or "未知原因"] += 1
        by_stage[str(stage).strip() or "risk"] += 1
    return {
        "total": total,
        "by_reason": dict(sorted(by_reason.items())),
        "by_stage": dict(sorted(by_stage.items())),
    }


def _news_notes(value: Any, day: date) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            text = text.format(
                date=(day + timedelta(days=1)).isoformat(),
                tomorrow=(day + timedelta(days=1)).isoformat(),
                report_date=day.isoformat(),
            )
        except (KeyError, IndexError, ValueError):
            pass
        return [line.strip(" -*") for line in text.splitlines() if line.strip(" -*")]
    if isinstance(value, Mapping):
        for key in ("tomorrow_notes", "tomorrow", "next_day", "notes", "items", "events", "template", "news"):
            if key in value:
                return _news_notes(value[key], day)
        name = value.get("name", value.get("title"))
        moment = value.get("time_utc", value.get("time"))
        impact = value.get("impact")
        parts = [str(item) for item in (name, moment, impact) if item not in (None, "")]
        return [" · ".join(parts)] if parts else []
    if hasattr(value, "to_dict") and callable(value.to_dict):
        try:
            return _news_notes(value.to_dict(), day)
        except Exception:
            pass
    if all(hasattr(value, key) for key in ("name", "time_utc")):
        return _news_notes({"name": value.name, "time_utc": value.time_utc,
                            "impact": getattr(value, "impact", None)}, day)
    if isinstance(value, Iterable) and not isinstance(value, (bytes, str)):
        result: list[str] = []
        for item in value:
            result.extend(_news_notes(item, day))
        return result
    return [str(value)]


def _manager_scores(manager: Any, rows: list[dict[str, Any]]) -> Any:
    if manager is None or not callable(getattr(manager, "scorecards", None)):
        return None
    try:
        return manager.scorecards(trades=rows)
    except TypeError:
        try:
            return manager.scorecards(rows)
        except Exception:
            return None
    except Exception:
        return None


def summarize_daily_report(
    trades: Optional[Iterable[Mapping[str, Any]]] = None,
    account_snapshot: Optional[Mapping[str, Any]] = None,
    report_date: Any = None,
    *,
    council_decisions: Any = None,
    risk_intercepts: Any = None,
    news_template: Any = None,
    strategy_manager: Any = None,
    strategy_summary: Any = None,
    council: Any = None,
    risk_events: Any = None,
    news: Any = None,
    date_value: Any = None,
) -> dict[str, Any]:
    """Return a JSON-friendly summary assembled entirely from injected data."""
    all_rows = _prepare_trades(trades)
    day = _report_day(report_date if report_date is not None else date_value, all_rows)
    rows = [row for row in all_rows if row.get("_exit_time") is not None and row["_exit_time"].date() == day]
    snapshot = dict(account_snapshot) if isinstance(account_snapshot, Mapping) else {}
    metrics = _trade_metrics(rows)
    journal_stats = _journal_metrics(rows)
    if isinstance(journal_stats, Mapping):
        for key in (
            "total_trades", "winning_trades", "losing_trades", "breakeven_trades",
            "win_rate", "net_pnl", "gross_win", "gross_loss", "profit_factor",
        ):
            if key in journal_stats:
                metrics[key] = journal_stats[key]
        metrics["trade_count"] = metrics["total_trades"]
    summary: dict[str, Any] = {
        "date": day.isoformat(),
        **metrics,
        "strategies": _strategy_contributions(rows),
        "strategy_contributions": _strategy_contributions(rows),
        **_drawdown(rows, snapshot),
        "council": _council_stats(council_decisions if council_decisions is not None else (council if council is not None else snapshot.get("council_decisions", snapshot.get("council")))),
        "risk_intercepts": _risk_stats(risk_intercepts if risk_intercepts is not None else (risk_events if risk_events is not None else snapshot.get("risk_intercepts", snapshot.get("risk_events")))),
        "tomorrow_notes": _news_notes(news_template if news_template is not None else (news if news is not None else snapshot.get("news_template")), day),
        "account_currency": snapshot.get("currency"),
    }
    scores = strategy_summary if strategy_summary is not None else _manager_scores(strategy_manager, rows)
    if scores is not None:
        summary["strategy_scorecards"] = scores
    summary["trades"] = summary["trade_count"]
    return summary


def _display_factor(value: Any) -> str:
    try:
        if hasattr(value, "item") and callable(value.item):
            value = value.item()
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return "—"
    if math.isnan(number):
        return "—"
    return "∞" if math.isinf(number) else f"{number:.2f}"


def _display_number(value: Any, suffix: str = "") -> str:
    number = _number(value, 0.0)
    return f"{number:.2f}{suffix}" if number is not None else "—"


def render_daily_report(summary: Mapping[str, Any]) -> str:
    """Render a summary as Chinese Markdown without reading any external data."""
    data = dict(summary) if isinstance(summary, Mapping) else {}
    day = str(data.get("date") or datetime.now(UTC).date().isoformat())
    count = int(_number(data.get("trade_count", data.get("total_trades")), 0) or 0)
    lines = [f"# 黄金量化交易日报 · {day}", "", "## 核心指标", "", "| 指标 | 数值 |", "| --- | ---: |"]
    lines.extend([
        f"| 净盈亏 | {_display_number(data.get('net_pnl'))} |",
        f"| 交易笔数 | {count} |",
        f"| 胜率 | {_display_number((_number(data.get('win_rate'), 0.0) or 0.0) * 100, '%')} |",
        f"| 盈利因子（PF） | {_display_factor(data.get('profit_factor'))} |",
        f"| 最大回撤 | {_display_number(data.get('max_drawdown'))}（{_display_number(data.get('max_drawdown_pct'), '%')}） |",
    ])
    if count == 0:
        lines.extend(["", "**今日无交易。** 今日没有可统计的已平仓交易，策略表现与风控数据暂无样本。"])

    lines.extend(["", "## 各策略贡献", "", "| 策略 | 笔数 | 净盈亏 | 贡献度 | 胜率 | PF |", "| --- | ---: | ---: | ---: | ---: | ---: |"])
    strategies = data.get("strategy_contributions", data.get("strategies", {}))
    if isinstance(strategies, Mapping) and strategies:
        for name, item in sorted(strategies.items(), key=lambda pair: str(pair[0])):
            item = item if isinstance(item, Mapping) else {}
            contribution = item.get("contribution_pct")
            contribution_text = "—" if contribution is None else _display_number(contribution, "%")
            win_rate = (_number(item.get("win_rate"), 0.0) or 0.0) * 100
            lines.append(f"| {name} | {int(_number(item.get('trade_count'), 0) or 0)} | {_display_number(item.get('net_pnl'))} | {contribution_text} | {_display_number(win_rate, '%')} | {_display_factor(item.get('profit_factor'))} |")
    else:
        lines.append("| 无交易 | 0 | 0.00 | — | 0.00% | — |")

    council = data.get("council") if isinstance(data.get("council"), Mapping) else {}
    lines.extend(["", "## AI 议会裁决统计", "", f"- 总场次：{int(_number(council.get('total'), 0) or 0)}；放行：{int(_number(council.get('execute'), 0) or 0)}；跳过：{int(_number(council.get('skip'), 0) or 0)}；弃权：{int(_number(council.get('abstain'), 0) or 0)}；风控否决：{int(_number(council.get('veto'), 0) or 0)}"])
    actions = council.get("by_action")
    if isinstance(actions, Mapping) and actions:
        lines.append("- 裁决分布：" + "；".join(f"{key} {value} 次" for key, value in actions.items()))
    risk = data.get("risk_intercepts") if isinstance(data.get("risk_intercepts"), Mapping) else {}
    lines.extend(["", "## 风控拦截统计", "", f"- 拦截总数：{int(_number(risk.get('total'), 0) or 0)}"])
    reasons = risk.get("by_reason")
    if isinstance(reasons, Mapping) and reasons:
        lines.append("- 原因分布：" + "；".join(f"{key} {value} 次" for key, value in reasons.items()))
    else:
        lines.append("- 原因分布：无记录")

    lines.extend(["", "## 明日注意事项"])
    notes = data.get("tomorrow_notes")
    if isinstance(notes, Iterable) and not isinstance(notes, (str, bytes)):
        notes = list(notes)
    if notes:
        lines.extend(f"- {note}" for note in notes)
    else:
        lines.append("- 暂无新闻模板；开盘前请复核高影响事件日历、点差与账户风险额度。")
    lines.extend(["", "_报告由注入的交易、账户、议会与风控数据生成。_"])
    return "\n".join(lines) + "\n"


def generate_daily_report(
    trades: Optional[Iterable[Mapping[str, Any]]] = None,
    account_snapshot: Optional[Mapping[str, Any]] = None,
    report_date: Any = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Generate ``{"markdown": ..., "summary": ...}`` for one UTC day."""
    if report_date is None:
        report_date = kwargs.pop("date", kwargs.pop("day", kwargs.pop("date_value", None)))
    summary = summarize_daily_report(trades, account_snapshot, report_date, **kwargs)
    markdown = render_daily_report(summary)
    return {"markdown": markdown, "report": markdown, "summary": summary}


def build_daily_report(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Alias for :func:`generate_daily_report` used by service callers."""
    return generate_daily_report(*args, **kwargs)


def generate_report(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """General alias for callers that do not include ``daily`` in the name."""
    return generate_daily_report(*args, **kwargs)


def daily_report(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Short alias retained for callers that name reports ``daily_report``."""
    return generate_daily_report(*args, **kwargs)


def write_report(path: str | Path, report: Any) -> Path:
    """Write generated Markdown to *path* and return the resulting Path."""
    output = report.get("markdown", report.get("report", "")) if isinstance(report, Mapping) else str(report)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(output), encoding="utf-8")
    return target
