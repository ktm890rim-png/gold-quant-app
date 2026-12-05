"""Trade journal and Chinese daily reports for closed XAUUSD trades.

Only the standard library is required. Times accept ISO-8601 strings or
``datetime`` objects; naive times mean UTC, aware times are converted to UTC.
Trades are ordered by exit time (input order breaks ties). Daily attribution
uses the UTC exit date. Supplied PnL is authoritative, in the account currency;
prices and lots are metadata, not used to recompute PnL or fees.

``win_rate`` is a fraction in [0, 1], including breakevens in the denominator.
``gross_loss`` is a positive magnitude. Breakevens reset loss streaks.
Profit factor is gross_win / gross_loss, infinity for wins without losses,
and None when neither exists. JSON encodes undefined/infinite factors as null.
Best/worst trades are complete copied records; empty inputs yield None.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import date as Date, datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import math
from pathlib import Path
from typing import Any

__all__ = ["summarize", "daily_report", "save_report"]


def _time(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"Invalid ISO timestamp: {value!r}") from exc
    else:
        raise ValueError("Timestamps must be datetime objects or ISO strings")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _prepare(trades: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    records = []
    for index, trade in enumerate(trades):
        if not isinstance(trade, Mapping):
            raise ValueError(f"Trade {index} must be a mapping")
        record = dict(trade)
        for key in ("exit_time", "pnl"):
            if key not in record:
                raise ValueError(f"Trade {index} is missing {key}")
        _time(record["exit_time"])
        try:
            amount = Decimal(str(record["pnl"]))
            finite = amount.is_finite() and math.isfinite(float(amount))
        except (InvalidOperation, ValueError, TypeError, OverflowError) as exc:
            raise ValueError(f"Trade {index} has invalid pnl") from exc
        if not finite:
            raise ValueError(f"Trade {index} must have finite pnl")
        record["pnl"] = float(amount)
        records.append(record)
    return sorted(records, key=lambda row: _time(row["exit_time"]))


def _metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    amounts = [Decimal(str(row["pnl"])) for row in records]
    win = sum((p for p in amounts if p > 0), Decimal(0))
    loss = -sum((p for p in amounts if p < 0), Decimal(0))
    streak = maximum = 0
    for pnl in amounts:
        streak = streak + 1 if pnl < 0 else 0
        maximum = max(maximum, streak)
    return {
        "total_trades": len(records),
        "winning_trades": sum(p > 0 for p in amounts),
        "losing_trades": sum(p < 0 for p in amounts),
        "breakeven_trades": sum(p == 0 for p in amounts),
        "win_rate": sum(p > 0 for p in amounts) / len(records) if records else 0.0,
        "net_pnl": float(win - loss),
        "gross_win": float(win),
        "gross_loss": float(loss),
        "profit_factor": float(win / loss) if loss else (math.inf if win else None),
        "max_consecutive_losses": maximum,
    }


def summarize(trades: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Summarize closed trades without mutating them.

    Each breakdown contains the same scalar metrics as the overall summary.
    Missing/blank strategy or exit_reason values are grouped under ``未知``.
    Missing exit_time/pnl, invalid timestamps and nonfinite PnL raise ValueError.
    Other fields are optional metadata and preserved on best/worst records.
    """
    records = _prepare(trades)
    result = _metrics(records)
    for field, output in (("strategy", "per_strategy"), ("exit_reason", "per_exit_reason")):
        groups = defaultdict(list)
        for row in records:
            label = row.get(field)
            groups[str(label) if label is not None and str(label).strip() else "未知"].append(row)
        result[output] = {label: _metrics(rows) for label, rows in sorted(groups.items())}
    result["best_trade"] = dict(max(records, key=lambda row: row["pnl"])) if records else None
    result["worst_trade"] = dict(min(records, key=lambda row: row["pnl"])) if records else None
    return result


def _day(value: Any) -> Date:
    if isinstance(value, datetime):
        return _time(value).date()
    if isinstance(value, Date):
        return value
    try:
        return Date.fromisoformat(value)
    except (ValueError, TypeError) as exc:
        raise ValueError("date must be a date, datetime, or YYYY-MM-DD string") from exc


def _cell(value: Any) -> str:
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "&#124;").replace("\r", " ").replace("\n", " ")


def _factor(value: float | None) -> str:
    return "—" if value is None else ("∞" if math.isinf(value) else f"{value:.2f}")


