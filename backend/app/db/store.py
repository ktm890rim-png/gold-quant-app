"""SQLite persistence store for gold-quant-app (package 50).

A thin, stdlib-only (``sqlite3``) implementation of the persistence
contract described by ``app/db/schema.sql``:

    insert_signal(signal)            -> row id
    insert_order(order)              -> row id
    insert_trade(trade)              -> row id
    insert_audit(event)              -> row id
    save_strategy_config(config)     -> row id (insert or update)
    get_strategy_configs(...)        -> list[dict]
    recent_audit(limit, event_type)  -> list[dict]

PostgreSQL migration note
-------------------------
These method signatures are the persistence contract for the whole app:
a future ``PostgresStore`` (psycopg) MUST keep exactly the same method
names, argument shapes (plain dicts in, plain dicts / ids out) and
semantics, so callers (AutoTrader, API routes, AuditLog) never change.
Only the internals differ per dialect: ``?`` placeholders become ``%s``,
the DDL below becomes ``schema.sql`` (BIGSERIAL ids, JSONB payloads),
and the select-then-write upsert in ``save_strategy_config`` can become
``INSERT ... ON CONFLICT ... DO UPDATE``.

Input dicts are deliberately liberal -- they accept the shapes the rest
of the project already produces:

* signals: the standardised signal dict (``strategy_key``, ``magic``,
  ``symbol``, ``timeframe``, ``direction`` -- or ``signal`` as 1/-1 --
  ``entry_price``/``price``, ``sl_price``, ``tp_price``, ``confidence``,
  ``reason``, ``rr``, ``status``, ``context`` as dict or JSON string).
* orders: AutoTrader / executor records (``signal_id``, ``account_id``,
  ``magic``, ``symbol``, ``side`` -- or ``action`` -- ``lot``, ``price``,
  ``sl_price``, ``tp_price``, ``mode``, ``status``, ``broker_ticket``,
  ``reject_reason`` -- or ``reason`` -- ``raw_result`` as dict or str).
* trades: backtest-engine trade dicts (``entry_time``, ``exit_time``,
  ``action``, ``entry_price``, ``exit_price``, ``lot``, ``pnl``,
  ``exit_reason``) plus optional ``magic`` / ``strategy_key`` /
  ``symbol`` / ``order_id`` / ``account_id`` / ``broker_ticket``.

Safety: this layer stores NO credentials. There is no column for an MT5
password or an API key anywhere (see schema.sql); do not add one.

Stdlib only.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_text(value: Any) -> Optional[str]:
    """Serialise dicts/lists to JSON text; pass strings/None through."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return json.dumps(str(value), ensure_ascii=False)


