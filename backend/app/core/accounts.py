"""Multi-account registry for gold-quant-app (Package 51).

Paper / live isolation (the whole point of this module)
-------------------------------------------------------
The app can watch several MT5 accounts at once — e.g. one demo (paper)
account where strategies are proven, and one real (live) account. The two
worlds must never blur:

- ``Account.mode`` is ``"paper"`` or ``"live"``.
- A **paper** account is always tradable (sends go to a demo terminal or
  the dry-run executor; no real money can move).
- A **live** account is tradable **only** when the process environment
  carries ``GOLDQUANT_LIVE=1`` and the app master switch is enabled.
  Without both, ``tradable()`` refuses. Callers must check ``tradable()``
  before routing any order to an account; there is no implicit "probably
  fine".

Credentials rule (non-negotiable)
---------------------------------
No credential *values* ever live in this module, in account objects, or in
the JSON config. ``Account.password_env`` stores only the **name** of the
environment variable that holds the MT5 password (e.g.
``"GOLDQUANT_MT5_PASSWORD_DEMO"``). The gateway resolves the value from
the environment at connect time. ``Account.to_dict()`` therefore contains
nothing secret and is safe to log / return over the API.

Loading
-------
``load_accounts(path)`` reads a JSON file of the shape::

    {
      "accounts": [
        {
          "id": "demo-1",
          "label": "模拟盘-主账号",
          "broker_server": "Broker-Demo",
          "login": 12345678,
          "mode": "paper",
          "symbol_scope": ["XAUUSD", "EURUSD"],
          "password_env": "GOLDQUANT_MT5_PASSWORD_DEMO"
        }
      ]
    }

(``symbol_scope`` may also be the string ``"*"`` = all registered symbols.)
Malformed entries raise ``ValueError`` naming the entry — a half-loaded
account registry is worse than a loud failure. When ``path`` is ``None``
or the file does not exist, an empty registry is returned (fresh installs
configure accounts later through the settings page).

Stdlib only.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

try:  # same package; fall back to a local import for standalone use in tests
    from .symbols import SYMBOLS, normalize_symbol
except ImportError:  # pragma: no cover
    from symbols import SYMBOLS, normalize_symbol  # type: ignore

#: Environment variable that unlocks live accounts (project-wide gate).
LIVE_ENV_VAR = "GOLDQUANT_LIVE"

VALID_MODES = ("paper", "live")


# ---------------------------------------------------------------------------
# Account
# ---------------------------------------------------------------------------

@dataclass
class Account:
    """One MT5 account the app may connect to.

    ``password_env`` is the NAME of an environment variable, never the
    password itself. ``symbol_scope`` lists the symbols this account is
    allowed to trade; the string ``"*"`` means every registered symbol.
    """

    id: str
    label: str = ""
    broker_server: str = ""
    login: Optional[int] = None
    mode: str = "paper"                       # "paper" | "live"
    symbol_scope: Union[List[str], str] = field(default_factory=list)
    password_env: str = ""                    # env var NAME only, never a value
    enabled: bool = True

    def __post_init__(self) -> None:
        if not str(self.id).strip():
            raise ValueError("account id must not be empty")
        self.mode = str(self.mode).strip().lower()
        if self.mode not in VALID_MODES:
            raise ValueError(
                f"account {self.id!r}: mode must be one of {VALID_MODES}, got {self.mode!r}"
            )
        if self.login is not None:
            self.login = int(self.login)
        if isinstance(self.enabled, str):
            self.enabled = self.enabled.strip().lower() in ("1", "true", "yes", "on")
        else:
            self.enabled = bool(self.enabled)
        if isinstance(self.symbol_scope, str):
            scope = self.symbol_scope.strip()
            self.symbol_scope = "*" if scope == "*" else [normalize_symbol(scope)]
        else:
            self.symbol_scope = [normalize_symbol(s) for s in self.symbol_scope]

    # -- scope -------------------------------------------------------------
    def allows_symbol(self, symbol: str) -> bool:
        """True when this account's scope includes ``symbol``."""
        if self.symbol_scope == "*":
            return normalize_symbol(symbol) in SYMBOLS
        return normalize_symbol(symbol) in self.symbol_scope

    # -- serialisation (contains no secrets: password_env is only a name) --
    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "broker_server": self.broker_server,
            "login": self.login,
            "mode": self.mode,
            "symbol_scope": self.symbol_scope,
            "password_env": self.password_env,
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Account":
        known = {"id", "label", "broker_server", "login", "mode",
                 "symbol_scope", "password_env", "enabled"}
        kwargs = {k: data[k] for k in known if k in data}
        if "id" not in kwargs:
            raise ValueError(f"account entry missing 'id': {dict(data)!r}")
        return cls(**kwargs)


