"""Federal court filings that mention Ripple / XRP / RLUSD, via CourtListener RECAP.

Court dockets are where internal emails, deposition exhibits and unsealed records
surface first (much of what the public knows about Ripple's internals came from the
SEC case docket). CourtListener indexes PACER/RECAP filings and exposes a public search
API. Anonymous access works, but limits are tight, so this source queries at most once
per `min_interval_minutes` and remembers when it last ran. Set COURTLISTENER_TOKEN
(free account) to use the authenticated quota.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
import re
from typing import Any, Callable
from urllib.parse import urlencode

import requests

from discovery.base import DiscoveryResult
from discovery.models import DiscoveryCandidate

COURT_SOURCE_ID = "courtlistener-recap"
COURT_METHOD = "courtlistener_recap_search"
COURT_API_URL = "https://www.courtlistener.com/api/rest/v4/search/"
SITE = "https://www.courtlistener.com"
LAST_QUERY_KEY = "courtlistener_last_query"


def validate_courtlistener_source(source: object) -> dict[str, Any]:
    required = {"source_id", "name", "authority_tier", "category", "discovery_method", "source_url",
                "enabled", "query", "lookback_days", "min_interval_minutes", "max_items"}
    if not isinstance(source, dict) or set(source) != required:
        raise ValueError(f"CourtListener source must have exactly {sorted(required)}")
    if source["source_id"] != COURT_SOURCE_ID or source["discovery_method"] != COURT_METHOD:
        raise ValueError("unexpected CourtListener source_id or discovery_method")
    if source["source_url"] != COURT_API_URL:
        raise ValueError("source_url must be the CourtListener v4 search endpoint")
    if type(source["enabled"]) is not bool or type(source["authority_tier"]) is not int:
        raise ValueError("enabled must be boolean and authority_tier an integer")
    if not isinstance(source["query"], str) or not 3 <= len(source["query"].strip()) <= 300:
        raise ValueError("query must be a 3-300 character string")
    for key, low, high in (("lookback_days", 1, 30), ("min_interval_minutes", 15, 1440), ("max_items", 1, 50)):
        if type(source[key]) is not int or not low <= source[key] <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}")
    return source


def _date(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.strptime(value.strip()[:10], "%Y-%m-%d")
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _clean(value: Any, limit: int = 300) -> str:
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    return " ".join(text.split())[:limit]


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)")


def _match_passage(raw: Any, *, radius: int = 220) -> str:
    """The text around CourtListener's first <mark> highlight, with contact details removed.

    Without a highlight the "snippet" is just the top of the document (caption, addresses),
    which is not evidence of a Ripple/XRP mention and can contain private contact details.
    """
    text = str(raw or "")
    start = text.find("<mark>")
    if start < 0:
        return ""
    window = text[max(0, start - radius): start + radius]
    window = _EMAIL.sub("[email removed]", window)
    window = _PHONE.sub("[phone removed]", window)
    return _clean(window, 2 * radius)


_RELEVANT_TERMS = re.compile(r"\b(?:ripple|xrp|xrpl|rlusd)\b", re.IGNORECASE)
_CRYPTO_TERMS = re.compile(
    r"\b(?:digital[- ]assets?|crypto\w*|tokens?|blockchains?|stablecoins?|virtual currenc\w*)\b", re.IGNORECASE)
# Ripple named only as a cited precedent: "SEC v. Ripple Labs, Inc., 682 F. Supp. 3d 308",
# "Ripple Labs Inc. v. YouTube, LLC", "Doe v. Ripple Labs". Unrelated lawsuits (employment,
# health care, platform liability) cite these opinions for expert-testimony or pleading rules.
_RIPPLE_CITATION = re.compile(
    r"(?:\b[\w.&'’-]+(?:\s+[\w.&'’-]+){0,6}\s+v\.?\s+Ripple\s+Labs,?(?:\s+Inc\.?)?"
    r"|\bRipple\s+Labs,?(?:\s+Inc\.?)?,?\s+v\.?\s+[\w.&'’-]+(?:\s+[\w.&'’-]+){0,4}"
    r"|\bIn\s+re\s+Ripple\s+Labs,?(?:\s+Inc\.?)?)",
    re.IGNORECASE)


def citation_only_mention(case: str, snippet: str) -> bool:
    """True when the matched text only cites a Ripple case as precedent in an unrelated lawsuit.

    Kept: any case whose name involves Ripple/XRP/RLUSD, any snippet that still mentions
    Ripple/XRP/RLUSD once the case citations are removed, any snippet about crypto or digital
    assets (a crypto case citing SEC v. Ripple matters to XRP holders), and any row with no
    matching passage to judge (new cases are reported as before).
    """
    if _RELEVANT_TERMS.search(case or "") or not snippet:
        return False
    remainder = _RIPPLE_CITATION.sub(" ", snippet)
    return not (_RELEVANT_TERMS.search(remainder) or _CRYPTO_TERMS.search(snippet))


def parse_recap_results(body: Any, *, cutoff: datetime) -> list[dict[str, Any]]:
    """One row per recent docket entry (or per docket when entries are absent)."""
    results = body.get("results") if isinstance(body, dict) else None
    if not isinstance(results, list):
        raise ValueError("CourtListener response has no results list")
    rows = []
    for docket in results:
        if not isinstance(docket, dict):
            continue
        case = _clean(docket.get("caseName") or docket.get("case_name"), 200)
        court = _clean(docket.get("court") or docket.get("court_id"), 120)
        docket_url = str(docket.get("docket_absolute_url") or "")
        if not case or not docket_url.startswith("/"):
            continue
        base = {"case": case, "court": court, "docket_number": _clean(docket.get("docketNumber"), 60),
                "docket_id": str(docket.get("docket_id") or ""), "docket_url": SITE + docket_url}
        documents = [d for d in docket.get("recap_documents") or [] if isinstance(d, dict)]
        recent = []
        for doc in documents:
            filed = _date(doc.get("entry_date_filed"))
            if filed and filed >= cutoff:
                description = _clean(doc.get("description") or doc.get("short_description"), 400)
                doc_url = str(doc.get("absolute_url") or "")
                # CourtListener returns the matching passage ("snippet") for full-text hits:
                # that is where the Ripple/XRP mention actually is.
                snippet = _match_passage(doc.get("snippet") or docket.get("snippet"))
                recent.append({**base, "filed": filed, "description": description, "snippet": snippet,
                               "url": SITE + doc_url if doc_url.startswith("/") else base["docket_url"],
                               "entry_number": str(doc.get("entry_number") or "")})
        if recent:
            rows.extend(recent)
            continue
        filed = _date(docket.get("dateFiled"))
        if filed and filed >= cutoff:  # newly opened case
            rows.append({**base, "filed": filed, "description": "New case opened",
                         "snippet": _match_passage(docket.get("snippet")),
                         "url": base["docket_url"], "entry_number": "new-case"})
    rows.sort(key=lambda r: r["filed"], reverse=True)
    return rows


class CourtListenerRecapDiscovery:
    source_id = COURT_SOURCE_ID
    discovery_method = COURT_METHOD

    def __init__(self, source: dict[str, Any], *, session: Any | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.source = validate_courtlistener_source(source)
        self.session = session or requests
        self.now = now

    def collect(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        fetched_at = self.now()
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        if not self.source["enabled"]:
            return DiscoveryResult(self.source_id, self.discovery_method, "not_configured", fetched_at=fetched_at)

        stored = (((source_state or {}).get("sources") or {}).get(self.source_id) or {}).get("pagination") or {}
        last = _date(stored.get(LAST_QUERY_KEY))
        if last and fetched_at - last < timedelta(minutes=self.source["min_interval_minutes"]):
            print(f"CourtListener: skipped (last query {last:%H:%M} UTC; runs every "
                  f"{self.source['min_interval_minutes']} min to respect rate limits)")
            return DiscoveryResult(self.source_id, self.discovery_method, "not_modified", fetched_at=fetched_at)

        cutoff = fetched_at - timedelta(days=self.source["lookback_days"])
        # Filter on the date of each docket ENTRY (new filing), not the date the case was
        # opened: an old Ripple case with a new exhibit yesterday must still match.
        params = {"type": "r", "q": self.source["query"], "order_by": "entry_date_filed desc",
                  "entry_date_filed_after": cutoff.date().isoformat(),
                  "highlight": "on"}  # return the matching passage, not the document's first lines
        headers = {"User-Agent": "XRPIntelligenceFeed/0.5 (+court docket monitor)"}
        token = os.environ.get("COURTLISTENER_TOKEN", "").strip()
        if token:
            headers["Authorization"] = f"Token {token}"
        url = f"{COURT_API_URL}?{urlencode(params)}"
        try:
            response = self.session.get(url, headers=headers, timeout=25)
            if response.status_code in (401, 403) and not token:
                print("CourtListener: search needs a free API token; add a COURTLISTENER_TOKEN repository "
                      "secret to enable court docket monitoring (source idle until then)")
                return DiscoveryResult(self.source_id, self.discovery_method, "not_configured",
                                       fetched_at=fetched_at)
            if response.status_code != 200:
                raise ValueError(f"HTTP {response.status_code}")
            body = response.json()
            rows = parse_recap_results(body, cutoff=cutoff)
        except (requests.RequestException, ValueError) as exc:
            return DiscoveryResult(self.source_id, self.discovery_method, "failed", fetched_at=fetched_at,
                                   errors=[f"CourtListener: {exc}"],
                                   pagination={LAST_QUERY_KEY: fetched_at.isoformat()})
        cited_only = [r for r in rows if citation_only_mention(r["case"], r.get("snippet", ""))]
        rows = [r for r in rows if r not in cited_only]
        print(f"CourtListener: query={self.source['query']!r} dockets={len(body.get('results') or [])} "
              f"recent_entries={len(rows)} with_snippet={sum(bool(r.get('snippet')) for r in rows)} "
              f"citation_only_skipped={len(cited_only)} auth={'token' if token else 'anonymous'}")
        for row in cited_only[:5]:
            print(f"CourtListener: skipped {row['case']!r} (only cites a Ripple case as precedent)")

        candidates = []
        for row in rows[: self.source["max_items"]]:
            native = sha256(f"{row['docket_id']}|{row['entry_number']}|{row['description']}".encode()).hexdigest()[:24]
            title = f"Court filing in {row['case']}: {row['description'][:140]}"
            summary = (f"Federal court docket (CourtListener/RECAP): {row['case']}"
                       + (f", {row['court']}" if row["court"] else "")
                       + (f", case no. {row['docket_number']}" if row["docket_number"] else "")
                       + f". Entry filed {row['filed']:%Y-%m-%d}: {row['description']}."
                       + (f" Matching text in the filing: \"{row['snippet']}\"" if row.get("snippet") else ""))
            candidates.append(DiscoveryCandidate(
                title=title[:300], url=row["url"], source=self.source["name"], published_at=row["filed"],
                summary=summary[:1000], source_type="discovery", source_id=self.source_id,
                authority_tier=self.source["authority_tier"], category=self.source["category"],
                source_native_id=native, candidate_id=f"{self.source_id}:{native}",
                discovery_method=self.discovery_method, source_url=COURT_API_URL,
                document_type="Court docket entry", primary_url=row["url"],
                provenance=[COURT_API_URL, row["docket_url"]], collected_at=fetched_at,
                first_seen_at=fetched_at, last_seen_at=fetched_at,
                source_native_metadata={"docket_id": row["docket_id"], "court": row["court"],
                                        "case": row["case"]},
            ))
        return DiscoveryResult(self.source_id, self.discovery_method, "success" if candidates else "empty",
                               candidates=candidates, fetched_at=fetched_at,
                               pagination={LAST_QUERY_KEY: fetched_at.isoformat()})
