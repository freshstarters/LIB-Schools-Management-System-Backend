"""Fail-closed, provider-agnostic LLM adapter supporting Gemini, OpenAI, and Anthropic."""

from dataclasses import dataclass
import logging
import time

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 25
SUPPORTED_PROVIDERS = frozenset({"gemini", "openai", "anthropic"})

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
OPENAI_CHAT_URL = "https://api.openai.com/v1/chat/completions"
ANTHROPIC_MESSAGES_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"


class AiNotConfiguredError(RuntimeError):
    """Raised when AI_PROVIDER, AI_API_KEY, or AI_MODEL is missing or unsupported."""


class AiProviderError(RuntimeError):
    """Raised when the configured upstream LLM provider fails or returns invalid data."""


@dataclass(frozen=True)
class AiCompletionResult:
    """Normalized completion payload returned by any configured LLM provider."""

    text: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    total_tokens: int
    latency_ms: int


def ai_provider():
    """Return normalized configured AI provider key, or empty string."""
    raw = str(getattr(settings, "AI_PROVIDER", "") or "").strip().lower()
    if raw in {"gemini", "google", "google_gemini", "google-gemini"}:
        return "gemini"
    if raw in {"openai", "open_ai"}:
        return "openai"
    if raw in {"anthropic", "claude"}:
        return "anthropic"
    return ""


def ai_model():
    """Return configured AI model identifier with blank fallback."""
    return str(getattr(settings, "AI_MODEL", "") or "").strip()


def _ai_api_key():
    return str(getattr(settings, "AI_API_KEY", "") or "").strip()


def ai_configured():
    """Return True only when provider, API key, and model are all configured."""
    return bool(ai_provider() in SUPPORTED_PROVIDERS and _ai_api_key() and ai_model())


def generate_completion(
    *,
    system_prompt,
    messages,
    max_tokens=900,
    temperature=0.3,
):
    """Call the configured LLM provider. Fails closed with AiNotConfiguredError when unconfigured."""
    if not ai_configured():
        raise AiNotConfiguredError(
            "AI Assist is not configured. Set AI_PROVIDER, AI_API_KEY, and AI_MODEL."
        )

    provider = ai_provider()
    model = ai_model()
    api_key = _ai_api_key()
    normalized_messages = _normalize_messages(messages)
    if not normalized_messages:
        raise ValueError("At least one message is required.")

    started = time.monotonic()
    try:
        if provider == "gemini":
            text, in_tok, out_tok, total_tok = _call_gemini(
                api_key=api_key,
                model=model,
                system_prompt=system_prompt,
                messages=normalized_messages,
                max_tokens=max_tokens,
                temperature=temperature,
            )
        elif provider == "openai":
            text, in_tok, out_tok, total_tok = _call_openai(
                api_key=api_key,
                model=model,
                system_prompt=system_prompt,
                messages=normalized_messages,
                max_tokens=max_tokens,
                temperature=temperature,
            )
        elif provider == "anthropic":
            text, in_tok, out_tok, total_tok = _call_anthropic(
                api_key=api_key,
                model=model,
                system_prompt=system_prompt,
                messages=normalized_messages,
                max_tokens=max_tokens,
                temperature=temperature,
            )
        else:
            raise AiNotConfiguredError(f"Unsupported AI provider: {provider}")
    except AiProviderError:
        raise
    except requests.RequestException as exc:
        logger.warning("ai provider request failed provider=%s model=%s", provider, model)
        raise AiProviderError(f"AI provider request failed ({provider}).") from exc

    latency_ms = max(1, int(round((time.monotonic() - started) * 1000)))
    cleaned = (text or "").strip()
    if not cleaned:
        raise AiProviderError(f"AI provider ({provider}) returned an empty response.")

    return AiCompletionResult(
        text=cleaned,
        provider=provider,
        model=model,
        input_tokens=max(0, int(in_tok or 0)),
        output_tokens=max(0, int(out_tok or 0)),
        total_tokens=max(0, int(total_tok or (int(in_tok or 0) + int(out_tok or 0)))),
        latency_ms=latency_ms,
    )


