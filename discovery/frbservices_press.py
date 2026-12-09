"""Federal Reserve Financial Services press releases (FedNow, Fedwire, FedACH).

FRFS is the operating arm that runs FedNow and Fedwire. Its announcements (new FedNow
capabilities, transaction limits, cross-border go-live dates) are where U.S. payment-rail
changes that matter to Ripple/XRP show up first, often days after the Board's rule. The
site's RSS feeds are empty and Google News indexes it weeks late, so this reads the
official listing page directly. That page is large (~4 MB, every year on one page), so it
is fetched at most once per `min_interval_minutes`.

Listing markup (checked 2026-12-09):
  <details id="2026">...<p><a href="https://www.frbservices.org/news/press-releases/<slug>/">Title</a></p>
  <p><small>December </small>4</p> ...
Only frbservices.org releases are taken; Board releases linked from the same page are
already covered by the Federal Reserve Board feed.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html import unescape
import re
from typing import Any, Callable

import requests

from discovery.base import DiscoveryResult
from discovery.models import DiscoveryCandidate

FRFS_SOURCE_ID = "frbservices-press-releases"
FRFS_METHOD = "frbservices_press_html"
FRFS_LISTING_URL = "https://www.frbservices.org/news/press-releases/"
LAST_FETCH_KEY = "frbservices_last_fetch"
MAX_BYTES = 8_000_000

_YEAR_BLOCK = re.compile(r'<details\b[^>]*\bid="(20\d{2})"[^>]*>(.*?)</details>', re.S | re.I)
_RELEASE = re.compile(
    r'<a\s+href="(https://www\.frbservices\.org/news/press-releases/[a-z0-9][a-z0-9-]*/)"[^>]*>(.*?)</a>'
    r'\s*</p>\s*<p\b[^>]*>\s*(?:<small>)?\s*([A-Za-z]+)\.?\s*(?:</small>)?\s*(\d{1,2})\s*</p>',
    re.S | re.I,
)
_MONTHS = {name: index for index, name in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}
_MONTHS.update({"sept": 9, **{name[:3]: number for name, number in list(_MONTHS.items())}})


def validate_frbservices_source(source: object) -> dict[str, Any]:
    required = {"source_id", "name", "authority_tier", "category", "discovery_method", "source_url",
                "enabled", "lookback_days", "min_interval_minutes", "max_items"}
    if not isinstance(source, dict) or set(source) != required:
        raise ValueError(f"FRFS source must have exactly {sorted(required)}")
    if source["source_id"] != FRFS_SOURCE_ID or source["discovery_method"] != FRFS_METHOD:
        raise ValueError("unexpected FRFS source_id or discovery_method")
    if source["source_url"] != FRFS_LISTING_URL:
        raise ValueError("source_url must be the official FRFS press-release listing")
    if type(source["enabled"]) is not bool or type(source["authority_tier"]) is not int:
        raise ValueError("enabled must be boolean and authority_tier an integer")
    for key, low, high in (("lookback_days", 1, 60), ("min_interval_minutes", 15, 1440), ("max_items", 1, 50)):
        if type(source[key]) is not int or not low <= source[key] <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}")
    return source


def _text(markup: str) -> str:
    markup = re.sub(r"</?(?:sup|sub|span|em|strong|b|i)\b[^>]*>", "", markup, flags=re.I)  # inline: no gap
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def parse_frbservices_listing(html: str, *, cutoff: datetime) -> list[dict[str, Any]]:
    """Releases on or after `cutoff`, newest first. Raises if the page shape is gone."""
    blocks = _YEAR_BLOCK.findall(html)
    if not blocks:
        raise ValueError("listing has no per-year sections; page layout changed")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for year_text, block in blocks:
        year = int(year_text)
        if year < cutoff.year:
            continue
        for url, title_markup, month_text, day_text in _RELEASE.findall(block):
            month = _MONTHS.get(month_text.casefold())
            if month is None or url in seen:
                continue
            try:
                published = datetime(year, month, int(day_text), tzinfo=timezone.utc)
            except ValueError:
                continue
            title = _text(title_markup)
            if not title or published < cutoff.replace(hour=0, minute=0, second=0, microsecond=0):
                continue
            seen.add(url)
            rows.append({"url": url, "title": title, "published": published,
                         "slug": url.rstrip("/").rsplit("/", 1)[-1]})
    rows.sort(key=lambda row: row["published"], reverse=True)
    return rows


class FRBServicesPressDiscovery:
    source_id = FRFS_SOURCE_ID
    discovery_method = FRFS_METHOD

    def __init__(self, source: dict[str, Any], *, session: Any | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.source = validate_frbservices_source(source)
        self.session = session or requests
        self.now = now

    def _fetch(self) -> str:
        headers = {"User-Agent": "XRPIntelligenceFeed/0.5 (+https://github.com/punkgenius84/xrp-intelligence-feed)"}
        response = self.session.get(FRFS_LISTING_URL, headers=headers, timeout=30, stream=True)
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}")
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_content(65536):
            size += len(chunk)
            if size > MAX_BYTES:
                raise ValueError(f"listing larger than {MAX_BYTES} bytes")
            chunks.append(chunk)
        return b"".join(chunks).decode(response.encoding or "utf-8", errors="replace")

    def collect(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        fetched_at = self.now()
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        if not self.source["enabled"]:
            return DiscoveryResult(self.source_id, self.discovery_method, "not_configured", fetched_at=fetched_at)

        stored = (((source_state or {}).get("sources") or {}).get(self.source_id) or {}).get("pagination") or {}
        raw_last = stored.get(LAST_FETCH_KEY)
        try:
            last = datetime.fromisoformat(raw_last) if isinstance(raw_last, str) else None
        except ValueError:
            last = None
        if last and fetched_at - last < timedelta(minutes=self.source["min_interval_minutes"]):
            return DiscoveryResult(self.source_id, self.discovery_method, "not_modified", fetched_at=fetched_at)

        cutoff = fetched_at - timedelta(days=self.source["lookback_days"])
        try:
            rows = parse_frbservices_listing(self._fetch(), cutoff=cutoff)
        except (requests.RequestException, ValueError) as exc:
            return DiscoveryResult(self.source_id, self.discovery_method, "failed", fetched_at=fetched_at,
                                   errors=[f"FRFS press releases: {exc}"],
                                   pagination={LAST_FETCH_KEY: fetched_at.isoformat()})
        print(f"FRFS press releases: {len(rows)} release(s) in the last {self.source['lookback_days']} days")

        candidates = []
        for row in rows[: self.source["max_items"]]:
            candidates.append(DiscoveryCandidate(
                title=row["title"][:300], url=row["url"], source=self.source["name"], published_at=row["published"],
                summary=(f"Federal Reserve Financial Services (operator of the FedNow and Fedwire payment services) "
                         f"press release, "
                         f"{row['published']:%Y-%m-%d}: {row['title']}")[:1000],
                source_type="discovery", source_id=self.source_id,
                authority_tier=self.source["authority_tier"], category=self.source["category"],
                source_native_id=row["slug"], candidate_id=f"{self.source_id}:{row['slug']}",
                discovery_method=self.discovery_method, source_url=FRFS_LISTING_URL,
                document_type="FRFS press release", primary_url=row["url"],
                provenance=[FRFS_LISTING_URL, row["url"]], collected_at=fetched_at,
                first_seen_at=fetched_at, last_seen_at=fetched_at,
            ))
        return DiscoveryResult(self.source_id, self.discovery_method, "success" if candidates else "empty",
                               candidates=candidates, fetched_at=fetched_at,
                               pagination={LAST_FETCH_KEY: fetched_at.isoformat()})
