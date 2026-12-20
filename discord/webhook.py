from __future__ import annotations

import os
import re
import time
from typing import Any, Callable

import requests


MAX_CONTENT_LENGTH = 2_000
MAX_EMBED_DESCRIPTION = 4_096
_MAX_RATE_LIMIT_WAIT = 30.0
_WEBHOOK_ENV_VAR = "DISCORD_WEBHOOK_URL"

_WEBHOOK_URL = re.compile(
    r"^https://(?:(?:canary|ptb)\.)?"
    r"discord(?:app)?\.com/api(?:/v\d+)?/webhooks/"
    r"\d+/[A-Za-z0-9_-]+/?$"
)


class DiscordError(RuntimeError):
    """A Discord delivery problem.

    Error messages intentionally never contain the webhook URL or token.
    """


def is_valid_webhook_url(value: str) -> bool:
    """Return True when value looks like a valid Discord webhook URL."""
    return bool(_WEBHOOK_URL.fullmatch(value.strip()))


class DiscordWebhook:
    def __init__(
        self,
        webhook_url: str | None = None,
        *,
        session: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        raw_url = (
            webhook_url
            if webhook_url is not None
            else os.getenv(_WEBHOOK_ENV_VAR)
        )

        self.webhook_url = (raw_url or "").strip()
        self._session = session or requests
        self._sleep = sleep

    @staticmethod
    def _retry_after(response: Any) -> float | None:
        """Extract a non-negative retry delay from a Discord response."""
        value: Any = None

        try:
            value = response.json().get("retry_after")
        except Exception:  # noqa: BLE001
            # Fall back to the HTTP header if the response body is unreadable.
            pass

        if value is None:
            headers = getattr(response, "headers", {})
            value = headers.get("Retry-After")

        try:
            wait = float(value)
        except (TypeError, ValueError):
            return None

        return wait if wait >= 0 else None

    def send(self, content: str) -> None:
        """Send content to the configured Discord webhook."""
        if not isinstance(content, str):
            raise DiscordError("Discord message content must be a string")
        self._post({
            "content": content[:MAX_CONTENT_LENGTH],
            # Prevent @everyone, @here, user, and role mentions.
            "allowed_mentions": {
                "parse": [],
            },
            # Keep source links clickable without expanding large Google News/publisher embeds.
            "flags": 4,
        })

    def send_embed(self, description: str, color: int) -> None:
        """Send the text as one embed whose left bar shows the topic color. The suppress-embeds
        flag is left off (it would hide this embed too); links inside an embed don't unfurl."""
        if not isinstance(description, str) or not description.strip():
            raise DiscordError("Discord embed description must be a non-empty string")
        if type(color) is not int or not 0 <= color <= 0xFFFFFF:
            raise DiscordError("Discord embed color must be an RGB integer")
        self._post({
            "embeds": [{"description": description[:MAX_EMBED_DESCRIPTION], "color": color}],
            "allowed_mentions": {"parse": []},
        })

    def _post(self, payload: dict) -> None:

        if not self.webhook_url:
            raise DiscordError(
                f"{_WEBHOOK_ENV_VAR} is not configured"
            )

        if not is_valid_webhook_url(self.webhook_url):
            raise DiscordError(
                f"{_WEBHOOK_ENV_VAR} is not a Discord webhook URL"
            )

        for attempt in range(2):
            try:
                response = self._session.post(
                    self.webhook_url,
                    json=payload,
                    timeout=20,
                )
            except requests.RequestException as exc:
                # Do not chain the exception because its message may contain
                # the complete webhook URL, including the secret token.
                raise DiscordError(
                    f"Discord request failed ({type(exc).__name__})"
                ) from None

            status_code = getattr(response, "status_code", None)

            if status_code == 429 and attempt == 0:
                wait = self._retry_after(response)

                if wait is None or wait > _MAX_RATE_LIMIT_WAIT:
                    raise DiscordError(
                        "Discord rate limit hit (HTTP 429); not retrying"
                    )

                self._sleep(wait)
                continue

            if status_code == 429:
                raise DiscordError(
                    "Discord rate limit hit (HTTP 429) again after retry"
                )

            if not isinstance(status_code, int) or not 200 <= status_code < 300:
                raise DiscordError(
                    f"Discord returned HTTP {status_code}"
                )

            return
