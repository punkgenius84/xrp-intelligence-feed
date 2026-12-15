"""CFTC events page: roundtables, advisory committee meetings and open Commission meetings.

The press-release feed only carries an event when CFTC also writes a release for it,
and the titles rarely name who takes part. The events page lists each scheduled
event on its own page, which the participant dig (intelligence/participant_dig.py)
then reads for named firms and people.

The page is a two-column table (Date | Events). Each event cell links to
/PressRoom/Events/<slug>. Parsing is tolerant: rows are read when present, and a
plain anchor scan in document order is the fallback.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import html as html_lib
import re
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from discovery.base import DiscoveryResult
from discovery.http import BoundedHttpClient, DiscoveryHttpError
from discovery.models import DiscoveryCandidate

CFTC_EVENTS_SOURCE_ID = "cftc-events"
CFTC_EVENTS_METHOD = "cftc_events_html"
CFTC_EVENTS_URL = "https://www.cftc.gov/PressRoom/Events"
_HOSTS = {"www.cftc.gov", "cftc.gov"}
_EVENT_PATH = re.compile(r"^/PressRoom/Events/([A-Za-z0-9_-]{3,120})/?$")
_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")


def validate_cftc_events_source(source: object) -> dict[str, Any]:
    required = {"source_id", "name", "authority_tier", "category", "discovery_method",
                "source_url", "enabled", "lookback_days", "max_items"}
    if not isinstance(source, dict) or set(source) != required:
        raise ValueError(f"CFTC events source must have exactly {sorted(required)}")
    for key in ("source_id", "name", "category", "discovery_method", "source_url"):
        if not isinstance(source[key], str) or not source[key].strip():
            raise ValueError(f"{key} must be a non-empty string")
    if source["source_id"] != CFTC_EVENTS_SOURCE_ID:
        raise ValueError(f"source_id must be {CFTC_EVENTS_SOURCE_ID!r}")
    if source["discovery_method"] != CFTC_EVENTS_METHOD:
        raise ValueError(f"discovery_method must be {CFTC_EVENTS_METHOD!r}")
    if source["source_url"] != CFTC_EVENTS_URL:
        raise ValueError("source_url must be the official CFTC events page")
    if type(source["authority_tier"]) is not int or source["authority_tier"] != 1:
        raise ValueError("CFTC authority_tier must be 1")
    if type(source["enabled"]) is not bool:
        raise ValueError("enabled must be boolean")
    if type(source["lookback_days"]) is not int or not 1 <= source["lookback_days"] <= 180:
        raise ValueError("lookback_days must be an integer from 1 to 180")
    if type(source["max_items"]) is not int or not 1 <= source["max_items"] <= 100:
        raise ValueError("max_items must be an integer from 1 to 100")
    return source


class _EventsParser(HTMLParser):
    """Collect (date_text, href, title, description) per table row and per anchor."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[dict[str, Any]] = []
        self.anchors: list[tuple[str, str, str]] = []  # (text_before, href, title)
        self._row: dict[str, Any] | None = None
        self._anchor_href: str | None = None
        self._anchor_text: list[str] = []
        self._text_since_anchor: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript"}:
            self._skip += 1
            return
        if tag == "tr":
            self._row = {"text": [], "links": []}
        if tag == "a":
            href = dict(attrs).get("href") or ""
            self._anchor_href = href
            self._anchor_text = []

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript"}:
            self._skip = max(0, self._skip - 1)
            return
        if tag == "a" and self._anchor_href is not None:
            title = " ".join("".join(self._anchor_text).split())
            href = self._anchor_href
            if self._row is not None:
                self._row["links"].append((href, title))
            self.anchors.append((" ".join(self._text_since_anchor), href, title))
            self._text_since_anchor = []
            self._anchor_href = None
        if tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._skip:
            return
        if self._anchor_href is not None:
            self._anchor_text.append(data)
        else:
            self._text_since_anchor.append(data)
        if self._row is not None:
            self._row["text"].append(data)


def _event_identity(href: str) -> tuple[str, str] | None:
    absolute = urljoin(CFTC_EVENTS_URL, href.strip())
    parts = urlsplit(absolute)
    if parts.scheme != "https" or (parts.hostname or "").casefold() not in _HOSTS:
        return None
    match = _EVENT_PATH.fullmatch(parts.path)
    if not match:
        return None
    slug = match.group(1)
    return slug, f"https://www.cftc.gov/PressRoom/Events/{slug}"


