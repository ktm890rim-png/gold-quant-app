"""Strategies package for gold-quant-app.

Exports the BaseStrategy contract; concrete strategies and the STRATEGIES
registry live in sibling modules (registry.py imports them lazily enough
that importing this package never fails on a missing strategy module).
"""
from .base import BaseStrategy, atr, ema, in_session, session_mask, SESSIONS

__all__ = ["BaseStrategy", "atr", "ema", "in_session", "session_mask", "SESSIONS"]
