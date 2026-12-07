from __future__ import annotations

import time

from discord.digest import format_weekly_digest_parts
from intelligence.forecasts import format_scorecard
from discord.publisher import settings_from_env
from discord.webhook import DiscordError, DiscordWebhook
from storage.delivery_history import JsonDeliveryHistory, DeliveryHistoryError
from storage.intelligence_state import JsonIntelligenceState, IntelligenceStateError


def main() -> None:
    try:
        webhook_url = settings_from_env().webhook_url
    except ValueError as exc:
        raise SystemExit(f"Weekly digest refused: {exc}") from exc
    if not webhook_url:
        raise SystemExit("Weekly digest refused: DISCORD_WEBHOOK_URL is not set")

    try:
        history = JsonDeliveryHistory().load()
    except DeliveryHistoryError as exc:
        raise SystemExit(f"Weekly digest refused: {exc}") from exc

    try:
        intelligence_state = JsonIntelligenceState().load()
    except IntelligenceStateError as exc:
        raise SystemExit(f"Weekly digest refused: {exc}") from exc

    intelligence_events = list(intelligence_state.get("events", {}).values())
    parts = format_weekly_digest_parts(
        history, intelligence_events=intelligence_events,
        scorecard_lines=format_scorecard(intelligence_state),
    )
    webhook = DiscordWebhook(webhook_url)
    for index, message in enumerate(parts, start=1):
        print(message)
        try:
            webhook.send(message)
        except DiscordError as exc:
            raise SystemExit(f"Weekly digest post failed on part {index}/{len(parts)}: {exc}") from exc
        if index < len(parts):
            time.sleep(1.5)  # keep message order and stay well under webhook rate limits

    print(f"Weekly digest: posted in {len(parts)} message(s)")


if __name__ == "__main__":
    main()
