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
        max_request_tokens: int = 0,
        max_output_tokens: int = 0,
        extra_payload: dict[str, Any] | None = None,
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
        # Per-request token cap (Groq's free tier rejects any single request above its
        # tokens-per-minute limit with HTTP 413). 0 = no cap.
        self.max_request_tokens = max(0, int(max_request_tokens))
        self.max_output_tokens = max(0, int(max_output_tokens))
        self.extra_payload = dict(extra_payload or {})
        self._session = session or requests
        self._sleep = sleep
        self._clock = clock
        self._last_call = 0.0
        self._lock = threading.Lock()
        # Set once a model is out of quota (or missing) so the rest of the run skips it
        # instantly instead of paying for another doomed HTTP round trip.
        self.exhausted = False

    def _pace(self) -> None:
        with self._lock:
            wait = self._last_call + self.min_interval_seconds - self._clock()
            if wait > 0:
                self._sleep(wait)
            self._last_call = self._clock()

    def generate(self, *, system: str, user: str, options: dict[str, Any] | None = None) -> LLMResponse:
        options = options or {}
        if self.max_request_tokens:
            compacted = fit_user_prompt(system, user, self.max_request_tokens - self.max_output_tokens)
            if compacted != user:
                print(f"LLM call: {self.name} request trimmed from {len(user)} to {len(compacted)} chars "
                      f"to fit its {self.max_request_tokens}-token per-request limit")
                user = compacted
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
            "temperature": float(options.get("temperature", 0.2)),
            **self.extra_payload,
        }
        if self.max_output_tokens:
            payload["max_tokens"] = self.max_output_tokens
        headers = {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"}
        if self.exhausted:
            raise LLMUnavailable(f"{self.name} skipped: out of quota earlier this run")

        for attempt in range(2):
            self._pace()
            started = time.monotonic()
            try:
                response = self._session.post(
                    self.endpoint, json=payload, headers=headers, timeout=self.timeout,
                )
            except requests.RequestException as exc:
                print(f"LLM call: {self.name} failed after {time.monotonic() - started:.1f}s ({exc.__class__.__name__})")
                raise LLMUnavailable(f"{self.name} unavailable: {exc.__class__.__name__}") from exc
            print(f"LLM call: {self.name} HTTP {response.status_code} in {time.monotonic() - started:.1f}s")

            if response.status_code == 429:
                retry_after = _retry_after_seconds(response)
                if attempt == 0 and retry_after is not None and retry_after <= self.max_rate_limit_wait:
                    self._sleep(retry_after)
                    continue
                # No usable Retry-After (Gemini reports daily quota this way) or still
                # limited after waiting: treat as spent and let the next model answer.
                self.exhausted = True
            if response.status_code == 404:
                self.exhausted = True  # model id not available to this key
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


# Conservative: English prose runs ~4 characters per token; JSON-heavy prompts fewer.
_CHARS_PER_TOKEN = 3.6
_MIN_LINE = 160
_KEEP_MARKERS = ("--- BEGIN", "--- END", "ARTICLE METADATA", "OUTPUT CONTRACT", "today_utc:", "source:",
                 "source_id:", "source_count:", "TITLE:")


def fit_user_prompt(system: str, user: str, token_budget: int) -> str:
    """Shorten the longest lines of the user prompt (article summaries, history) until the
    whole request fits the budget. Structure lines and delimiters are never touched, so the
    trust boundary and the output contract stay intact. Returns the prompt unchanged if it fits."""
    allowed = int(token_budget * _CHARS_PER_TOKEN) - len(system)
    if token_budget <= 0 or len(user) <= allowed:
        return user
    allowed = max(allowed, 1200)
    lines = user.split("\n")
    excess = len(user) - allowed
    done: set[int] = set()  # lines already cut to the floor are never cut again
    while excess > 0:
        candidates = [(len(line), index) for index, line in enumerate(lines)
                      if index not in done and len(line) > _MIN_LINE + len(" [...]")
                      and not line.lstrip().startswith(_KEEP_MARKERS)]
        if not candidates:
            break
        length, index = max(candidates)
        cut_to = max(_MIN_LINE, length - excess - len(" [...]"))
        lines[index] = lines[index][:cut_to].rstrip() + " [...]"
        if cut_to == _MIN_LINE:
            done.add(index)
        saved = length - len(lines[index])
        if saved <= 0:
            done.add(index)
            continue
        excess -= saved
    return "\n".join(lines)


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


# Free-tier Gemini quotas are per MODEL, so chaining models multiplies the daily budget.
# Smartest first; each one hands off when its daily quota runs out. Seconds between calls
# keep each model under its requests-per-minute (and, for Gemma, tokens-per-minute) cap.
DEFAULT_GEMINI_CHAIN = (
    ("gemini-3.8-flash", 12.5),       # best quality, ~20/day free
    ("gemini-3.6-flash", 12.5),       # ~20/day
    ("gemini-3-flash", 12.5),         # ~20/day
    ("gemini-3.5-flash-lite", 4.5),   # ~500/day
    ("gemini-3.1-flash-lite", 4.5),   # ~500/day
)
# Last resort: huge daily allowance, low tokens-per-minute, so it is paced slowly.
DEFAULT_GEMMA_CHAIN = (("gemma-4-31b-it", 30.0), ("gemma-4-26b-it", 30.0))


def build_provider_from_env(
    *,
    timeout: float,
    fallback: LLMProvider | None = None,
    session: Any | None = None,
    log: Callable[[str], None] = print,
) -> LLMProvider:
    """Gemini model chain, then Groq, then Gemma, then the optional local fallback."""
    providers: list[LLMProvider] = []
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    endpoint = os.getenv("GEMINI_ENDPOINT", GEMINI_ENDPOINT)

    def gemini(chain):
        for model, interval in chain:
            providers.append(OpenAICompatibleProvider(
                name=f"gemini/{model}", endpoint=endpoint, api_key=gemini_key, model=model,
                # Gemini 429s are usually daily quota: hand off to the next model rather
                # than sitting on a long Retry-After.
                timeout=timeout, min_interval_seconds=interval, max_rate_limit_wait=10.0,
                session=session,
            ))

    if gemini_key:
        override = os.getenv("GEMINI_MODELS", "").strip()
        chain = (
            tuple((m.strip(), 12.5) for m in override.split(",") if m.strip())
            if override else DEFAULT_GEMINI_CHAIN
        )
        available = _list_gemini_models(gemini_key, session=session, timeout=min(timeout, 20.0))
        gemini(_resolve_chain(chain, available, log))
    if groq_key:
        providers.append(OpenAICompatibleProvider(
            name="groq",
            endpoint=os.getenv("GROQ_ENDPOINT", GROQ_ENDPOINT),
            api_key=groq_key,
            model=os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL).strip() or DEFAULT_GROQ_MODEL,
            timeout=timeout,
            # Groq's free tier caps tokens per minute; our prompts are large, so pace hard
            # and wait out a 429 rather than failing the item.
            min_interval_seconds=float(os.getenv("GROQ_MIN_INTERVAL", "15")),
            max_rate_limit_wait=20.0,
            # Free tier: 8,000 tokens per minute, and one bigger request is refused outright
            # (HTTP 413). Our system prompt alone is ~5,000, so trim the article/history part
            # and cap the answer. gpt-oss "thinks" before answering; keep that short too.
            max_request_tokens=int(os.getenv("GROQ_MAX_REQUEST_TOKENS", "7800")),
            max_output_tokens=int(os.getenv("GROQ_MAX_OUTPUT_TOKENS", "1600")),
            extra_payload=({"reasoning_effort": "low"}
                           if (os.getenv("GROQ_MODEL", DEFAULT_GROQ_MODEL) or "").startswith("openai/gpt-oss")
                           else None),
            session=session,
        ))
    if gemini_key and not os.getenv("GEMINI_MODELS", "").strip():
        available = _list_gemini_models(gemini_key, session=session, timeout=min(timeout, 20.0))
        gemini(_resolve_chain(DEFAULT_GEMMA_CHAIN, available, log, required=False))
    if fallback is not None:
        providers.append(fallback)
    if not providers:
        raise ValueError("no LLM provider configured: set GEMINI_API_KEY and/or GROQ_API_KEY")
    log("LLM chain: " + " -> ".join(getattr(p, "name", type(p).__name__) for p in providers))
    return providers[0] if len(providers) == 1 else FailoverProvider(providers)


