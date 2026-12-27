"""Alerts about a change (a status, a supply figure, a halted network) instead of an article.

An article stays on its page, so if a run can't finish with it the next run finds it again.
A change is only visible once: after the new value is stored as the baseline there is
nothing left to find. So each alert is kept in discovery state and listed again for
KEEP_FOR. Posting twice isn't possible, because the title, link and time never change and
the seen, outbox and delivery-history checks all recognize it.

Links must be unique per alert: delivery history treats a repeated link as already posted,
and URL fragments are removed before that check, so tell alerts on one page apart with a
query string (see ``alert_url``).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import wraps
import re
from typing import Any, Callable, Iterable
from urllib.parse import quote, urlsplit

from discovery.base import DiscoveryResult
from discovery.models import DiscoveryCandidate

KEEP_FOR = timedelta(hours=24)
_FIELDS = ("id", "title", "summary", "url", "found", "document_type")


def never_raise(collect: Callable[..., DiscoveryResult]) -> Callable[..., DiscoveryResult]:
    """An exception in one source stops the whole run, so odd data must only fail that source."""
    @wraps(collect)
    def guarded(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        try:
            return collect(self, source_state)
        except Exception as exc:
            return DiscoveryResult(self.source_id, self.discovery_method, "failed",
                                   errors=[f"unexpected {exc.__class__.__name__}: {str(exc)[:120]}"])
    return guarded


def utc(value: datetime) -> datetime:
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except ValueError:
        return None


def alert_url(page: str, native_id: str) -> str:
    joiner = "&" if urlsplit(page).query else "?"
    return f"{page}{joiner}alert={quote(re.sub(r'[^A-Za-z0-9.-]+', '-', native_id).strip('-'))}"


def new_event(native_id: str, title: str, summary: str, url: str, now: datetime,
              document_type: str) -> dict[str, str]:
    return {"id": native_id, "title": title[:280], "summary": summary, "url": url,
            "found": utc(now).isoformat(), "document_type": document_type}


def live_events(stored: object, new: Iterable[dict[str, str]], now: datetime,
                *, drop: Iterable[str] = ()) -> list[dict[str, str]]:
    """Stored alerts still inside KEEP_FOR, plus this run's, one per id (the older wins)."""
    dropped = set(drop)
    events: dict[str, dict[str, str]] = {}
    for event in [*(stored if isinstance(stored, list) else []), *new]:
        if (not isinstance(event, dict) or set(event) != set(_FIELDS)
                or any(not isinstance(value, str) for value in event.values())):
            continue
        found = parse_time(event["found"])
        if found is None or utc(now) - found >= KEEP_FOR or event["id"] in dropped:
            continue
        events.setdefault(event["id"], event)
    return list(events.values())


def to_candidate(event: dict[str, str], source: dict[str, Any], fetched_at: datetime,
                 *, source_url: str, metadata: dict[str, str] | None = None) -> DiscoveryCandidate:
    return DiscoveryCandidate(
        title=event["title"], url=event["url"], source=source["name"],
        # Dated when found: that is when the change became visible.
        published_at=parse_time(event["found"]), summary=event["summary"],
        source_type="discovery", source_id=source["source_id"],
        authority_tier=source["authority_tier"], category=source["category"],
        source_native_id=event["id"], candidate_id=f"{source['source_id']}:{event['id']}",
        discovery_method=source["discovery_method"], source_url=source_url,
        document_type=event["document_type"], primary_url=event["url"],
        provenance=[source_url, event["url"]], collected_at=fetched_at,
        first_seen_at=fetched_at, last_seen_at=fetched_at,
        source_native_metadata=dict(metadata or {}),
    )


def stored_progress(state: object, source_id: str, key: str) -> dict[str, Any]:
    """This source's own record in discovery state ({} on the first run)."""
    sources = state.get("sources") if isinstance(state, dict) else None
    record = sources.get(source_id) if isinstance(sources, dict) else None
    pagination = record.get("pagination") if isinstance(record, dict) else None
    value = pagination.get(key) if isinstance(pagination, dict) else None
    return value if isinstance(value, dict) else {}


def check_source(source: object, *, source_id: str, method: str, url: str,
                 extra: Iterable[str] = ()) -> dict[str, Any]:
    """Validation every watch shares."""
    required = {"source_id", "name", "authority_tier", "category", "discovery_method",
                "source_url", "enabled", *extra}
    if not isinstance(source, dict) or set(source) != required:
        raise ValueError(f"{source_id} source must have exactly {sorted(required)}")
    for key in ("name", "category"):
        if not isinstance(source[key], str) or not source[key].strip():
            raise ValueError(f"{key} must be a non-empty string")
    if source["source_id"] != source_id:
        raise ValueError(f"source_id must be {source_id!r}")
    if source["discovery_method"] != method:
        raise ValueError(f"discovery_method must be {method!r}")
    if source["source_url"] != url:
        raise ValueError(f"source_url must be {url}")
    if type(source["authority_tier"]) is not int or source["authority_tier"] != 1:
        raise ValueError("authority_tier must be 1")
    if type(source["enabled"]) is not bool:
        raise ValueError("enabled must be boolean")
    return source


def check_int(source: dict[str, Any], key: str, low: int, high: int) -> None:
    if type(source[key]) is not int or not low <= source[key] <= high:
        raise ValueError(f"{key} must be an integer from {low} to {high}")
