"""Dig into regulator event pages for named participants before scoring.

A regulator often announces a roundtable, hearing or advisory-committee meeting with a
headline that names nobody ("CFTC Announces 24/7 Trading Roundtable Participants"),
and some feeds carry no description at all. Those items score 0 on title alone, so a
Ripple executive on the panel would go unseen.

For each recent official item whose title reads like an event, this step reads the
official page itself, plus up to two same-site pages it links that look like an agenda
or participant list, and searches the text for the watchlist (Ripple, its executives,
XRP, RLUSD, the XRP Ledger) in config/participant_watchlist.json.

- Named: a separate alert item is added ("Ripple named as a participant: <title>"),
  dated when it was found, so it is scored as a direct Ripple story and is not
  blocked by the original release having been seen already. Its own fingerprint
  keeps it from posting twice.
- Not named, or the page can't be read: nothing changes and the normal score decides.

Only HTTPS pages on the item's own official host are read (never Google News
redirects or other sites), HTML only, a few pages per run, and a failure never stops
the run.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from discovery.http import BoundedHttpClient, DiscoveryHttpError

WATCHLIST_PATH = Path("config/participant_watchlist.json")
SKIP_HOSTS = {"news.google.com"}
MAX_PAGE_TEXT = 200_000


def load_watchlist(path: str | Path = WATCHLIST_PATH) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError("participant watchlist must have schema_version 1")
    terms = data.get("terms")
    if not isinstance(terms, list) or not terms:
        raise ValueError("participant watchlist needs a non-empty terms list")
    for entry in terms:
        if (not isinstance(entry, dict) or not isinstance(entry.get("term"), str)
                or not entry["term"].strip() or not isinstance(entry.get("display"), str)):
            raise ValueError("each watchlist term needs a term and a display name")
    for key in ("event_title_terms", "linked_page_terms"):
        values = data.get(key)
        if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
            raise ValueError(f"{key} must be a list of non-empty strings")
    for key, low, high in (("max_items_per_run", 1, 50), ("max_linked_pages_per_item", 0, 5),
                           ("max_age_days", 1, 365)):
        value = data.get(key)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}")
    return data


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._skip = 0
        self._href: str | None = None
        self._anchor: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip += 1
        elif tag == "a":
            self._href = dict(attrs).get("href") or ""
            self._anchor = []

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join("".join(self._anchor).split())))
            self._href = None

    def handle_data(self, data):
        if self._skip:
            return
        self.text.append(data)
        if self._href is not None:
            self._anchor.append(data)


def parse_page(page: str) -> tuple[str, list[tuple[str, str]]]:
    parser = _PageParser()
    parser.feed(page[:MAX_PAGE_TEXT * 5])
    return " ".join(" ".join(parser.text).split())[:MAX_PAGE_TEXT], parser.links


def _term_pattern(term: str) -> re.Pattern[str]:
    # Case-sensitive on purpose: "Ripple" the company, not "ripple effect".
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])")


def find_watchlist_hits(text: str, watchlist: dict[str, Any]) -> list[str]:
    hits: list[str] = []
    for entry in watchlist["terms"]:
        if _term_pattern(entry["term"]).search(text or "") and entry["display"] not in hits:
            hits.append(entry["display"])
    return hits


# Phrases that contain an event word but describe people or rules, not an event.
_NOT_EVENT_PHRASES = ("market participants", "retail participants", "program participants",
                      "plan participants", "participants group")


def looks_like_event(title: str, watchlist: dict[str, Any]) -> bool:
    lowered = (title or "").casefold()
    for phrase in _NOT_EVENT_PHRASES:
        lowered = lowered.replace(phrase, " ")
    return any(re.search(r"(?<![a-z])" + re.escape(term.casefold()) + r"(?![a-z])", lowered)
               for term in watchlist["event_title_terms"])


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").casefold()


def _same_site(url: str, base_host: str) -> bool:
    host = _host(url)
    return bool(host) and (host == base_host or host.removeprefix("www.") == base_host.removeprefix("www."))


def candidate_links(links: list[tuple[str, str]], base_url: str, watchlist: dict[str, Any]) -> list[str]:
    base_host = _host(base_url)
    terms = [term.casefold() for term in watchlist["linked_page_terms"]]
    chosen: list[str] = []
    for href, text in links:
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        absolute = urljoin(base_url, href.strip()).split("#", 1)[0]
        if not absolute.startswith("https://") or not _same_site(absolute, base_host):
            continue
        if absolute.rstrip("/") == base_url.split("#", 1)[0].rstrip("/"):
            continue
        haystack = f"{text} {urlsplit(absolute).path}".casefold()
        if any(term in haystack for term in terms) and absolute not in chosen:
            chosen.append(absolute)
    return chosen[: watchlist["max_linked_pages_per_item"]]


def _eligible(item: Any, watchlist: dict[str, Any], now: datetime) -> bool:
    url = str(getattr(item, "url", "") or "")
    if not url.startswith("https://") or _host(url) in SKIP_HOSTS:
        return False
    if getattr(item, "authority_tier", 3) != 1:
        return False
    # Regulators and government bodies only; company newsrooms name themselves.
    if str(getattr(item, "category", "")).casefold() not in {"regulatory", "government", "legislative"}:
        return False
    if not looks_like_event(getattr(item, "title", ""), watchlist):
        return False
    # Already names a watchlist entity in its own words: normal scoring sees it.
    if find_watchlist_hits(f"{item.title} {item.summary}", watchlist):
        return False
    published = getattr(item, "published_at", None) or getattr(item, "collected_at", None)
    if published is not None:
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        if published < now - timedelta(days=watchlist["max_age_days"]):
            return False
    return True


Fetcher = Callable[[str], str | None]


def _default_fetcher() -> Fetcher:
    http = BoundedHttpClient(
        user_agent="XRPIntelligenceFeed/0.5 (+participant check for official events)",
        timeout=(5.0, 15.0), max_bytes=3_000_000, max_attempts=2,
    )
    # SEC fair-access rules want a contact address in the User-Agent (the same
    # SEC_CONTACT_EMAIL repository variable the article reader uses).
    contact = os.environ.get("SEC_CONTACT_EMAIL", "").strip() or "contact-unset"
    sec_http = BoundedHttpClient(
        user_agent=f"XRPIntelligenceFeed/0.5 {contact}",
        timeout=(5.0, 20.0), max_bytes=3_000_000, max_attempts=2,
    )

    def fetch(url: str) -> str | None:
        client = sec_http if _host(url).endswith("sec.gov") else http
        try:
            response = client.get(url)
        except DiscoveryHttpError:
            return None
        if response.status_code != 200:
            return None
        content_type = response.headers.get("content-type", "")
        if content_type and "html" not in content_type.casefold():
            return None  # agenda PDFs are skipped; their release pages usually list names
        return response.content.decode("utf-8", errors="replace")

    return fetch


def build_alert(item: Any, hits: list[str], pages: list[str], watchlist: dict[str, Any],
                now: datetime) -> Any:
    label = watchlist.get("flag_label") or "Ripple"
    kinds = {entry["display"]: entry.get("kind", "participant") for entry in watchlist["terms"]}
    people = [hit for hit in hits if kinds.get(hit) == "participant"]
    if people:
        title = f"Ripple named as a participant: {item.title}"
    else:
        title = f"Official event page mentions {hits[0]}: {item.title}"
    original = getattr(item, "published_at", None)
    posted = original.date().isoformat() if original else "an earlier date"
    summary = (
        f"The official page for this event names {', '.join(hits)}. "
        f"Original notice posted {posted} by {item.source}. "
        f"Pages checked: {', '.join(pages)}."
    )
    metadata = dict(getattr(item, "source_native_metadata", {}) or {})
    metadata.update({
        "participant_watchlist_hits": ", ".join(hits),
        "participant_pages_checked": " ".join(pages),
        "participant_flag": label,
        "original_published_at": original.isoformat() if original else "",
    })
    alert = replace(
        item, title=title, summary=summary, published_at=now, collected_at=now,
        candidate_id=f"{getattr(item, 'candidate_id', '') or item.source_id}:participants",
        source_native_metadata=metadata,
        detected_entities=[], score_reasons=[], score_signals=[], relevance_categories=[],
        relevance_score=0, duplicate_sources=[], duplicate_urls=[],
    )
    return alert


def dig_event_participants(items: list, *, fetcher: Fetcher | None = None,
                           watchlist: dict[str, Any] | None = None,
                           now: datetime | None = None, workers: int = 4,
                           log=print) -> list:
    """Return new alert items for official events whose pages name a watchlist entity."""
    if os.environ.get("PARTICIPANT_DIG", "1").strip() == "0":
        return []
    try:
        watchlist = watchlist or load_watchlist()
    except (OSError, ValueError) as exc:
        log(f"Participant check: watchlist unavailable ({exc}); skipped")
        return []
    current = now or datetime.now(timezone.utc)
    targets: list = []
    seen_urls: set[str] = set()
    for item in sorted(items, key=lambda i: (i.published_at or i.collected_at), reverse=True):
        if not _eligible(item, watchlist, current):
            continue
        key = item.url.split("#", 1)[0].rstrip("/")
        if key in seen_urls:
            continue
        seen_urls.add(key)
        targets.append(item)
        if len(targets) >= watchlist["max_items_per_run"]:
            break
    if not targets:
        log("Participant check: no official event pages to check this run")
        return []
    fetch = fetcher or _default_fetcher()

    def dig(item):
        pages_checked: list[str] = []
        page = fetch(item.url)
        if page is None:
            return item, [], pages_checked, False
        pages_checked.append(item.url)
        text, links = parse_page(page)
        texts = [text]
        for link in candidate_links(links, item.url, watchlist):
            linked = fetch(link)
            if linked is None:
                continue
            pages_checked.append(link)
            texts.append(parse_page(linked)[0])
        return item, find_watchlist_hits(" ".join(texts), watchlist), pages_checked, True

    alerts: list = []
    unreadable = 0
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(targets)))) as pool:
        for item, hits, pages, readable in pool.map(dig, targets):
            if not readable:
                unreadable += 1
                log(f"Participant check: couldn't read {item.url}; normal scoring decides")
                continue
            if hits:
                alerts.append(build_alert(item, hits, pages, watchlist, current))
                log(f"Participant check: {item.title!r} names {', '.join(hits)} "
                    f"({len(pages)} page(s) read)")
            else:
                log(f"Participant check: {item.title!r} names no watchlist entity "
                    f"({len(pages)} page(s) read)")
    log(f"Participant check: {len(targets)} event page(s), {len(alerts)} named a watchlist "
        f"entity, {unreadable} unreadable")
    return alerts
