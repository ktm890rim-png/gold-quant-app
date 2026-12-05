"""Append-only audit log for gold-quant-app (package 50).

Every meaningful thing the system does leaves one structured record:

    signal  -- a strategy produced a signal (approved or not)
    order   -- an order was sent / accepted by the executor
    fill    -- an order filled or a position closed (a trade completed)
    reject  -- a signal or order was rejected, with the reason
    risk    -- a risk-gate event: halt, panic, circuit breaker, block
    ai      -- an AI analysis was produced / an AI gate decision was made
    system  -- lifecycle and misc (connect, disconnect, config change)

Two sinks, both optional and independent:

* a JSON-lines file (``path``): one JSON object per line, opened in
  append mode only -- records are never rewritten or deleted through
  this class (append-only trail);
* a ``Store`` hook (``store``): any object exposing
  ``insert_audit(event_dict)`` (see ``app.db.store.Store``) receives the
  same record for SQL querying. A failing store hook NEVER breaks the
  caller: the file line is written first and hook exceptions are
  swallowed (auditing must not crash trading).

Credentials are NEVER stored: before a record is written, its payload
is scrubbed recursively -- any key whose name contains password /
passwd / pwd / token / secret / api_key / apikey / authorization /
credential / cookie has its value replaced with ``"***"``. Do not pass
secrets in ``message`` either; there is nothing to scrub free text with.

If neither ``path`` nor ``store`` is given, records are kept in a
bounded in-memory buffer (``records``) -- handy for tests and dry runs.
The file path may also come from the ``GOLDQUANT_AUDIT_LOG`` env var.

Stdlib only.
"""

from __future__ import annotations

import json
import os
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

EVENT_TYPES = ("signal", "order", "fill", "reject", "risk", "ai", "system")

_SECRET_KEY_PARTS = (
    "password", "passwd", "pwd", "token", "secret", "api_key", "apikey",
    "authorization", "credential", "cookie",
)

_REDACTED = "***"


def _is_secret_key(key: Any) -> bool:
    name = str(key).lower()
    return any(part in name for part in _SECRET_KEY_PARTS)


def scrub(value: Any) -> Any:
    """Return a copy of ``value`` with credential-looking keys redacted."""
    if isinstance(value, dict):
        return {k: (_REDACTED if _is_secret_key(k) else scrub(v))
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(v) for v in value]
    return value


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class AuditLog:
    """Append-only structured audit log (JSON lines + optional Store)."""

    def __init__(self, path: Optional[Any] = None, store: Any = None,
                 actor: str = "system", max_memory: int = 1000) -> None:
        if path is None:
            env_path = os.environ.get("GOLDQUANT_AUDIT_LOG")
            path = env_path or None
        self.path: Optional[Path] = Path(path) if path else None
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.store = store
        self.actor = actor
        self.records: Deque[Dict[str, Any]] = deque(maxlen=max_memory)
        self._lock = threading.Lock()

    # -- core ------------------------------------------------------------

    def log(self, event_type: str, message: str = "", *,
            symbol: Optional[str] = None, magic: Optional[int] = None,
            account_id: Optional[int] = None, actor: Optional[str] = None,
            payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Append one audit record and return it.

        Raises ValueError for an unknown ``event_type`` -- a typo'd event
        type is a bug and should surface in tests, not in the trail.
        """
        if event_type not in EVENT_TYPES:
            raise ValueError(
                "unknown audit event_type {!r}; expected one of {}".format(
                    event_type, EVENT_TYPES))
        record: Dict[str, Any] = {
            "ts": _utcnow(),
            "event_type": event_type,
            "actor": actor if actor is not None else self.actor,
            "account_id": account_id,
            "magic": magic,
            "symbol": symbol,
            "message": message,
            "payload": scrub(payload) if payload is not None else None,
        }
        line = json.dumps(record, ensure_ascii=False, default=str)
        with self._lock:
            self.records.append(record)
            if self.path is not None:
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
                    fh.flush()
        if self.store is not None:
            try:
                self.store.insert_audit(record)
            except Exception:
                # The file/memory trail already has the record; a broken
                # DB hook must never take the trading loop down with it.
                pass
        return record

    # -- typed convenience wrappers --------------------------------------

    def signal(self, message: str = "", **kw: Any) -> Dict[str, Any]:
        return self.log("signal", message, **kw)

    def order(self, message: str = "", **kw: Any) -> Dict[str, Any]:
        return self.log("order", message, **kw)

    def fill(self, message: str = "", **kw: Any) -> Dict[str, Any]:
        return self.log("fill", message, **kw)

    def reject(self, message: str = "", **kw: Any) -> Dict[str, Any]:
        return self.log("reject", message, **kw)

    def risk(self, message: str = "", **kw: Any) -> Dict[str, Any]:
        return self.log("risk", message, **kw)

    def ai(self, message: str = "", **kw: Any) -> Dict[str, Any]:
        return self.log("ai", message, **kw)

    def system(self, message: str = "", **kw: Any) -> Dict[str, Any]:
        return self.log("system", message, **kw)

    # -- reading back ------------------------------------------------------

    def read_recent(self, limit: int = 50,
                    event_type: Optional[str] = None) -> List[Dict[str, Any]]:
        """Most recent records (newest first) from the store hook if one
        is attached, else from the JSON-lines file / memory buffer."""
        limit = max(0, int(limit))
        if limit == 0:
            return []
        if self.store is not None and hasattr(self.store, "recent_audit"):
            try:
                return self.store.recent_audit(limit=limit,
                                               event_type=event_type)
            except Exception:
                pass
        records: List[Dict[str, Any]] = []
        if self.path is not None and self.path.exists():
            try:
                lines = self.path.read_text(encoding="utf-8").splitlines()
                for line in lines[-max(limit * 4, limit):]:
                    try:
                        records.append(json.loads(line))
                    except ValueError:
                        continue
            except OSError:
                records = []
        if not records:
            records = list(self.records)
        if event_type is not None:
            records = [r for r in records if r.get("event_type") == event_type]
        return list(reversed(records))[: int(limit)]


__all__ = ["AuditLog", "EVENT_TYPES", "scrub"]
