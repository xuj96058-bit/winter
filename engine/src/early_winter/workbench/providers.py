"""Provider choices and isolated credentials, matching the News workbench.

Model choices mirror the user's News configuration, not an availability check.
Selecting a provider/model never sends a request. Endpoints cannot be supplied
by an experiment, a model response, or a user-entered model ID.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import re
from urllib.parse import urlsplit


class ProviderConfigurationError(ValueError):
    """A configuration error suitable for displaying without credentials."""


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    base_url: str
    models: tuple[str, ...]
    key_env: str

    @property
    def endpoint(self) -> str:
        if self.id == "anthropic":
            return self.base_url
        return self.base_url.rstrip("/") + "/chat/completions"


PROVIDERS = {
    "deepseek": Provider("deepseek", "DeepSeek", "https://api.deepseek.com",
                         ("deepseek-v4-pro", "deepseek-flash"), "DEEPSEEK_API_KEY"),
    "openai": Provider("openai", "OpenAI", "https://api.openai.com/v1",
                       ("gpt-6.1-sol", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra",
                        "gpt-6-sol", "gpt-6-luna"), "OPENAI_API_KEY"),
    "xai": Provider("xai", "xAI / Grok", "https://api.x.ai/v1",
                    ("grok-4.7", "grok-4.6", "grok-4.5", "grok-4.3"), "XAI_API_KEY"),
    "anthropic": Provider("anthropic", "Anthropic / Claude", "https://api.anthropic.com/v1/messages",
                          ("claude-sonnet-5", "claude-sonnet-5-5", "claude-opus-5-5",
                           "claude-haiku-5-5", "claude-fable-5-2", "claude-haiku-4-5"), "ANTHROPIC_API_KEY"),
    "gemini": Provider("gemini", "Google / Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/",
                       ("gemini-3.8-flash", "gemini-4-neon", "gemini-4-hydrogen",
                        "gemini-4-carbon", "gemini-4-argon"), "GEMINI_API_KEY"),
    "openrouter": Provider("openrouter", "OpenRouter", "https://openrouter.ai/api/v1",
                           ("deepseek/deepseek-v4-pro", "deepseek/deepseek-v4-pro-0813",
                            "deepseek/deepseek-v4.1-flash", "openai/gpt-6.2-sol", "openai/gpt-6.2-astra",
                            "openai/gpt-6.1-terra", "openai/gpt-6.1-sol", "x-ai/grok-4.7", "anthropic/claude-sonnet-5.5",
                            "anthropic/claude-opus-5.5", "anthropic/claude-haiku-5.5",
                            "anthropic/claude-fable-5.2", "anthropic/claude-sonnet-5",
                            "google/gemini-4-neon", "google/gemini-4-hydrogen", "google/gemini-4-carbon",
                            "google/gemini-4-argon", "google/gemini-3.8-flash"), "OPENROUTER_API_KEY"),
}


def get_provider(provider_id: str) -> Provider:
    try:
        return PROVIDERS[provider_id]
    except (KeyError, TypeError):
        raise ProviderConfigurationError("請選擇支援的 AI 服務商。") from None


def _legacy_endpoint_host() -> str | None:
    configured = os.getenv("OPENAI_BASE_URL", "").strip()
    if not configured:
        return None
    try:
        parsed = urlsplit(configured)
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443):
            return "unrecognized"
        return parsed.hostname or "unrecognized"
    except ValueError:
        return "unrecognized"


def provider_environment_key(provider_id: str) -> str:
    """Use a provider's own key; preserve News's isolated legacy DeepSeek setup."""
    provider = get_provider(provider_id)
    key = os.getenv(provider.key_env, "").strip()
    legacy_host = _legacy_endpoint_host()
    if legacy_host is None:
        owner = os.getenv("LLM_PROVIDER", "").strip().lower()
        owner = owner if owner in {"openai", "deepseek"} else "openai"
    else:
        owner = {"api.openai.com": "openai", "api.deepseek.com": "deepseek"}.get(legacy_host)
    if provider_id == "openai":
        return key if owner == "openai" else ""
    if key:
        return key
    if provider_id == "deepseek" and owner == "deepseek":
        return os.getenv("OPENAI_API_KEY", "").strip()
    return ""


def validate_provider_model(provider_id: str, model: str) -> str:
    get_provider(provider_id)
    if not isinstance(model, str):
        raise ProviderConfigurationError("請填入所選服務商的有效模型 ID。")
    model = model.strip()
    prefixes = {
        "deepseek": r"deepseek-", "openai": r"(?:gpt-|chatgpt-|o[1-9](?:-|$)|ft:(?:gpt-|o[1-9](?:-|:)))",
        "xai": r"grok-", "anthropic": r"claude-", "gemini": r"gemini-",
    }
    if provider_id == "openrouter":
        valid = len(model) <= 200 and re.fullmatch(r"~?[A-Za-z0-9][A-Za-z0-9_-]{0,79}/[A-Za-z0-9][A-Za-z0-9._:-]{0,159}", model)
    else:
        valid = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}", model) and re.match(prefixes[provider_id], model)
    if not valid:
        raise ProviderConfigurationError("請填入所選服務商的有效模型 ID；OpenRouter 需包含發行者／模型名稱。")
    return model