def daily_report(trades: Iterable[Mapping[str, Any]], date: Date | datetime | str) -> str:
    """Return Chinese Markdown for trades closed on the requested UTC date."""
    day = _day(date)
    rows = [row for row in _prepare(trades) if _time(row["exit_time"]).date() == day]
    stats = summarize(rows)
    lines = [f"# XAUUSD 黄金交易日报 · {day.isoformat()}", "",
             "统计口径：UTC 平仓日；金额单位为账户货币，盈亏以传入 pnl 为准。", "",
             "| 指标 | 数值 |", "| :--- | ---: |"]
    for label, value in (
        ("总交易数", str(stats["total_trades"])),
        ("盈利 / 亏损 / 保本笔数", f"{stats['winning_trades']} / {stats['losing_trades']} / {stats['breakeven_trades']}"),
        ("胜率", f"{stats['win_rate']:.2%}"),
        ("净盈亏", f"{stats['net_pnl']:.2f}"),
        ("总盈利", f"{stats['gross_win']:.2f}"),
        ("总亏损（绝对值）", f"{stats['gross_loss']:.2f}"),
        ("盈利因子", _factor(stats["profit_factor"])),
        ("最大连续亏损", str(stats["max_consecutive_losses"])),
    ):
        lines.append(f"| {label} | {value} |")
    for title, key in (("按策略统计", "per_strategy"), ("按离场原因统计", "per_exit_reason")):
        lines.extend(["", f"## {title}", "",
                      "| 分类 | 笔数 | 胜率 | 净盈亏 | 总盈利 | 总亏损 | 盈利因子 | 最大连亏 |",
                      "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"])
        for label, item in stats[key].items():
            lines.append(f"| {_cell(label)} | {item['total_trades']} | {item['win_rate']:.2%} | "
                         f"{item['net_pnl']:.2f} | {item['gross_win']:.2f} | {item['gross_loss']:.2f} | "
                         f"{_factor(item['profit_factor'])} | {item['max_consecutive_losses']} |")
        if not stats[key]:
            lines.append("| 无交易 | 0 | 0.00% | 0.00 | 0.00 | 0.00 | — | 0 |")
    lines.extend(["", "## 最佳与最差交易", "",
                  "| 类型 | 平仓时间 | 策略 | 方向 | 手数 | 入场价 | 离场价 | 盈亏 | 离场原因 | Magic |",
                  "| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | :--- | :--- |"])
    for label, key in (("最佳", "best_trade"), ("最差", "worst_trade")):
        trade = stats[key]
        if trade is None:
            lines.append(f"| {label} | — | — | — | — | — | — | — | — | — |")
        else:
            values = [label, _time(trade['exit_time']).isoformat(), trade.get('strategy', '未知'),
                      trade.get('action', '—'), trade.get('lot', '—'), trade.get('entry_price', '—'),
                      trade.get('exit_price', '—'), f"{trade['pnl']:.2f}",
                      trade.get('exit_reason', '未知'), trade.get('magic', '—')]
            lines.append("| " + " | ".join(_cell(value) for value in values) + " |")
    if not rows:
        verdict = "今日无已平仓交易，暂无可评价的交易表现。"
    elif stats["net_pnl"] > 0:
        verdict = f"今日盈利 {stats['net_pnl']:.2f}，最大连续亏损 {stats['max_consecutive_losses']} 笔。"
    elif stats["net_pnl"] < 0:
        verdict = f"今日亏损 {abs(stats['net_pnl']):.2f}，请复盘亏损交易与风险控制。"
    else:
        verdict = "今日整体持平，请结合交易成本复盘执行质量。"
    lines.extend(["", f"**结论：** {verdict}", "",
                  "注：保本计入总笔数并中断连亏；∞ 表示有盈利且无亏损，— 表示盈利因子无定义。", ""])
    return "\n".join(lines)


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (datetime, Date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    # Also accommodate numpy scalar metadata without requiring numpy.
    if hasattr(value, "item") and callable(value.item):
        return _json_safe(value.item())
    return value


def save_report(trades: Iterable[Mapping[str, Any]], out_dir: str | Path) -> dict[str, Any]:
    """Write reports for every UTC exit date and overall summary.json (UTF-8).

    Empty input writes today's UTC empty report and summary. Creates out_dir;
    replaces matching filenames, leaving unrelated files and old reports intact.
    Returns {"reports": list[Path], "summary": Path}. JSON is strict: nonfinite
    values (including infinite profit factors) become null. Validate/serialize
    all input before creating files.
    """
    rows = _prepare(trades)
    summary = json.dumps(_json_safe(summarize(rows)), ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    days = sorted({_time(row['exit_time']).date() for row in rows}) or [datetime.now(timezone.utc).date()]
    reports = [(day, daily_report(rows, day)) for day in days]
    folder = Path(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for day, report in reports:
        path = folder / f"report-{day.isoformat()}.md"
        path.write_text(report, encoding="utf-8")
        paths.append(path)
    summary_path = folder / "summary.json"
    summary_path.write_text(summary, encoding="utf-8")
    return {"reports": paths, "summary": summary_path}


def _self_test():
    import json
    import math
    from pathlib import Path
    from tempfile import TemporaryDirectory

    # Exit order: +100, -20, -30, 0, +50, -10 => +90, PF 150/60.
    trades = [
        dict(entry_time=f"2026-12-04T{hour:02}:00:00Z",
             exit_time=f"2026-12-04T{hour:02}:30:00Z", action="BUY",
             entry_price=2600, exit_price=2601, lot=0.1, pnl=pnl,
             exit_reason=reason, magic=42, strategy=strategy)
        for hour, pnl, strategy, reason in [
            (1, 100, "trend", "TP"), (2, -20, "trend", "SL"),
            (3, -30, "range", "SL"), (4, 0, "range", "BE"),
            (5, 50, "range", "TP"), (6, -10, "trend", "SL")]
    ]
    result = summarize(list(reversed(trades)))
    assert result["total_trades"] == 6
    assert math.isclose(result["win_rate"], 2 / 6)
    assert result["net_pnl"] == 90
    assert result["gross_win"] == 150
    assert result["gross_loss"] == 60
    assert result["profit_factor"] == 2.5
    assert result["max_consecutive_losses"] == 2
    assert result["per_strategy"]["trend"]["net_pnl"] == 70
    assert result["per_strategy"]["range"]["net_pnl"] == 20
    assert result["per_exit_reason"]["SL"]["net_pnl"] == -60
    assert result["best_trade"]["pnl"] == 100
    assert result["worst_trade"]["pnl"] == -30
    empty = summarize([])
    assert empty["total_trades"] == 0 and empty["win_rate"] == 0
    assert empty["profit_factor"] is None and empty["best_trade"] is None
    assert math.isinf(summarize(trades[:1])["profit_factor"])
    assert summarize(trades[1:3])["profit_factor"] == 0
    assert summarize([trades[3]])["profit_factor"] is None
    assert summarize([trades[1], dict(trades[3], exit_time="2026-12-04T02:45:00Z"), trades[2]])["max_consecutive_losses"] == 1
    report = daily_report(trades, "2026-12-04")
    for expected in ("2026-12-04", "33.33%", "90.00", "150.00", "60.00", "2.50", "trend", "SL", "结论"):
        assert expected in report, expected
    assert "无已平仓交易" in daily_report(trades, "2026-12-05")
    overnight = dict(trades[0], exit_time="2026-12-05T00:30:00+02:00")
    assert "100.00" in daily_report([overnight], "2026-12-04")
    next_day = dict(trades[0], exit_time="2026-12-05T02:00:00Z")
    with TemporaryDirectory(dir=Path(__file__).resolve().parent) as folder:
        paths = save_report(trades + [next_day], folder)
        assert Path(folder, "report-2026-12-04.md").read_text(encoding="utf-8") == report
        assert Path(folder, "report-2026-12-05.md").is_file()
        saved = json.loads(Path(folder, "summary.json").read_text(encoding="utf-8"))
        assert saved["total_trades"] == 7 and saved["net_pnl"] == 190
        assert len(paths["reports"]) == 2
        save_report([trades[0]], folder)
        saved = json.loads(Path(folder, "summary.json").read_text(encoding="utf-8"))
        assert saved["profit_factor"] is None  # strict JSON has no infinity
    for bad in (float("nan"), float("inf"), "oops"):
        try:
            summarize([dict(trades[0], pnl=bad)])
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid PnL accepted")
    print("Self-test passed: 6 trades, wins 2/6, net +90, gross 150/60, PF 2.5, loss streak 2.")


if __name__ == "__main__":
    _self_test()