def _normalize_messages(messages):
    normalized = []
    for item in messages or ():
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "user").strip().lower()
        if role not in {"user", "assistant"}:
            role = "user"
        content = str(item.get("content") or "").strip()
        if content:
            normalized.append({"role": role, "content": content})
    return normalized


def _call_gemini(*, api_key, model, system_prompt, messages, max_tokens, temperature):
    url = f"{GEMINI_API_BASE}/{model}:generateContent"
    contents = [
        {
            "role": "model" if msg["role"] == "assistant" else "user",
            "parts": [{"text": msg["content"]}],
        }
        for msg in messages
    ]
    payload = {
        "contents": contents,
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
        },
    }
    if system_prompt:
        payload["system_instruction"] = {"parts": [{"text": system_prompt}]}

    response = requests.post(
        url,
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    if response.status_code >= 400:
        raise AiProviderError(f"Gemini HTTP {response.status_code}")

    data = _safe_json(response)
    candidates = data.get("candidates") if isinstance(data, dict) else None
    text = ""
    if isinstance(candidates, list) and candidates:
        parts = candidates[0].get("content", {}).get("parts", [])
        if isinstance(parts, list):
            text = "".join(str(part.get("text") or "") for part in parts if isinstance(part, dict))
    usage = data.get("usageMetadata") if isinstance(data, dict) else {}
    usage = usage if isinstance(usage, dict) else {}
    in_tok = int(usage.get("promptTokenCount") or 0)
    out_tok = int(usage.get("candidatesTokenCount") or 0)
    total_tok = int(usage.get("totalTokenCount") or (in_tok + out_tok))
    return text, in_tok, out_tok, total_tok


def _call_openai(*, api_key, model, system_prompt, messages, max_tokens, temperature):
    api_messages = []
    if system_prompt:
        api_messages.append({"role": "system", "content": system_prompt})
    api_messages.extend(messages)

    response = requests.post(
        OPENAI_CHAT_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": api_messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        },
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    if response.status_code >= 400:
        raise AiProviderError(f"OpenAI HTTP {response.status_code}")

    data = _safe_json(response)
    choices = data.get("choices") if isinstance(data, dict) else None
    text = ""
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message") or {}
        if isinstance(message, dict):
            text = str(message.get("content") or "")
    usage = data.get("usage") if isinstance(data, dict) else {}
    usage = usage if isinstance(usage, dict) else {}
    in_tok = int(usage.get("prompt_tokens") or 0)
    out_tok = int(usage.get("completion_tokens") or 0)
    total_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
    return text, in_tok, out_tok, total_tok


def _call_anthropic(*, api_key, model, system_prompt, messages, max_tokens, temperature):
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "messages": messages,
    }
    if system_prompt:
        payload["system"] = system_prompt

    response = requests.post(
        ANTHROPIC_MESSAGES_URL,
        headers={
            "x-api-key": api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    if response.status_code >= 400:
        raise AiProviderError(f"Anthropic HTTP {response.status_code}")

    data = _safe_json(response)
    content_blocks = data.get("content") if isinstance(data, dict) else None
    text = ""
    if isinstance(content_blocks, list):
        text = "".join(
            str(block.get("text") or "")
            for block in content_blocks
            if isinstance(block, dict) and block.get("type") == "text"
        )
    usage = data.get("usage") if isinstance(data, dict) else {}
    usage = usage if isinstance(usage, dict) else {}
    in_tok = int(usage.get("input_tokens") or 0)
    out_tok = int(usage.get("output_tokens") or 0)
    return text, in_tok, out_tok, in_tok + out_tok


def _safe_json(response):
    try:
        return response.json()
    except ValueError:
        return {}
