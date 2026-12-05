"""Append-only paper equity snapshots and running-peak drawdown analytics.

History is returned in recording order, oldest first; ``limit`` selects the
latest N snapshots. Date ranges are inclusive UTC instants. Drawdowns are
positive percentages below a running peak (and can exceed 100 for insolvency).
No file is created until a snapshot is successfully recorded.
"""

from __future__ import annotations

import json
import math
import os
import threading
from collections import deque
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

try:
    import fcntl
except ImportError:  # Windows: O_APPEND plus the process-wide thread lock.
    fcntl = None

__all__ = ["EquityRecorder", "get_equity_recorder", "record_from_paper"]

_IO_LOCK = threading.RLock()
_SINGLETON: Optional["EquityRecorder"] = None


def _instant(value: Any) -> datetime:
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        result = datetime.fromtimestamp(value, timezone.utc)
    else:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number")
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} must be a finite number")
    return result


def _snapshot(balance: Any, equity: Any = None, floating_pnl: Any = None,
              open_positions: Any = 0, margin_used: Any = 0,
              ts: Any = None) -> dict:
    if isinstance(balance, Mapping):
        data = balance
        return _snapshot(
            data["balance"], data.get("equity"),
            data.get("floating_pnl", data.get("floating_profit")),
            data.get("open_positions", 0), data.get("margin_used", 0),
            data.get("ts", ts),
        )
    balance = _number(balance, "balance")
    equity = balance if equity is None else _number(equity, "equity")
    floating_pnl = equity - balance if floating_pnl is None else _number(
        floating_pnl, "floating_pnl")
    positions = _number(open_positions, "open_positions")
    margin_used = _number(margin_used, "margin_used")
    if positions < 0 or not positions.is_integer() or margin_used < 0:
        raise ValueError("open_positions must be a nonnegative integer; margin_used >= 0")
    return {
        "ts": (datetime.now(timezone.utc) if ts is None else _instant(ts)).isoformat(),
        "balance": balance,
        "equity": equity,
        "floating_pnl": floating_pnl,
        "open_positions": int(positions),
        "margin_used": margin_used,
    }


def _drawdowns(rows: list, open_equity: Optional[float] = None) -> list:
    peak = max(0.0, open_equity or 0.0)
    series = []
    for row in rows:
        peak = max(peak, row["equity"])
        drawdown = (peak - row["equity"]) / peak * 100 if peak > 0 else 0.0
        series.append({"ts": row["ts"], "equity": row["equity"],
                       "peak_equity": peak, "drawdown_pct": round(drawdown, 10)})
    return series


