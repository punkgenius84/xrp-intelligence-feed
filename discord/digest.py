from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from collections import Counter

from intelligence.deduplication import _strip_publisher_suffix
from storage.delivery_history import PostedItem

MAX_DIGEST_LENGTH = 2_000  # Discord's per-message limit
MAX_DIGEST_PARTS = 5        # the digest is posted as up to this many messages
MAX_ITEMS = 8  # top posts by relevance score
MAX_STRATEGIC_EVENTS = 5


def _parse_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _weekly_intelligence_events(
    events: list[dict] | None,
    *,
    start: datetime,
    end: datetime,
) -> list[tuple[datetime, dict]]:
    selected: list[tuple[datetime, dict]] = []
    for event in events or []:
        if not isinstance(event, dict) or event.get("status", "active") != "active":
            continue
        evidence = event.get("evidence", [])
        if not isinstance(evidence, list):
            continue
        dates = [
            stamp
            for item in evidence
            if isinstance(item, dict)
            for stamp in [_parse_timestamp(item.get("published_at"))]
            if stamp is not None and start <= stamp <= end
        ]
        if dates:
            selected.append((max(dates), event))
    selected.sort(
        key=lambda pair: (
            -pair[0].timestamp(),
            str(pair[1].get("event_id", "")),
        )
    )
    return selected


_ABBREVIATIONS = {"mr", "mrs", "ms", "dr", "st", "inc", "corp", "co", "ltd", "jr", "sr",
                  "vs", "no", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept",
                  "oct", "nov", "dec", "approx", "est", "dept", "gov", "rep", "sen"}


def _last_sentence_end(window: str) -> int:
    """Index of the last real sentence-ending mark, ignoring "U.S.", "Inc.", "Dec." and the like."""
    for match in reversed(list(re.finditer(r"[.!?](?= )", window))):
        if window[match.start()] != ".":
            return match.start()
        token = window[:match.start()].rsplit(" ", 1)[-1]
        bare = token.strip("(\"'")
        if "." in bare or (len(bare) == 1 and bare.isalpha()) or bare.casefold() in _ABBREVIATIONS:
            continue
        return match.start()
    return -1