_MODEL_LIST_CACHE: dict[str, set[str] | None] = {}


def _list_gemini_models(api_key: str, *, session: Any | None, timeout: float) -> set[str] | None:
    """Model ids this key can use, or None if the list could not be fetched."""
    if api_key in _MODEL_LIST_CACHE:
        return _MODEL_LIST_CACHE[api_key]
    url = os.getenv("GEMINI_ENDPOINT", GEMINI_ENDPOINT).rsplit("/chat/completions", 1)[0] + "/models"
    result: set[str] | None = None
    try:
        response = (session or requests).get(
            url, headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout,
        )
        if response.status_code == 200:
            result = {
                str(item.get("id", "")).removeprefix("models/")
                for item in response.json().get("data", [])
                if isinstance(item, dict)
            } - {""}
    except (requests.RequestException, ValueError, AttributeError):
        result = None
    _MODEL_LIST_CACHE[api_key] = result
    return result


def _resolve_chain(chain, available, log, *, required: bool = True):
    """Keep wanted models that exist; accept a suffixed id (e.g. "-preview") for a missing one."""
    if available is None:
        return chain if required else ()  # cannot verify: try the core chain as written
    resolved = []
    for model, interval in chain:
        if model in available:
            resolved.append((model, interval))
            continue
        variants = sorted(m for m in available if m.startswith(model + "-") and "tts" not in m
                          and "image" not in m and "live" not in m)
        if variants:
            resolved.append((variants[0], interval))
        else:
            log(f"LLM chain: {model} not available to this key; skipped")
    return tuple(resolved)


def hosted_provider_configured() -> bool:
    return bool(os.getenv("GEMINI_API_KEY", "").strip() or os.getenv("GROQ_API_KEY", "").strip())


def _retry_after_seconds(response: Any) -> float | None:
    value = getattr(response, "headers", {}).get("retry-after") if hasattr(response, "headers") else None
    if value is None:
        return None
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
