"""AI provider abstraction for the gold-quant-app analyst layer.

This module is the ONLY place the app talks to external AI systems.  It
exposes one small interface (:class:`Provider`) and three implementations:

1. :class:`CodexProvider` -- Codex via the Xingchi relay, through the
   **genuine Codex CLI** running as a subprocess.

   POLICY (non-negotiable): the Xingchi relay only accepts named coding
   clients (Codex, Claude Code, ...) and refuses scripts / SDK direct
   calls.  This provider therefore NEVER calls the Xingchi API from a
   script and NEVER spoofs an approved client's identity -- it runs the
   real Codex CLI binary, exactly like a human at a terminal would.
   Spoofing would break the relay's stated policy and risk the owner's
   account and quota.

   The CLI runs with ``CODEX_HOME=~/.codex-xingchi`` (the dedicated
   profile whose config pins provider ``xingchi`` and model
   ``gpt-6.1-sol``), the API key is passed through the
   ``XINGCHI_API_KEY`` environment variable only, stdin is DEVNULL
   (otherwise the CLI waits forever on "Reading additional input from
   stdin..."), the sandbox is ``read-only`` and the working directory is
   a throwaway temp dir: this provider is for ANALYSIS ONLY.  The prompt
   is additionally wrapped with an instruction to output analysis text
   and to not create/edit files, run commands or place trades.

2. :class:`GrokProvider` -- Grok via the official xAI API
   (``https://api.x.ai/v1/chat/completions``).  Key from env
   ``XAI_API_KEY`` only; model from env ``GROK_MODEL`` (default
   ``grok-4``).  Unavailable when no key is configured.

3. :class:`GenericAIProvider` -- any OpenAI-compatible chat-completions
   endpoint.  Point env ``AI_COMPAT_BASE_URL`` / ``AI_COMPAT_API_KEY`` /
   ``AI_COMPAT_MODEL`` at Muse or any compatible gateway the owner
   chooses.  Unavailable when base URL / model are not configured.

Rules shared by every provider:

* stdlib only (``urllib`` / ``subprocess``), no third-party packages.
* Keys are read from env only and are NEVER logged, returned,
  or included in error messages.
* A provider that is not configured reports ``available() == False``
  and its ``analyze()`` raises :class:`ProviderUnavailable` -- callers
  (see ``ai/analyst.py``) can then fall back to another provider or to
  "AI unavailable" without crashing the trading loop.  AI output is
  analysis/advice (or an optional confirmation gate); orders still
  always pass through the risk manager.
"""

from __future__ import annotations

import abc
import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

__all__ = [
    "Provider",
    "ProviderError",
    "ProviderUnavailable",
    "CodexProvider",
    "GrokProvider",
    "GenericAIProvider",
    "providers_from_env",
    "provider_statuses",
]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ProviderError(Exception):
    """An AI provider call failed (transport, timeout, bad response...)."""


class ProviderUnavailable(ProviderError):
    """The provider is not configured / not usable in this environment."""