def _first_date(text: str) -> datetime | None:
    for month, day, year in _DATE.findall(text or ""):
        try:
            return datetime(int(year), int(month), int(day), tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _last_date(text: str) -> datetime | None:
    found = None
    for month, day, year in _DATE.findall(text or ""):
        try:
            found = datetime(int(year), int(month), int(day), tzinfo=timezone.utc)
        except ValueError:
            continue
    return found


def parse_cftc_events(page: str) -> list[dict[str, Any]]:
    """Return [{slug, url, title, event_date, description}] in page order, deduplicated."""
    parser = _EventsParser()
    parser.feed(page)
    events: dict[str, dict[str, Any]] = {}
    for row in parser.rows:
        text = " ".join(" ".join(row["text"]).split())
        event_date = _first_date(text)
        for href, title in row["links"]:
            identity = _event_identity(href)
            if identity is None or not title:
                continue
            slug, url = identity
            description = html_lib.unescape(text.replace(title, " ", 1))
            description = " ".join(_DATE.sub(" ", description).split())
            events.setdefault(slug, {"slug": slug, "url": url, "title": title,
                                     "event_date": event_date,
                                     "description": description[:400]})
            break
    if not events:
        for text_before, href, title in parser.anchors:
            identity = _event_identity(href)
            if identity is None or not title:
                continue
            slug, url = identity
            events.setdefault(slug, {"slug": slug, "url": url, "title": title,
                                     "event_date": _last_date(text_before),
                                     "description": ""})
    return list(events.values())


class CFTCEventsDiscovery:
    source_id = CFTC_EVENTS_SOURCE_ID
    discovery_method = CFTC_EVENTS_METHOD

    def __init__(self, source: dict[str, Any], *, http: BoundedHttpClient | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.source = validate_cftc_events_source(source)
        self.http = http or BoundedHttpClient(user_agent="XRPIntelligenceFeed/0.3")
        self.now = now

    def collect(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        fetched_at = self.now()
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        if not self.source["enabled"]:
            return DiscoveryResult(self.source_id, self.discovery_method, "not_configured",
                                   fetched_at=fetched_at)
        try:
            response = self.http.get(CFTC_EVENTS_URL,
                                     expected_content_types=("text/html", "application/xhtml+xml"))
        except DiscoveryHttpError as exc:
            detail = f" (HTTP {exc.status_code})" if exc.status_code else ""
            return DiscoveryResult(self.source_id, self.discovery_method, "failed",
                                   fetched_at=fetched_at, errors=[f"CFTC events: {exc.kind}{detail}"])
        page = response.content.decode("utf-8", errors="replace")
        events = parse_cftc_events(page)
        if not events:
            return DiscoveryResult(self.source_id, self.discovery_method, "empty",
                                   fetched_at=fetched_at,
                                   errors=["CFTC events: no event links found on the page"])
        cutoff = fetched_at - timedelta(days=self.source["lookback_days"])
        candidates: list[DiscoveryCandidate] = []
        for event in events[: self.source["max_items"]]:
            event_date = event["event_date"]
            if event_date is not None and event_date < cutoff:
                continue
            # An upcoming event is news when it is listed; date it by when it was seen so
            # the future-date guard keeps it, and keep the event day in the summary.
            published = fetched_at if event_date is None or event_date > fetched_at else event_date
            when = event_date.strftime("%B %d, %Y").replace(" 0", " ") if event_date else "date not listed"
            summary = f"CFTC event on {when}."
            if event["description"]:
                summary += f" {event['description']}"
            candidates.append(DiscoveryCandidate(
                title=event["title"], url=event["url"], source=self.source["name"],
                published_at=published, summary=summary, source_type="discovery",
                source_id=self.source_id, authority_tier=1, category=self.source["category"],
                source_native_id=event["slug"], candidate_id=f"{self.source_id}:{event['slug']}",
                discovery_method=self.discovery_method, source_url=CFTC_EVENTS_URL,
                primary_url=event["url"], provenance=[CFTC_EVENTS_URL, event["url"]],
                document_type="CFTC Event", collected_at=fetched_at,
                source_native_metadata={
                    "event_date": event_date.date().isoformat() if event_date else "",
                    "event_slug": event["slug"],
                },
            ))
        status = "success" if candidates else "empty"
        return DiscoveryResult(self.source_id, self.discovery_method, status,
                               candidates=candidates, fetched_at=fetched_at)
