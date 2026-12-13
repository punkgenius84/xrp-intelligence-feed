"""Catch-up window: never lose stories to the age cutoff because the bot or the AI was down.

Normally only items from the last DISCORD_MAX_AGE_DAYS (3) are posted. If the bot did not
run (GitHub or the cron trigger down) or every AI provider was unavailable, items from that
gap would age past the cutoff before the bot could handle them. This module remembers two
times in intelligence state:

  last_run_at      a live run that completed (dry runs never save state)
  last_ai_ok_at    a live run in which the AI was reachable (no "all providers unavailable")

The cutoff then reaches back to cover everything since the earlier of the two, plus the
normal window, capped at CATCH_UP_MAX_DAYS so a long outage can't flood the channel.
Per-run post limits and the durable outbox still pace the catch-up.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable

CATCH_UP_MAX_DAYS = 14.0
HEALTH_KEY = "run_health"
# A normal gap between runs (30 min, or a skipped run) is not an outage.
OUTAGE_THRESHOLD_HOURS = 2.0
_AI_DOWN_MARKER = "all LLM providers unavailable"


def _parse(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def effective_max_age_days(base_days: float, state: dict | None, *, now: datetime | None = None,
                           log=print) -> float:
    """The age cutoff for this run: the normal window, widened to cover any outage."""
    if base_days <= 0 or not isinstance(state, dict):
        return base_days
    health = state.get(HEALTH_KEY)
    if not isinstance(health, dict):
        return base_days
    current = now or datetime.now(timezone.utc)
    anchors = [stamp for stamp in (_parse(health.get("last_run_at")), _parse(health.get("last_ai_ok_at")))
               if stamp is not None]
    if not anchors:
        return base_days
    anchor = min(anchors)
    gap_hours = (current - anchor).total_seconds() / 3600
    if gap_hours < OUTAGE_THRESHOLD_HOURS:
        return base_days
    widened = min(CATCH_UP_MAX_DAYS, base_days + gap_hours / 24)
    if widened > base_days:
        reason = ("the AI was unavailable" if _parse(health.get("last_ai_ok_at")) == anchor
                  else "no live run completed")
        log(f"Catch-up: {reason} since {anchor:%Y-%m-%d %H:%M} UTC ({gap_hours:.1f}h); "
            f"age cutoff widened from {base_days:g} to {widened:.1f} days so stories from the gap still post")
    return widened


def record_run_health(state: dict | None, failures: Iterable[str], *, attempted: int,
                      now: datetime | None = None) -> None:
    """Call once per live run after enrichment. AI counts as ok unless it was tried and all
    providers were unavailable for some item."""
    if not isinstance(state, dict):
        return
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    health = state.setdefault(HEALTH_KEY, {})
    health["last_run_at"] = stamp
    ai_down = any(_AI_DOWN_MARKER in str(failure) for failure in failures)
    if not ai_down:
        health["last_ai_ok_at"] = stamp
    elif "ai_down_since" not in health:
        health["ai_down_since"] = stamp
    if not ai_down:
        health.pop("ai_down_since", None)
    health["last_attempted"] = int(attempted)
