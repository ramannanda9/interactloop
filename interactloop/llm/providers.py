"""Build an agent-harness LLM client from a provider name.

Same providers and auth conventions as agent-harness:
  anthropic     ANTHROPIC_API_KEY
  openai        OPENAI_API_KEY
  claude-code   subscription OAuth  (python -m harness.cli login claude-code)
  openai-codex  subscription OAuth  (python -m harness.cli login openai-codex)
  auto          first of the above that is configured
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

PROVIDERS = ("anthropic", "openai", "claude-code", "openai-codex")
LOGIN_HINT = "python -m harness.cli login {provider}"


def _auth_file(env_var: str) -> Path:
    """Provider-specific override, else agent-harness's own default (which honors
    AGENT_HARNESS_AUTH_FILE), so both tools always read the same credentials."""
    if os.environ.get(env_var):
        return Path(os.environ[env_var]).expanduser()
    try:
        from harness.llm.auth import default_auth_file

        return Path(default_auth_file()).expanduser()
    except ImportError:
        default = os.environ.get("AGENT_HARNESS_AUTH_FILE", "~/.agent-harness/auth/auth.json")
        return Path(default).expanduser()


def auth_error_hint(exc: BaseException) -> str | None:
    """Turn agent-harness OAuth failures into an actionable message (or None)."""
    text = str(exc)
    if "OAuth" not in text and "auth.json" not in text:
        return None
    provider = "openai-codex" if "Codex" in text or "openai" in text.lower() else "claude-code"
    reason = "expired" if "expired" in text or "invalid_grant" in text else "isn't valid"
    return (
        f"Your {provider} login {reason}. Run `{LOGIN_HINT.format(provider=provider)}` "
        "in a terminal, then restart `interactloop serve` (the client caches credentials)."
    )


class ProviderError(RuntimeError):
    pass


def _require_harness() -> None:
    try:
        import harness  # noqa: F401
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise ProviderError("agent-harness is not installed: pip install -e '.[agent]'") from exc


def detect_provider() -> str | None:
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    if _auth_file("CLAUDE_CODE_AUTH_FILE").exists():
        return "claude-code"
    return None


def build_llm(provider: str = "auto", model: str | None = None) -> tuple[Any, str]:
    """Return (llm_client, label). The client follows the harness `complete()` contract."""
    _require_harness()
    if provider == "auto":
        detected = detect_provider()
        if detected is None:
            raise ProviderError(
                "No LLM configured. Set ANTHROPIC_API_KEY or OPENAI_API_KEY, or run "
                "`python -m harness.cli login claude-code`."
            )
        provider = detected

    if provider == "anthropic":
        from harness.llm.anthropic import AnthropicLLM

        model = model or os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
        return AnthropicLLM(model=model), f"anthropic:{model}"

    if provider == "openai":
        from harness.llm.openai import OpenAILLM

        model = model or os.environ.get("OPENAI_MODEL", "gpt-6.1-sol")
        return OpenAILLM(model=model), f"openai:{model}"

    if provider == "claude-code":
        from harness.llm.claude_code import ClaudeCodeLLM

        auth = _auth_file("CLAUDE_CODE_AUTH_FILE")
        model = model or os.environ.get("CLAUDE_CODE_MODEL", "claude-sonnet-5-5")
        return ClaudeCodeLLM(model=model, auth_file=auth), f"claude-code:{model}"

    if provider == "openai-codex":
        from harness.llm.openai_codex import OpenAICodexLLM

        auth = _auth_file("OPENAI_CODEX_AUTH_FILE")
        model = model or os.environ.get("OPENAI_CODEX_MODEL", "gpt-6.1-sol")
        return OpenAICodexLLM(model=model, auth_file=auth), f"openai-codex:{model}"

    raise ProviderError(f"unknown provider {provider!r}; choose from {PROVIDERS} or 'auto'")
