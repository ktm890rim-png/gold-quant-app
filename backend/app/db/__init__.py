"""Persistence package for gold-quant-app (package 50).

``schema.sql`` is the canonical DDL (PostgreSQL target, SQLite-friendly);
``store.Store`` is the stdlib-sqlite3 implementation of that contract.
A future PostgreSQL store keeps the same Store method signatures.
"""

try:
    from .store import Store  # noqa: F401
except Exception:  # pragma: no cover - package import must never hard-fail
    Store = None  # type: ignore[assignment]

__all__ = ["Store"]
