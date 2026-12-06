"""Hosted, free-tier-friendly LLM providers with automatic failover.

Both Google Gemini and Groq expose an OpenAI-compatible chat-completions API, so one
small adapter covers them. ``FailoverProvider`` tries each configured provider in
order: if Gemini is rate limited or down, Groq answers; if both are unavailable the
caller sees ``LLMUnavailable`` exactly as it did with the local Ollama provider.

API keys come only from environment variables (GitHub Actions secrets):
  GEMINI_API_KEY  -> Gemini (primary)
  GROQ_API_KEY    -> Groq (fallback)
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable, Sequence

import requests

from .base import LLMInvalidResponse, LLMProvider, LLMResponse, LLMUnavailable


GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
GROQ_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_GEMINI_MODEL = "gemini-flash-latest"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"


class OpenAICompatibleProvider:
    """Minimal OpenAI-style chat client. Failure is explicit; callers decide how to degrade."""

    def __init__(
        self,
        *,
        name: str,
        endpoint: str,
        api_key: str,
        model: str,
        timeout: float = 120.0,
        min_interval_seconds: float = 0.0,
        max_rate_limit_wait: float = 30.0,
        session: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        if not api_key.strip():
            raise ValueError(f"{name} API key is empty")
        self.name = name
        self.endpoint = endpoint
        self._api_key = api_key.strip()
        self.model = model
        self.timeout = timeout
        # Free tiers cap requests per minute; pace calls instead of burning retries on 429s.
        self.min_interval_seconds = max(0.0, min_interval_seconds)
        self.max_rate_limit_wait = max_rate_limit_wait
        self._session = session or requests
        self._sleep = sleep
        self._clock = clock
        self._last_call = 0.0
        self._lock = threading.Lock()

    def _pace(self) -> None:
        with self._lock:
            wait = self._last_call + self.min_interval_seconds - self._clock()
            if wait > 0:
                self._sleep(wait)
            self._last_call = self._clock()

    def generate(self, *, system: str, user: str, options: dict[str, Any] | None = None) -> LLMResponse:
        options = options or {}
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
            "temperature": float(options.get("temperature", 0.2)),
        }
        headers = {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}

        for attempt in range(2):
            self._pace()
            try:
                response = self._session.post(
                    self.endpoint, json=payload, headers=headers, timeout=self.timeout,
                )
            except requests.RequestException as exc:
                raise LLMUnavailable(f"{self.name} unavailable: {exc.__class__.__name__}") from exc

            if response.status_code == 429 and attempt == 0:
                retry_after = _retry_after_seconds(response)
                if retry_after is not None and retry_after <= self.max_rate_limit_wait:
                    self._sleep(retry_after)
                    continue
            if response.status_code != 200:
                # Never echo the response body: it can contain request details.
                raise LLMUnavailable(f"{self.name} returned HTTP {response.status_code}")
            break

        try:
            body = response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            raise LLMInvalidResponse(f"{self.name} returned invalid JSON") from exc
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMInvalidResponse(f"{self.name} response had no message content") from exc
        if not isinstance(content, str) or not content.strip():
            raise LLMInvalidResponse(f"{self.name} response had empty message content")
        return LLMResponse(content=_strip_code_fence(content), model=f"{self.name}:{body.get('model') or self.model}")


class FailoverProvider:
    """Try providers in order. Only availability failures fail over; bad output does not."""

    def __init__(self, providers: Sequence[LLMProvider]):
        if not providers:
            raise ValueError("FailoverProvider needs at least one provider")
        self.providers = list(providers)

    def generate(self, *, system: str, user: str, options: dict[str, Any] | None = None) -> LLMResponse:
        errors: list[str] = []
        for provider in self.providers:
            try:
                return provider.generate(system=system, user=user, options=options)
            except LLMUnavailable as exc:
                errors.append(str(exc))
        raise LLMUnavailable("all LLM providers unavailable: " + "; ".join(errors))


def build_provider_from_env(*, timeout: float, fallback: LLMProvider | None = None) -> LLMProvider:
    """Gemini first, then Groq, then the optional local fallback (Ollama)."""
    providers: list[LLMProvider] = []
    gemini_key = os.getenv("GEMINI_API_KEY", "")
    if gemini_key.strip():
        providers.append(OpenAICompatibleProvider(
            name="gemini",
            endpoint=os.getenv("GEMINI_ENDPOINT", GEMINI_ENDPOINT),
            api_key=gemini_key,
            model=os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL,
            timeout=timeout,
            # ~10 requests/minute is the usual Gemini free-tier ceiling.
            min_interval_seconds=float(os.getenv("GEMINI_MIN_INTERVAL", "6.5")),
            max_rate_limit_wait=60.0,
        ))
    groq_key = os.getenv("GROQ_API_KEY", "")
    if groq_key.strip():
        providers.append(OpenAICompatibleProvider(
            name="groq",
            endpoint=os.getenv("GROQ_ENDPOINT", GROQ_ENDPOINT),
            api_key=groq_key,
            model=os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL).strip() or DEFAULT_GROQ_MODEL,
            timeout=timeout,
            # Groq's free tier caps tokens per minute; our prompts are large, so pace hard
            # and wait out a 429 rather than failing the item.
            min_interval_seconds=float(os.getenv("GROQ_MIN_INTERVAL", "15")),
            max_rate_limit_wait=65.0,
        ))
    if fallback is not None:
        providers.append(fallback)
    if not providers:
        raise ValueError("no LLM provider configured: set GEMINI_API_KEY and/or GROQ_API_KEY")
    return providers[0] if len(providers) == 1 else FailoverProvider(providers)


def hosted_provider_configured() -> bool:
    return bool(os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("GROQ_API_KEY", "").strip())


def _retry_after_seconds(response: Any) -> float | None:
    value = getattr(response, "headers", {}).get("retry-after") if hasattr(response, "headers") else None
    if value is None:
        return 10.0
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


def _strip_code_fence(content: str) -> str:
    text = content.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    return text.strip()