def _clip(text: str, limit: int) -> str:
    """Shorten on a sentence or word boundary, marking the cut with an ellipsis."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    window = text[: limit - 1]
    sentence_end = _last_sentence_end(window)
    if sentence_end >= limit * 0.6:
        return window[: sentence_end + 1]
    space = window.rfind(" ")
    return (window[:space] if space > 0 else window).rstrip(" ,;:-\u2013\u2014") + "\u2026"


def _pack(lines: list[str]) -> list[str]:
    """Pack lines into Discord-sized messages, splitting only between items.

    An indented continuation line ("  Why it matters", "  Source") stays in the same
    message as its bullet: Discord strips leading spaces at the start of a message,
    and a sub-line separated from its bullet reads as an orphan.
    """
    blocks: list[str] = []
    for line in lines:
        if len(line) > MAX_DIGEST_LENGTH:
            line = _clip(line, MAX_DIGEST_LENGTH)
        if blocks and line.startswith(" ") and len(blocks[-1]) + 1 + len(line) <= MAX_DIGEST_LENGTH:
            blocks[-1] = f"{blocks[-1]}\n{line}"
        else:
            blocks.append(line)
    parts: list[str] = []
    current = ""
    for block in blocks:
        candidate = f"{current}\n{block}" if current else block
        if len(candidate) <= MAX_DIGEST_LENGTH:
            current = candidate
            continue
        parts.append(current)
        current = block
    if current:
        parts.append(current)
    if len(parts) > MAX_DIGEST_PARTS:
        note = "\n\u2026digest trimmed to fit Discord."
        last = parts[MAX_DIGEST_PARTS - 1]
        parts = parts[: MAX_DIGEST_PARTS - 1] + [
            (last if len(last) + len(note) <= MAX_DIGEST_LENGTH
             else _clip(last, MAX_DIGEST_LENGTH - len(note))) + note
        ]
    return parts


def format_weekly_digest_parts(
    items: list[PostedItem],
    *,
    end: datetime | None = None,
    intelligence_events: list[dict] | None = None,
    scorecard_lines: list[str] | None = None,
) -> list[str]:
    """The full digest as one or more Discord messages (each within the length limit)."""
    return _pack(_digest_lines(items, end=end, intelligence_events=intelligence_events,
                               scorecard_lines=scorecard_lines))


def format_weekly_digest(
    items: list[PostedItem],
    *,
    end: datetime | None = None,
    intelligence_events: list[dict] | None = None,
    scorecard_lines: list[str] | None = None,
) -> str:
    """Single-message form (first message of the digest)."""
    return format_weekly_digest_parts(items, end=end, intelligence_events=intelligence_events,
                                      scorecard_lines=scorecard_lines)[0]


def _digest_lines(
    items: list[PostedItem],
    *,
    end: datetime | None = None,
    intelligence_events: list[dict] | None = None,
    scorecard_lines: list[str] | None = None,
) -> list[str]:
    current = end or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    start = current - timedelta(days=7)
    weekly = [
        item for item in items
        if start <= item.posted_at.astimezone(timezone.utc) <= current
    ]
    weekly.sort(key=lambda item: (item.posted_at, item.key))
    strategic = _weekly_intelligence_events(
        intelligence_events, start=start, end=current
    )

    lines = [
        "**XRP & Crypto Intelligence — Weekly Digest**",
        f"{start.strftime('%Y-%m-%d')} → {current.strftime('%Y-%m-%d')}",
        f"**Posted items:** {len(weekly)} · **Validated intelligence developments:** {len(strategic)}",
    ]
    # Near the top so length trimming never cuts it.
    lines.extend(scorecard_lines or [])

    if strategic:
        lines.append("**Strategic signals & partnership read-through:**")
        for published, event in strategic[:MAX_STRATEGIC_EVENTS]:
            event_type = str(event.get("event_type") or "development").replace("_", " ").title()
            summary = " ".join(str(event.get("summary") or "").split())
            significance = " ".join(str(event.get("significance") or "").split())
            if not summary:
                continue
            date = published.strftime("%Y-%m-%d")
            lines.append(f"• [{date}] **{event_type}:** {_clip(summary, 260)}")
            if significance:
                label = "Strategic read-through" if event_type.casefold() == "partnership" else "Why it matters"
                lines.append(f"  **{label}:** {_clip(significance, 420)}")
            evidence = event.get("evidence", [])
            first_source = next(
                (
                    item for item in evidence
                    if isinstance(item, dict)
                    and isinstance(item.get("url"), str)
                    and item["url"].startswith("https://")
                ),
                None,
            )
            if first_source:
                source_title = _clip(str(first_source.get("title") or "Source"), 100)
                lines.append(f"  [Source: {source_title}]({first_source['url']})")
        if len(strategic) > MAX_STRATEGIC_EVENTS:
            lines.append(f"…and {len(strategic) - MAX_STRATEGIC_EVENTS} more validated developments.")
    else:
        lines.append("No new validated intelligence developments were recorded during this period.")

    if weekly:
        sources = Counter(item.source for item in weekly if item.source)
        if sources:
            top_sources = ", ".join(
                f"{source} ({count})"
                for source, count in sources.most_common(5)
            )
            lines.append(f"**News sources:** {top_sources}")

        lines.append("**Top posts this week:**")
        top = sorted(weekly, key=lambda item: (-(item.relevance_score or 0), item.posted_at, item.key))
        for item in top[:MAX_ITEMS]:
            if item.published_at is not None:
                date = item.published_at.astimezone(timezone.utc).strftime("%Y-%m-%d")
                date_label = f"Published {date}"
            else:
                date = item.posted_at.astimezone(timezone.utc).strftime("%Y-%m-%d")
                date_label = f"Posted {date}"
            # Each headline links to its story; <...> stops Discord from unfurling a
            # preview card per link. Google News titles repeat the publisher, so drop it.
            title = _clip(_strip_publisher_suffix(item.title, item.source), 160).replace("]", ")")
            lines.append(f"• {date_label} · {item.source} — [{title}](<{item.url}>)")

        if len(weekly) > MAX_ITEMS:
            lines.append(f"…and {len(weekly) - MAX_ITEMS} more news-feed posts.")
    else:
        lines.append("No publishable items were posted during this period.")

    return lines