def redact_secrets(value):
    """Remove configured credentials even if an endpoint echoes them back."""
    secrets = [v.strip() for k, v in os.environ.items()
               if v.strip() and any(part in k.upper()
                                    for part in ("API_KEY", "TOKEN", "PASSWORD", "SECRET"))]
    if isinstance(value, str):
        for secret in sorted(secrets, key=len, reverse=True):
            value = value.replace(secret, "***")
        return value
    if isinstance(value, dict):
        return {redact_secrets(k): redact_secrets(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_secrets(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# Base interface
# ---------------------------------------------------------------------------

_ANALYSIS_SYSTEM_PROMPT = (
    "You are a market-analysis assistant for a gold (XAUUSD) quant trading "
    "system. Follow the requested output format, including strict JSON when "
    "requested, with trend, risks and a recommendation. Never claim to have placed, or be able to "
    "place, any trade."
)


class Provider(abc.ABC):
    """One external AI system the analyst layer can ask for analysis.

    Attributes:
        name:  short registry name, e.g. ``"codex"`` / ``"grok"``.
        model: model identifier reported back in every analyze() result.
    """

    name: str = "provider"
    model: str = ""

    def __init__(self, model: str | None = None) -> None:
        if model:
            self.model = model

    @abc.abstractmethod
    def available(self) -> bool:
        """True when this provider is configured and usable right now."""

    @abc.abstractmethod
    def analyze(self, prompt: str, timeout_s: float = 120.0) -> dict:
        """Run one analysis request.

        Returns ``{"provider", "model", "text", "latency_ms"}``.
        Raises :class:`ProviderUnavailable` when not configured, and
        :class:`ProviderError` for transport/timeout/response failures.
        """

    def status(self) -> dict:
        """Registry status dict (safe to expose via API: no secrets)."""
        return redact_secrets({
            "name": self.name,
            "model": self.model,
            "available": bool(self.available()),
        })


# ---------------------------------------------------------------------------
# Shared OpenAI-compatible HTTP helper (stdlib urllib only)
# ---------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Bearer credentials must only reach the configured endpoint.
        return None


def _chat_completion(
    *,
    provider_name: str,
    url: str,
    api_key: str | None,
    model: str,
    prompt: str,
    timeout_s: float,
) -> dict:
    """POST one chat-completions request and return the analyze() dict.

    The API key is only ever placed in the Authorization header -- never
    in the URL, the body, logs, or exception messages.
    """
    body = json.dumps(
        {
            "model": model,
            "messages": [
                {"role": "system", "content": _ANALYSIS_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        }
    ).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    started = time.monotonic()
    try:
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise ProviderError(
            f"AI endpoint returned HTTP {exc.code}"
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ProviderError(
            f"{provider_name}: request failed ({exc.__class__.__name__})"
        ) from None
    latency_ms = int((time.monotonic() - started) * 1000)

    try:
        payload = json.loads(raw)
        choice = payload["choices"][0]
        message = choice.get("message") or {}
        text = message.get("content") or choice.get("text") or ""
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise ProviderError(
            f"{provider_name}: unexpected response shape from endpoint"
        ) from None

    if not isinstance(text, str):
        raise ProviderError("AI endpoint returned non-text content")
    text = text.strip()
    if not text:
        raise ProviderError(f"{provider_name}: empty response from endpoint")

    return redact_secrets({
        "provider": provider_name,
        "model": model,
        "text": text,
        "latency_ms": latency_ms,
    })


# ---------------------------------------------------------------------------
# 1) Codex via the genuine Codex CLI (Xingchi relay)
# ---------------------------------------------------------------------------

_CODEX_ANALYSIS_WRAPPER = (
    "You are acting as a READ-ONLY market analyst for a gold (XAUUSD) "
    "trading system. Do NOT create, edit or delete any files. Do NOT run "
    "shell commands. Do NOT place trades or change any system state. "
    "Reply with analysis text only, following the structure requested "
    "below.\n\n---\n\n"
)

_DEFAULT_CODEX_BIN = os.path.expanduser("~/workspace/codex-bin/codex")
_DEFAULT_CODEX_HOME = os.path.expanduser("~/.codex-xingchi")
_DEFAULT_XINGCHI_KEY_FILE = os.path.expanduser("~/.secrets/xingchi_api_key")
_DEFAULT_CODEX_MODEL = "gpt-6.1-sol"  # pinned in ~/.codex-xingchi/config.toml


class CodexProvider(Provider):
    """Codex analysis through the REAL Codex CLI subprocess.

    See the module docstring for the compliance policy: this provider
    uses the genuine Codex CLI only -- it never calls the Xingchi API
    directly from a script and never fakes a client identity.

    Configuration (all optional, env-driven):
        CODEX_BIN:            path to the codex binary
                              (default ``~/workspace/codex-bin/codex``).
        CODEX_HOME:           Codex profile dir (default
                              ``~/.codex-xingchi``).
        CODEX_MODEL:          model name (default ``gpt-6.1-sol``, the
                              model pinned in that profile's config).
        XINGCHI_API_KEY:      required key value, read from env only.
        key_file:            retained for constructor compatibility; not read.
    """

    name = "codex"

    def __init__(
        self,
        model: str | None = None,
        binary: str | None = None,
        codex_home: str | None = None,
        key_file: str | None = None,
    ) -> None:
        super().__init__(model or os.environ.get("CODEX_MODEL") or None)
        if not model and not os.environ.get("CODEX_MODEL"):
            self.model = _DEFAULT_CODEX_MODEL
        self.binary = (
            binary or os.environ.get("CODEX_BIN") or _DEFAULT_CODEX_BIN
        )
        self.codex_home = (
            codex_home or os.environ.get("CODEX_HOME") or _DEFAULT_CODEX_HOME
        )
        self.key_file = (
            key_file
            or os.environ.get("XINGCHI_API_KEY_FILE")
            or _DEFAULT_XINGCHI_KEY_FILE
        )

    # -- internals ---------------------------------------------------------

    def _api_key(self) -> str | None:
        """Return the Xingchi key from env only.

        The value is used only to populate the subprocess environment;
        it is never logged or returned anywhere.
        """
        return os.environ.get("XINGCHI_API_KEY", "").strip() or None

    def _unavailable_reason(self) -> str | None:
        if not (os.path.isfile(self.binary) and os.access(self.binary, os.X_OK)):
            return "Codex CLI binary is missing or not executable"
        if not os.path.isdir(self.codex_home):
            return "Codex CLI profile directory is missing"
        if self._api_key() is None:
            return "XINGCHI_API_KEY is not set"
        return None

    # -- interface -----------------------------------------------------------

    def available(self) -> bool:
        return self._unavailable_reason() is None

    def analyze(self, prompt: str, timeout_s: float = 180.0) -> dict:
        reason = self._unavailable_reason()
        if reason is not None:
            raise ProviderUnavailable(f"codex: {reason}")

        api_key = self._api_key()
        env = dict(os.environ)
        env["CODEX_HOME"] = self.codex_home
        env["XINGCHI_API_KEY"] = api_key or ""
        # The genuine CLI may shell out to helpers sitting next to it.
        env["PATH"] = (
            os.path.dirname(self.binary) + os.pathsep + env.get("PATH", "")
        )

        wrapped = _CODEX_ANALYSIS_WRAPPER + prompt
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="goldquant-codex-") as workdir:
            cmd = [
                self.binary,
                "exec",
                "--skip-git-repo-check",
                "--sandbox",
                "read-only",
                "--cd",
                workdir,
                "--model",
                self.model,
                wrapped,
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,  # else the CLI blocks on stdin
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=timeout_s,
                    cwd=workdir,
                    env=env,
                )
            except subprocess.TimeoutExpired:
                raise ProviderError(
                    f"codex: CLI timed out after {timeout_s:.0f}s"
                ) from None
            except OSError as exc:
                raise ProviderError(
                    f"codex: failed to launch CLI ({exc.__class__.__name__})"
                ) from None
        latency_ms = int((time.monotonic() - started) * 1000)

        if proc.returncode != 0:
            raise ProviderError(
                f"codex: CLI exited {proc.returncode}"
            )

        text = (proc.stdout or "").strip()
        if not text:
            raise ProviderError("codex: CLI returned empty output")

        return redact_secrets({
            "provider": self.name,
            "model": self.model,
            "text": text,
            "latency_ms": latency_ms,
        })


# ---------------------------------------------------------------------------
# 2) Grok via the official xAI API
# ---------------------------------------------------------------------------


class GrokProvider(Provider):
    """Grok analysis through the official xAI API.

    Configuration:
        XAI_API_KEY:  required; provider is unavailable without it.
        GROK_MODEL:   model name (default ``grok-4``).
        XAI_BASE_URL: optional endpoint override
                      (default ``https://api.x.ai/v1``).
    """

    name = "grok"

    def __init__(self, model: str | None = None) -> None:
        super().__init__(model or os.environ.get("GROK_MODEL") or None)
        if not model and not os.environ.get("GROK_MODEL"):
            self.model = "grok-4"
        self.base_url = (
            os.environ.get("XAI_BASE_URL") or "https://api.x.ai/v1"
        ).rstrip("/")

    def _api_key(self) -> str | None:
        return os.environ.get("XAI_API_KEY", "").strip() or None

    def available(self) -> bool:
        return self._api_key() is not None

    def analyze(self, prompt: str, timeout_s: float = 120.0) -> dict:
        api_key = self._api_key()
        if api_key is None:
            raise ProviderUnavailable("grok: XAI_API_KEY is not set")
        return _chat_completion(
            provider_name=self.name,
            url=f"{self.base_url}/chat/completions",
            api_key=api_key,
            model=self.model,
            prompt=prompt,
            timeout_s=timeout_s,
        )


# ---------------------------------------------------------------------------
# 3) Generic OpenAI-compatible endpoint (Muse / other gateways)
# ---------------------------------------------------------------------------


class GenericAIProvider(Provider):
    """Any OpenAI-compatible chat-completions endpoint.

    The owner can point this at Muse or any compatible gateway by
    setting:

        AI_COMPAT_BASE_URL: e.g. ``https://<gateway>/v1`` (required)
        AI_COMPAT_MODEL:    model name offered by that endpoint (required)
        AI_COMPAT_API_KEY:  bearer key (optional -- some local gateways
                            need none; when set it is sent as the
                            Authorization header and never logged)
        AI_COMPAT_NAME:     registry name (default ``"generic-ai"``)

    Unavailable when base URL or model are not configured.
    """

    def __init__(self, model: str | None = None) -> None:
        super().__init__(model or os.environ.get("AI_COMPAT_MODEL") or None)
        self.name = os.environ.get("AI_COMPAT_NAME") or "generic-ai"
        self.base_url = (
            os.environ.get("AI_COMPAT_BASE_URL") or ""
        ).rstrip("/")

    def _api_key(self) -> str | None:
        return os.environ.get("AI_COMPAT_API_KEY", "").strip() or None

    def available(self) -> bool:
        return bool(self.base_url and self.model)

    def analyze(self, prompt: str, timeout_s: float = 120.0) -> dict:
        if not self.available():
            raise ProviderUnavailable(
                f"{self.name}: AI_COMPAT_BASE_URL / AI_COMPAT_MODEL not set"
            )
        return _chat_completion(
            provider_name=self.name,
            url=f"{self.base_url}/chat/completions",
            api_key=self._api_key(),
            model=self.model,
            prompt=prompt,
            timeout_s=timeout_s,
        )


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


def providers_from_env() -> list[Provider]:
    """Build the provider registry from the current environment.

    Always returns ``[CodexProvider, GrokProvider, GenericAIProvider]``
    in that order; each provider self-reports via ``available()`` /
    ``status()`` whether it is actually configured, so callers can show
    the full registry (with statuses) in the app and simply skip the
    unavailable ones.
    """
    return [CodexProvider(), GrokProvider(), GenericAIProvider()]


def provider_statuses(providers: list[Provider] | None = None) -> list[dict]:
    """Status dicts for the registry (no secrets, API-safe)."""
    if providers is None:
        providers = providers_from_env()
    return [p.status() for p in providers]
