"""AI analysis layer for gold-quant-app.

External AI systems are reached ONLY through the provider abstraction
in :mod:`app.ai.providers`:

* ``CodexProvider``      -- genuine Codex CLI (Xingchi relay), analysis
  only, read-only sandbox; the relay's client policy is never spoofed.
* ``GrokProvider``       -- official xAI API, key from ``XAI_API_KEY``.
* ``GenericAIProvider``  -- any OpenAI-compatible endpoint (Muse or
  another gateway), configured via ``AI_COMPAT_*`` env vars.

Providers that are not configured report ``available() == False`` and
raise :class:`ProviderUnavailable` from ``analyze()`` instead of
crashing the caller.  AI output is analysis/advice only -- orders in
this app always pass through the risk manager regardless of what any
AI says.
"""

from .providers import (
    CodexProvider,
    GenericAIProvider,
    GrokProvider,
    Provider,
    ProviderError,
    ProviderUnavailable,
    provider_statuses,
    providers_from_env,
)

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
