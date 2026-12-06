"""Long-memory storylines: link developments across days and across companies.

The prior-event matcher only connects stories that share a named entity, so
"Ripple goes quantum-safe" and "Binance launches post-quantum upgrade" never met.
Storylines fix that: the analyst sees the active storyline names and tags each new
development with one (reusing the exact name, or opening a new one). Each event then
carries a short recap of earlier developments in the same storyline for Discord.

State lives in intelligence state under "storylines" and is bounded.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any

MAX_STORYLINES = 60
MAX_EVENTS_PER_STORYLINE = 25
ACTIVE_DAYS = 45
CONTEXT_STORYLINES = 15


def storyline_slug(name: str) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", str(name).casefold()))[:80]


def _date(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _short_day(value: str) -> str:
    parsed = _date(value)
    return parsed.strftime("%b %-d") if parsed else str(value)[:10]


def _active(storylines: dict, now: datetime) -> list[dict]:
    cutoff = now - timedelta(days=ACTIVE_DAYS)
    rows = []
    for record in storylines.values():
        if not isinstance(record, dict) or not record.get("events"):
            continue
        last = _date(record.get("last_seen", ""))
        if last and last >= cutoff:
            rows.append(record)
    rows.sort(key=lambda r: r.get("last_seen", ""), reverse=True)
    return rows


def format_storyline_context(storylines: dict | None, *, now: datetime | None = None) -> str:
    """Prompt block listing active storylines so the analyst can reuse exact names."""
    if not isinstance(storylines, dict) or not storylines:
        return ""
    now = now or datetime.now(timezone.utc)
    rows = _active(storylines, now)[:CONTEXT_STORYLINES]
    if not rows:
        return ""
    lines = ["ACTIVE STORYLINES (earlier tracked developments; reuse a name exactly if this development continues it):"]
    for record in rows:
        events = record["events"]
        latest = "; ".join(
            f"{event.get('summary', '')[:140]} ({str(event.get('date', ''))[:10]})"
            for event in events[-3:][::-1]
        )
        lines.append(
            f'- "{record["name"]}" ({len(events)} development(s), {str(record.get("first_seen", ""))[:10]}'
            f' to {str(record.get("last_seen", ""))[:10]}). Latest: {latest}'
        )
    return "\n".join(lines)


_GENERIC_WORDS = {
    "crypto", "cryptocurrency", "digital", "asset", "assets", "market", "markets", "security",
    "securities", "regulation", "regulatory", "news", "update", "updates", "industry", "global",
    "us", "u", "s", "the", "and", "of", "for", "in", "on", "new", "policy", "sector", "finance",
    "financial", "institutional", "adoption", "growth", "risk", "risks", "pressure", "push",
}


def storyline_fits(storylines: dict, name: str, text: str) -> bool:
    """Guard against the analyst reusing an existing storyline that doesn't fit.

    Seen live: a Treasury-bill story was filed under "Post-quantum crypto security".
    Reusing an existing storyline requires at least one distinctive word of its name
    (not "crypto", "market", "security"...) to appear in the development's own text.
    New storyline names are always accepted.
    """
    slug = storyline_slug(name)
    if slug not in storylines:
        return True
    words = {w for w in re.findall(r"[a-z0-9]+", str(name).casefold()) if w not in _GENERIC_WORDS and len(w) > 2}
    if not words:
        return True
    haystack = set(re.findall(r"[a-z0-9]+", str(text).casefold()))
    stems = {w[:6] for w in haystack}
    return any(w in haystack or w[:6] in stems for w in words)


def record_storyline_event(
    storylines: dict,
    name: str,
    *,
    event_id: str,
    summary: str,
    date: str,
    url: str = "",
) -> str:
    """Add an event to its storyline and return the recap line for the post ("" if none)."""
    name = " ".join(str(name or "").split())[:80]
    slug = storyline_slug(name)
    if not slug:
        return ""
    record = storylines.get(slug)
    if not isinstance(record, dict):
        record = {"name": name, "first_seen": date, "last_seen": date, "events": []}
        storylines[slug] = record
    events = record["events"]
    if any(event.get("event_id") == event_id for event in events):
        return _recap(record, event_id)
    events.append({"event_id": event_id, "summary": " ".join(str(summary).split())[:200], "date": date, "url": url})
    events.sort(key=lambda event: str(event.get("date", "")))
    del events[:-MAX_EVENTS_PER_STORYLINE]
    record["first_seen"] = min(record.get("first_seen") or date, date)
    record["last_seen"] = max(record.get("last_seen") or date, date)
    _prune(storylines)
    return _recap(record, event_id)


def _recap(record: dict, event_id: str) -> str:
    events = record["events"]
    position = next((i for i, event in enumerate(events) if event.get("event_id") == event_id), len(events) - 1)
    if position == 0:
        return ""  # first development: nothing earlier to link yet
    earlier = events[:position][-2:][::-1]
    earlier_text = "; ".join(
        f"{_trim(event.get('summary', ''), 80)} ({_short_day(event.get('date', ''))})" for event in earlier
    )
    return (
        f"development #{position + 1} since {_short_day(record.get('first_seen', ''))}. "
        f"Earlier: {earlier_text}"
    )


def _trim(text: str, limit: int) -> str:
    text = " ".join(str(text).split()).rstrip(".")
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    return (cut[: cut.rfind(" ")] if " " in cut else cut) + "…"


def _prune(storylines: dict) -> None:
    if len(storylines) <= MAX_STORYLINES:
        return
    ordered = sorted(storylines.items(), key=lambda item: str(item[1].get("last_seen", "")))
    for slug, _ in ordered[: len(storylines) - MAX_STORYLINES]:
        storylines.pop(slug, None)