# ---------------------------------------------------------------------------
# Tradability gate — paper/live isolation
# ---------------------------------------------------------------------------

def tradable(account: Account,
             env: Optional[Mapping[str, str]] = None) -> Tuple[bool, str]:
    """Decide whether orders may be routed to ``account`` right now.

    Returns ``(ok, reason)``. Rules, in order:

    1. Disabled account -> refuse.
    2. Paper account -> allow (demo / dry-run; no real money can move).
    3. Live account -> allow ONLY when ``GOLDQUANT_LIVE`` is exactly
       ``"1"`` and ``GOLDQUANT_MASTER_LIVE_ENABLED`` is truthy
       (``env`` defaults to ``os.environ``); otherwise refuse. This is the
       isolation wall: a live account entry alone cannot enable trading.
    """
    environ: Mapping[str, str] = os.environ if env is None else env
    if not account.enabled:
        return False, f"账户 {account.id} 已禁用"
    if account.mode == "paper":
        return True, "模拟账户（纸交易），可交易"
    # live
    live_enabled = environ.get(LIVE_ENV_VAR, "") == "1"
    master_value = str(environ.get("GOLDQUANT_MASTER_LIVE_ENABLED", ""))
    master_enabled = master_value.strip().lower() in ("1", "true", "yes", "on")
    if live_enabled and master_enabled:
        return True, f"实盘账户且 {LIVE_ENV_VAR}=1 与应用总开关已开启，可交易"
    return False, (
        f"实盘账户 {account.id} 被隔离：需要 {LIVE_ENV_VAR}=1 且启用应用总开关，"
        "拒绝向实盘账户发送任何订单"
    )


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

class AccountRegistry:
    """In-memory collection of accounts keyed by ``Account.id``."""

    def __init__(self, accounts: Optional[List[Account]] = None) -> None:
        self._accounts: Dict[str, Account] = {}
        for acct in accounts or []:
            self.add(acct)

    def add(self, account: Account) -> None:
        if account.id in self._accounts:
            raise ValueError(f"duplicate account id {account.id!r}")
        self._accounts[account.id] = account

    def get(self, account_id: str) -> Account:
        try:
            return self._accounts[account_id]
        except KeyError:
            raise KeyError(
                f"unknown account id {account_id!r}; known: {sorted(self._accounts)}"
            ) from None

    def remove(self, account_id: str) -> None:
        self.get(account_id)  # raises KeyError with a useful message
        del self._accounts[account_id]

    def all(self) -> List[Account]:
        return list(self._accounts.values())

    def by_mode(self, mode: str) -> List[Account]:
        mode = str(mode).strip().lower()
        return [a for a in self._accounts.values() if a.mode == mode]

    def tradable_accounts(self,
                          env: Optional[Mapping[str, str]] = None) -> List[Account]:
        """Accounts that pass the ``tradable()`` gate right now."""
        return [a for a in self._accounts.values() if tradable(a, env)[0]]

    def __len__(self) -> int:
        return len(self._accounts)

    def __contains__(self, account_id: str) -> bool:
        return account_id in self._accounts


def load_accounts(path: Optional[Union[str, Path]] = None,
                  env: Optional[Mapping[str, str]] = None) -> AccountRegistry:
    """Load accounts from a JSON config file into an ``AccountRegistry``.

    ``path=None`` or a missing file -> empty registry (fresh install).
    ``env`` is accepted for symmetry with ``tradable()`` and future
    env-based defaults; loading itself never reads credential values —
    the JSON may only carry env var *names* in ``password_env``.
    """
    registry = AccountRegistry()
    if path is None:
        return registry
    p = Path(path)
    if not p.is_file():
        return registry
    raw = json.loads(p.read_text(encoding="utf-8"))
    entries = raw.get("accounts", []) if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        raise ValueError(f"{p}: 'accounts' must be a list")
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"{p}: accounts[{i}] is not an object: {entry!r}")
        try:
            registry.add(Account.from_dict(entry))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{p}: accounts[{i}] invalid: {exc}") from exc
    return registry


__all__ = [
    "LIVE_ENV_VAR",
    "VALID_MODES",
    "Account",
    "AccountRegistry",
    "tradable",
    "load_accounts",
]