class EquityRecorder:
    """JSONL journal; path may be overridden for isolated accounts/tests.

    Each append is one O_APPEND write, with a thread lock and, on POSIX,
    an advisory file lock shared by readers and writers across processes.
    Short writes are rolled back under the lock; successful writes are fsynced.
    A crash-truncated tail is separated from the next snapshot and ignored
    by readers, as are other malformed rows. Other I/O errors propagate.
    """

    def __init__(self, path: Optional[Any] = None) -> None:
        configured = os.environ.get("GOLDQUANT_EQUITY_HISTORY", "").strip()
        self.path = Path(path if path is not None else configured or (
            Path(__file__).resolve().parents[2] / "data" / "equity_history.jsonl"
        )).expanduser()

    def record(self, balance: Any, equity: Any = None,
               floating_pnl: Any = None, open_positions: Any = 0,
               margin_used: Any = 0, ts: Any = None) -> dict:
        """Persist a snapshot, accepting fields or a paper-account mapping."""
        row = _snapshot(balance, equity, floating_pnl, open_positions, margin_used, ts)
        payload = (json.dumps(row, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")
        with _IO_LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                size = os.lseek(fd, 0, os.SEEK_END)
                if size:
                    os.lseek(fd, -1, os.SEEK_END)
                    if os.read(fd, 1) != b"\n":
                        payload = b"\n" + payload
                if os.write(fd, payload) != len(payload):
                    os.ftruncate(fd, size)
                    raise OSError("incomplete equity-history append")
                os.fsync(fd)
            finally:
                os.close(fd)
        return row

    def history(self, limit: Optional[int] = None) -> list:
        """Latest ``limit`` valid snapshots, in append order; None means all."""
        if limit is not None and (isinstance(limit, bool) or
                                  not isinstance(limit, int) or limit < 0):
            raise ValueError("limit must be a nonnegative integer")
        if limit == 0:
            return []
        rows = deque(maxlen=limit)
        with _IO_LOCK:
            try:
                stream = self.path.open("r", encoding="utf-8", errors="replace")
            except FileNotFoundError:
                return []
            with stream:
                if fcntl is not None:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
                for line in stream:
                    try:
                        data = json.loads(line)
                        if not isinstance(data, dict) or not all(
                            key in data for key in ("ts", "balance", "equity",
                                                    "floating_pnl", "open_positions", "margin_used")
                        ) or data["ts"] is None:
                            continue
                        rows.append(_snapshot(data))
                    except (ValueError, TypeError, KeyError, OverflowError, OSError):
                        continue
        return list(rows)

    def range(self, from_ts: Any = None, to_ts: Any = None) -> list:
        """Snapshots within inclusive ISO-8601/datetime/epoch UTC bounds."""
        start = _instant(from_ts) if from_ts is not None else None
        end = _instant(to_ts) if to_ts is not None else None
        if start is not None and end is not None and start > end:
            raise ValueError("from_ts must be <= to_ts")
        return [row for row in self.history()
                if (start is None or _instant(row["ts"]) >= start)
                and (end is None or _instant(row["ts"]) <= end)]

    def drawdown_series(self) -> list:
        """Return ts/equity/peak_equity/drawdown_pct; zero before a positive peak."""
        return _drawdowns(self.history())

    def session_stats(self, open_equity: Any = None) -> dict:
        """Summary of this journal, optionally measured from an opening equity.

        The caller should use a separate journal for each session if needed.
        With no opening value the first recorded equity is the baseline.
        Empty histories produce zero PnL/drawdown; zero opening equity produces
        zero return_pct because a percentage return has no valid denominator.
        """
        rows = self.history()
        opening = _number(open_equity, "open_equity") if open_equity is not None else (
            rows[0]["equity"] if rows else 0.0)
        closing = rows[-1]["equity"] if rows else opening
        series = _drawdowns(rows, opening)
        pnl = closing - opening
        return {
            "snapshot_count": len(rows), "open_equity": opening,
            "close_equity": closing, "pnl": round(pnl, 10),
            "return_pct": round(pnl / opening * 100, 10) if opening > 0 else 0.0,
            "peak_equity": series[-1]["peak_equity"] if series else opening,
            "min_equity": min([opening] + [row["equity"] for row in rows]),
            "max_drawdown_pct": max((row["drawdown_pct"] for row in series), default=0.0),
            "drawdown_pct": series[-1]["drawdown_pct"] if series else 0.0,
            "start_ts": rows[0]["ts"] if rows else None,
            "end_ts": rows[-1]["ts"] if rows else None,
        }

    def record_from_paper(self, account: Any = None) -> Optional[dict]:
        """Guarded account adapter: failures never interrupt a trading loop."""
        return record_from_paper(account=account, recorder=self)


def get_equity_recorder() -> EquityRecorder:
    """Lazily construct the shared journal, without creating its file."""
    global _SINGLETON
    with _IO_LOCK:
        if _SINGLETON is None:
            _SINGLETON = EquityRecorder()
        return _SINGLETON


def record_from_paper(account: Any = None,
                      recorder: Optional[EquityRecorder] = None) -> Optional[dict]:
    """Record one coherent paper snapshot; return None on any adapter/I/O failure."""
    try:
        if account is None:
            from .paper_account import get_paper_account

            account = get_paper_account()
        snapshot = account.get_account()
        return (recorder if recorder is not None else get_equity_recorder()).record(snapshot)
    except Exception:
        return None