def _json_parse(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return value


# SQLite mirror of schema.sql (same tables / columns; INTEGER PRIMARY
# KEY AUTOINCREMENT stands in for BIGSERIAL, JSON payloads stay TEXT).
_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    display_name  TEXT,
    password_hash TEXT,
    role          TEXT NOT NULL DEFAULT 'trader',
    is_active     BOOLEAN NOT NULL DEFAULT 1,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS mt5_accounts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER REFERENCES users (id),
    label         TEXT NOT NULL,
    broker_server TEXT NOT NULL,
    login         TEXT NOT NULL,
    currency      TEXT NOT NULL DEFAULT 'USD',
    is_live       BOOLEAN NOT NULL DEFAULT 0,
    secret_ref    TEXT,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, broker_server, login)
);
CREATE TABLE IF NOT EXISTS strategy_configs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER REFERENCES users (id),
    account_id    INTEGER REFERENCES mt5_accounts (id),
    strategy_key  TEXT NOT NULL,
    magic         INTEGER NOT NULL,
    symbol        TEXT NOT NULL DEFAULT 'XAUUSD',
    timeframe     TEXT NOT NULL DEFAULT 'M5',
    enabled       BOOLEAN NOT NULL DEFAULT 0,
    mode          TEXT NOT NULL DEFAULT 'paper',
    params        TEXT NOT NULL DEFAULT '{}',
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (strategy_key, magic, symbol, account_id)
);
CREATE INDEX IF NOT EXISTS idx_strategy_configs_magic ON strategy_configs (magic);
CREATE INDEX IF NOT EXISTS idx_strategy_configs_enabled ON strategy_configs (enabled);
CREATE TABLE IF NOT EXISTS signals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    strategy_key  TEXT,
    magic         INTEGER,
    symbol        TEXT NOT NULL DEFAULT 'XAUUSD',
    timeframe     TEXT,
    direction     INTEGER NOT NULL,
    entry_price   DOUBLE PRECISION,
    sl_price      DOUBLE PRECISION,
    tp_price      DOUBLE PRECISION,
    confidence    DOUBLE PRECISION,
    reason        TEXT,
    rr            DOUBLE PRECISION,
    status        TEXT NOT NULL DEFAULT 'new',
    context       TEXT
);
CREATE INDEX IF NOT EXISTS idx_signals_symbol_time ON signals (symbol, created_at);
CREATE INDEX IF NOT EXISTS idx_signals_magic_time ON signals (magic, created_at);
CREATE INDEX IF NOT EXISTS idx_signals_status ON signals (status);
CREATE TABLE IF NOT EXISTS orders (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id     INTEGER REFERENCES signals (id),
    account_id    INTEGER REFERENCES mt5_accounts (id),
    magic         INTEGER,
    symbol        TEXT NOT NULL DEFAULT 'XAUUSD',
    side          TEXT NOT NULL,
    lot           DOUBLE PRECISION NOT NULL,
    price         DOUBLE PRECISION,
    sl_price      DOUBLE PRECISION,
    tp_price      DOUBLE PRECISION,
    mode          TEXT NOT NULL DEFAULT 'dry_run',
    status        TEXT NOT NULL DEFAULT 'pending',
    broker_ticket TEXT,
    reject_reason TEXT,
    raw_result    TEXT,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (status IN ('rejected', 'failed') OR
           (lot > 0 AND lot <= 0.03 AND sl_price IS NOT NULL AND
            sl_price > 0 AND sl_price < 1e100 AND
            (price IS NULL OR (price > 0 AND price < 1e100 AND
             ((lower(side) = 'buy' AND sl_price < price) OR
              (lower(side) = 'sell' AND sl_price > price))))))
);
CREATE INDEX IF NOT EXISTS idx_orders_signal ON orders (signal_id);
CREATE INDEX IF NOT EXISTS idx_orders_magic_time ON orders (magic, created_at);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders (status);
CREATE TABLE IF NOT EXISTS trades (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id      INTEGER REFERENCES orders (id),
    account_id    INTEGER REFERENCES mt5_accounts (id),
    magic         INTEGER,
    strategy_key  TEXT,
    symbol        TEXT NOT NULL DEFAULT 'XAUUSD',
    action        TEXT NOT NULL,
    entry_time    TIMESTAMP,
    exit_time     TIMESTAMP,
    entry_price   DOUBLE PRECISION,
    exit_price    DOUBLE PRECISION,
    lot           DOUBLE PRECISION,
    pnl           DOUBLE PRECISION,
    exit_reason   TEXT,
    broker_ticket TEXT
);
CREATE INDEX IF NOT EXISTS idx_trades_magic_exit ON trades (magic, exit_time);
CREATE INDEX IF NOT EXISTS idx_trades_symbol_exit ON trades (symbol, exit_time);
CREATE TABLE IF NOT EXISTS audit_logs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    event_type    TEXT NOT NULL,
    actor         TEXT,
    account_id    INTEGER,
    magic         INTEGER,
    symbol        TEXT,
    message       TEXT,
    payload       TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_type_time ON audit_logs (event_type, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_magic_time ON audit_logs (magic, created_at);
CREATE TABLE IF NOT EXISTS ai_analyses (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    provider      TEXT NOT NULL,
    model         TEXT,
    symbol        TEXT NOT NULL DEFAULT 'XAUUSD',
    timeframe     TEXT,
    prompt_hash   TEXT,
    trend         TEXT,
    confidence    DOUBLE PRECISION,
    risk_level    TEXT,
    advice        TEXT,
    summary       TEXT,
    raw_response  TEXT,
    latency_ms    INTEGER,
    tokens_used   INTEGER
);
CREATE INDEX IF NOT EXISTS idx_ai_symbol_time ON ai_analyses (symbol, created_at);
CREATE INDEX IF NOT EXISTS idx_ai_provider_time ON ai_analyses (provider, created_at);
CREATE TABLE IF NOT EXISTS ticks (
    symbol        TEXT NOT NULL,
    ts            TIMESTAMP NOT NULL,
    bid           DOUBLE PRECISION NOT NULL,
    ask           DOUBLE PRECISION NOT NULL,
    last          DOUBLE PRECISION,
    volume        DOUBLE PRECISION,
    PRIMARY KEY (symbol, ts)
);
CREATE TABLE IF NOT EXISTS ohlc (
    symbol        TEXT NOT NULL,
    timeframe     TEXT NOT NULL,
    ts            TIMESTAMP NOT NULL,
    open          DOUBLE PRECISION NOT NULL,
    high          DOUBLE PRECISION NOT NULL,
    low           DOUBLE PRECISION NOT NULL,
    close         DOUBLE PRECISION NOT NULL,
    volume        DOUBLE PRECISION,
    PRIMARY KEY (symbol, timeframe, ts)
);
"""


class Store:
    """SQLite-backed store. ``path`` may be a file path or ``:memory:``."""

    def __init__(self, path: str = ":memory:") -> None:
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SQLITE_DDL)
            self._conn.commit()

    # -- lifecycle -----------------------------------------------------

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- helpers -------------------------------------------------------

    def _insert(self, table: str, row: Dict[str, Any]) -> int:
        cols = list(row.keys())
        sql = "INSERT INTO {} ({}) VALUES ({})".format(
            table, ", ".join(cols), ", ".join("?" for _ in cols))
        with self._lock:
            cur = self._conn.execute(sql, [row[c] for c in cols])
            self._conn.commit()
            return int(cur.lastrowid)

    @staticmethod
    def _direction_of(d: Dict[str, Any]) -> int:
        value = d.get("direction", d.get("signal", 0))
        try:
            value = int(value)
        except (TypeError, ValueError):
            value = {"buy": 1, "long": 1, "sell": -1, "short": -1}.get(
                str(value).lower(), 0)
        return value

    # -- signals / orders / trades ------------------------------------

    def insert_signal(self, signal: Dict[str, Any]) -> int:
        """Insert one signal dict; returns the new row id."""
        row = {
            "strategy_key": signal.get("strategy_key", signal.get("strategy")),
            "magic": signal.get("magic"),
            "symbol": signal.get("symbol", "XAUUSD"),
            "timeframe": signal.get("timeframe"),
            "direction": self._direction_of(signal),
            "entry_price": signal.get("entry_price", signal.get("price")),
            "sl_price": signal.get("sl_price"),
            "tp_price": signal.get("tp_price"),
            "confidence": signal.get("confidence"),
            "reason": signal.get("reason"),
            "rr": signal.get("rr"),
            "status": signal.get("status", "new"),
            "context": _json_text(signal.get("context")),
        }
        if signal.get("created_at"):
            row["created_at"] = signal["created_at"]
        return self._insert("signals", row)

    def insert_order(self, order: Dict[str, Any]) -> int:
        """Insert one order record; returns the new row id."""
        status = str(order.get("status", "pending")).strip().lower()
        # Rejected/failed attempts need to remain auditable even when the
        # reason is a missing SL or an over-limit lot. Anything else is an
        # order record and must carry the same hard-stop/volume guarantees
        # as the execution gate.
        if status not in ("rejected", "failed"):
            try:
                lot = float(order.get("lot", 0.0))
                sl = float(order.get("sl_price"))
            except (TypeError, ValueError):
                raise ValueError("active order requires a valid lot and hard SL") from None
            if not math.isfinite(lot) or not 0 < lot <= 0.03:
                raise ValueError("active order lot must be positive and at most 0.03")
            if not math.isfinite(sl) or sl <= 0:
                raise ValueError("active order requires a positive finite hard SL")
            price_value = order.get("price", order.get("entry_price"))
            if price_value is not None:
                try:
                    price = float(price_value)
                except (TypeError, ValueError):
                    raise ValueError("active order price must be finite and positive") from None
                if not math.isfinite(price) or price <= 0:
                    raise ValueError("active order price must be finite and positive")
                side = str(order.get("side", order.get("action", ""))).strip().lower()
                if (side == "buy" and sl >= price) or \
                        (side == "sell" and sl <= price):
                    raise ValueError("active order hard SL is on the wrong side of entry")
        row = {
            "signal_id": order.get("signal_id"),
            "account_id": order.get("account_id"),
            "magic": order.get("magic"),
            "symbol": order.get("symbol", "XAUUSD"),
            "side": order.get("side", order.get("action", "")),
            "lot": order.get("lot", 0.0),
            "price": order.get("price", order.get("entry_price")),
            "sl_price": order.get("sl_price"),
            "tp_price": order.get("tp_price"),
            "mode": order.get("mode", "dry_run"),
            "status": status,
            "broker_ticket": (str(order["broker_ticket"])
                              if order.get("broker_ticket") is not None else None),
            "reject_reason": order.get("reject_reason", order.get("reason")),
            "raw_result": _json_text(order.get("raw_result", order.get("result"))),
        }
        if order.get("created_at"):
            row["created_at"] = order["created_at"]
        return self._insert("orders", row)

    def insert_trade(self, trade: Dict[str, Any]) -> int:
        """Insert one closed-trade record (backtest or live); returns id."""
        row = {
            "order_id": trade.get("order_id"),
            "account_id": trade.get("account_id"),
            "magic": trade.get("magic"),
            "strategy_key": trade.get("strategy_key", trade.get("strategy")),
            "symbol": trade.get("symbol", "XAUUSD"),
            "action": trade.get("action", ""),
            "entry_time": trade.get("entry_time"),
            "exit_time": trade.get("exit_time"),
            "entry_price": trade.get("entry_price"),
            "exit_price": trade.get("exit_price"),
            "lot": trade.get("lot"),
            "pnl": trade.get("pnl"),
            "exit_reason": trade.get("exit_reason"),
            "broker_ticket": (str(trade["broker_ticket"])
                              if trade.get("broker_ticket") is not None else None),
        }
        return self._insert("trades", row)

    # -- strategy configs ----------------------------------------------

    def save_strategy_config(self, config: Dict[str, Any]) -> int:
        """Insert or update a strategy config; returns the row id.

        Identity is (strategy_key, magic, symbol, account_id); saving
        again with the same identity updates params/enabled/mode/etc.
        """
        strategy_key = config["strategy_key"]
        magic = int(config["magic"])
        symbol = config.get("symbol", "XAUUSD")
        account_id = config.get("account_id")
        now = _utcnow()
        with self._lock:
            cur = self._conn.execute(
                "SELECT id FROM strategy_configs WHERE strategy_key = ? "
                "AND magic = ? AND symbol = ? "
                "AND IFNULL(account_id, 0) = IFNULL(?, 0)",
                (strategy_key, magic, symbol, account_id))
            found = cur.fetchone()
            if found is not None:
                row_id = int(found["id"])
                self._conn.execute(
                    "UPDATE strategy_configs SET user_id = ?, timeframe = ?, "
                    "enabled = ?, mode = ?, params = ?, updated_at = ? "
                    "WHERE id = ?",
                    (config.get("user_id"), config.get("timeframe", "M5"),
                     1 if config.get("enabled") else 0,
                     config.get("mode", "paper"),
                     _json_text(config.get("params", {})) or "{}",
                     now, row_id))
                self._conn.commit()
                return row_id
        row = {
            "user_id": config.get("user_id"),
            "account_id": account_id,
            "strategy_key": strategy_key,
            "magic": magic,
            "symbol": symbol,
            "timeframe": config.get("timeframe", "M5"),
            "enabled": 1 if config.get("enabled") else 0,
            "mode": config.get("mode", "paper"),
            "params": _json_text(config.get("params", {})) or "{}",
            "updated_at": now,
        }
        if config.get("created_at"):
            row["created_at"] = config["created_at"]
        return self._insert("strategy_configs", row)

    def get_strategy_configs(self, strategy_key: Optional[str] = None,
                             symbol: Optional[str] = None,
                             enabled_only: bool = False) -> List[Dict[str, Any]]:
        """Return strategy configs (newest first), params parsed to dict."""
        clauses, args = [], []
        if strategy_key is not None:
            clauses.append("strategy_key = ?")
            args.append(strategy_key)
        if symbol is not None:
            clauses.append("symbol = ?")
            args.append(symbol)
        if enabled_only:
            clauses.append("enabled = 1")
        sql = "SELECT * FROM strategy_configs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC"
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["params"] = _json_parse(d.get("params")) or {}
            d["enabled"] = bool(d.get("enabled"))
            out.append(d)
        return out

    # -- audit -----------------------------------------------------------

    def insert_audit(self, event: Dict[str, Any]) -> int:
        """Insert one audit record (used by app.core.audit_log's hook)."""
        payload = event.get("payload")
        try:
            from ..core.audit_log import scrub
            payload = scrub(payload)
        except ImportError:
            # Keep credential-key redaction as a storage-layer guarantee
            # even when this file is imported outside the app package.
            secret_parts = ("password", "passwd", "pwd", "token", "secret",
                            "api_key", "apikey", "authorization",
                            "credential", "cookie")

            def fallback_scrub(value: Any) -> Any:
                if isinstance(value, dict):
                    return {
                        key: ("***" if any(part in str(key).lower()
                                          for part in secret_parts)
                              else fallback_scrub(item))
                        for key, item in value.items()
                    }
                if isinstance(value, (list, tuple)):
                    return [fallback_scrub(item) for item in value]
                return value

            payload = fallback_scrub(payload)
        row = {
            "event_type": event.get("event_type", "system"),
            "actor": event.get("actor"),
            "account_id": event.get("account_id"),
            "magic": event.get("magic"),
            "symbol": event.get("symbol"),
            "message": event.get("message"),
            "payload": _json_text(payload),
        }
        if event.get("created_at"):
            row["created_at"] = event["created_at"]
        elif event.get("ts"):
            row["created_at"] = event["ts"]
        return self._insert("audit_logs", row)

    def recent_audit(self, limit: int = 50,
                     event_type: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return the most recent audit rows (newest first)."""
        limit = max(0, int(limit))
        if limit == 0:
            return []
        sql = "SELECT * FROM audit_logs"
        args: List[Any] = []
        if event_type is not None:
            sql += " WHERE event_type = ?"
            args.append(event_type)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if d.get("payload") is not None:
                d["payload"] = _json_parse(d["payload"])
            out.append(d)
        return out


__all__ = ["Store"]
