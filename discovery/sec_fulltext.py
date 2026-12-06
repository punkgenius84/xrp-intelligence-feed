"""SEC EDGAR full-text search: any company's filing that mentions XRP / Ripple / RLUSD.

This is the "nobody reads page 47 of a 10-Q" source: banks, funds, payment companies
and public treasuries disclose XRP exposure, partnerships and risks in filings long
before anyone writes about it. The feed also remembers which filers it has already
seen per term, so a company's first tracked XRP mention is flagged explicitly.

Endpoint: https://efts.sec.gov/LATEST/search-index (public JSON, Elasticsearch-style).
SEC fair-access rules require a descriptive User-Agent with a contact address.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import re
from typing import Any, Callable
from urllib.parse import urlencode

from discovery.base import DiscoveryResult
from discovery.http import BoundedHttpClient, DiscoveryHttpError
from discovery.models import DiscoveryCandidate

FULLTEXT_SOURCE_ID = "sec-edgar-fulltext"
FULLTEXT_METHOD = "sec_edgar_fulltext"
FULLTEXT_URL = "https://efts.sec.gov/LATEST/search-index"
KNOWN_FILERS_KEY = "edgar_known_filers"
MAX_KNOWN_PER_TERM = 3000
_ADSH = re.compile(r"^\d{10}-\d{2}-\d{6}$")
_FORM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 /-]{0,19}$")


def validate_sec_fulltext_source(source: object) -> dict[str, Any]:
    required = {
        "source_id", "name", "authority_tier", "category", "discovery_method", "source_url",
        "enabled", "lookback_days", "search_terms", "forms", "max_items",
    }
    if not isinstance(source, dict) or set(source) != required:
        raise ValueError(f"SEC full-text source must have exactly {sorted(required)}")
    if source["source_id"] != FULLTEXT_SOURCE_ID or source["discovery_method"] != FULLTEXT_METHOD:
        raise ValueError("unexpected SEC full-text source_id or discovery_method")
    if source["source_url"] != FULLTEXT_URL:
        raise ValueError("source_url must be the official EDGAR full-text search endpoint")
    if type(source["enabled"]) is not bool:
        raise ValueError("enabled must be boolean")
    if type(source["authority_tier"]) is not int or source["authority_tier"] != 1:
        raise ValueError("authority_tier must be 1")
    if type(source["lookback_days"]) is not int or not 1 <= source["lookback_days"] <= 30:
        raise ValueError("lookback_days must be an integer from 1 to 30")
    terms = source["search_terms"]
    if not isinstance(terms, list) or not 1 <= len(terms) <= 8 or any(
        not isinstance(term, str) or not term.strip() for term in terms
    ):
        raise ValueError("search_terms must contain 1 to 8 non-empty strings")
    forms = source["forms"]
    if not isinstance(forms, list) or len(forms) > 30 or any(
        not isinstance(form, str) or not _FORM.match(form) for form in forms
    ):
        raise ValueError("forms must be a list of up to 30 SEC form codes")
    if type(source["max_items"]) is not int or not 1 <= source["max_items"] <= 100:
        raise ValueError("max_items must be an integer from 1 to 100")
    return source


def _display_name(raw: str) -> str:
    # "ACME CORP  (ACME)  (CIK 0000123456)" -> "ACME CORP (ACME)"
    name = re.sub(r"\s*\(CIK \d+\)\s*$", "", str(raw or "")).strip()
    return " ".join(name.split())


def parse_fulltext_hits(payload: bytes) -> list[dict[str, Any]]:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid EDGAR full-text JSON") from exc
    hits = (value.get("hits") or {}).get("hits") if isinstance(value, dict) else None
    if not isinstance(hits, list):
        keys = sorted(value)[:8] if isinstance(value, dict) else type(value).__name__
        raise ValueError(f"EDGAR full-text response is missing hits (top-level keys: {keys})")
    rows = []
    for hit in hits:
        if not isinstance(hit, dict) or not isinstance(hit.get("_source"), dict):
            continue
        src = hit["_source"]
        hit_id = str(hit.get("_id") or "")
        adsh = str(src.get("adsh") or hit_id.split(":", 1)[0])
        filename = hit_id.split(":", 1)[1] if ":" in hit_id else ""
        ciks = [str(c).lstrip("0") for c in src.get("ciks") or [] if str(c).strip("0")]
        names = [_display_name(n) for n in src.get("display_names") or [] if str(n).strip()]
        form = str(src.get("form") or src.get("file_type") or "").strip()
        file_date = str(src.get("file_date") or "")
        if not (_ADSH.match(adsh) and ciks and names and form and re.match(r"^\d{4}-\d{2}-\d{2}$", file_date)):
            continue
        folder = f"https://www.sec.gov/Archives/edgar/data/{ciks[0]}/{adsh.replace('-', '')}"
        url = f"{folder}/{filename}" if re.match(r"^[\w.-]+$", filename) else f"{folder}/{adsh}-index.htm"
        rows.append({
            "adsh": adsh, "ciks": ciks, "company": names[0], "form": form, "file_date": file_date,
            "description": " ".join(str(src.get("file_description") or "").split()),
            "url": url,
        })
    return rows


class SECEdgarFullTextDiscovery:
    source_id = FULLTEXT_SOURCE_ID
    discovery_method = FULLTEXT_METHOD

    def __init__(self, source: dict[str, Any], *, http: BoundedHttpClient | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.source = validate_sec_fulltext_source(source)
        contact = os.environ.get("SEC_CONTACT_EMAIL", "").strip() or "contact-unset"
        self.http = http or BoundedHttpClient(user_agent=f"XRPIntelligenceFeed/0.5 {contact}")
        self.now = now

    def _url(self, term: str, start: str, end: str, *, with_forms: bool = True) -> str:
        params = {"q": term, "dateRange": "custom", "startdt": start, "enddt": end}
        if with_forms and self.source["forms"]:
            # EDGAR's own search UI sends category=custom alongside a forms filter.
            params["category"] = "custom"
            params["forms"] = ",".join(self.source["forms"])
        return f"{FULLTEXT_URL}?{urlencode(params)}"

    def _search(self, term: str, start: str, end: str) -> tuple[list[dict[str, Any]], str]:
        """Return (rows, note). Falls back to an unfiltered query + local form filter."""
        allowed = {form.upper() for form in self.source["forms"]}
        note = "forms-filter"
        for with_forms in ((True, False) if allowed else (False,)):
            response = self.http.get(self._url(term, start, end, with_forms=with_forms),
                                     expected_content_types=("application/json",))
            if response.status_code != 200:
                raise DiscoveryHttpError(f"HTTP {response.status_code}", kind="http_status",
                                         status_code=response.status_code)
            rows = parse_fulltext_hits(response.content)
            try:
                total = json.loads(response.content.decode("utf-8")).get("hits", {}).get("total", {})
                total = total.get("value") if isinstance(total, dict) else total
            except (ValueError, AttributeError, UnicodeDecodeError):
                total = "?"
            if not with_forms and allowed:
                rows = [row for row in rows if row["form"].upper() in allowed]
                note = "local-filter"
            print(f"EDGAR full-text: term={term} window={start}..{end} mode={note} "
                  f"total_hits={total} kept={len(rows)}")
            if rows or not with_forms:
                return rows, note
        return [], note

    def collect(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        fetched_at = self.now()
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        if not self.source["enabled"]:
            return DiscoveryResult(self.source_id, self.discovery_method, "not_configured", fetched_at=fetched_at)

        stored = (((source_state or {}).get("sources") or {}).get(self.source_id) or {}).get("pagination") or {}
        known: dict[str, list[str]] = stored.get(KNOWN_FILERS_KEY) if isinstance(stored.get(KNOWN_FILERS_KEY), dict) else {}
        # First run (or only empty runs so far): learn who already files about XRP, flag nobody.
        baseline = not any(isinstance(ciks, list) and ciks for ciks in known.values())
        start = (fetched_at - timedelta(days=self.source["lookback_days"])).date().isoformat()
        end = fetched_at.date().isoformat()

        filings: dict[str, dict[str, Any]] = {}
        errors: list[str] = []
        updated_known = {term: list(known.get(term, [])) for term in self.source["search_terms"]}
        for term in self.source["search_terms"]:
            try:
                rows, _ = self._search(term, start, end)
            except DiscoveryHttpError as exc:
                errors.append(f"EDGAR full-text {term}: {exc.kind}" + (f" (HTTP {exc.status_code})" if exc.status_code else ""))
                continue
            except ValueError as exc:
                errors.append(f"EDGAR full-text {term}: {exc}")
                continue
            seen_for_term = set(updated_known[term])
            for row in rows:
                entry = filings.setdefault(row["adsh"], {**row, "terms": [], "first_mention_terms": []})
                if term not in entry["terms"]:
                    entry["terms"].append(term)
                cik = row["ciks"][0]
                if cik not in seen_for_term:
                    if not baseline:
                        entry["first_mention_terms"].append(term)
                    seen_for_term.add(cik)
                    updated_known[term].append(cik)
            updated_known[term] = updated_known[term][-MAX_KNOWN_PER_TERM:]

        candidates = []
        for row in sorted(filings.values(), key=lambda r: r["file_date"], reverse=True)[: self.source["max_items"]]:
            terms = ", ".join(t.strip('"') for t in row["terms"])
            title = f"{row['company']} files {row['form']} mentioning {terms}"
            first = ""
            if row["first_mention_terms"]:
                first = (" This is the first filing mentioning "
                         + ", ".join(t.strip('"') for t in row["first_mention_terms"])
                         + " from this filer that the feed has tracked.")
            summary = (
                f"SEC EDGAR full-text search: {row['company']} (CIK {row['ciks'][0]}) filed a {row['form']} "
                f"on {row['file_date']} whose text mentions {terms}."
                + (f" Document: {row['description']}." if row["description"] else "")
                + first
            )
            published = datetime.fromisoformat(row["file_date"]).replace(tzinfo=timezone.utc)
            candidates.append(DiscoveryCandidate(
                title=title[:300], url=row["url"], source=self.source["name"], published_at=published,
                summary=summary[:1000], source_type="discovery", source_id=self.source_id,
                authority_tier=1, category=self.source["category"], source_native_id=row["adsh"],
                candidate_id=f"{self.source_id}:{row['adsh']}", discovery_method=self.discovery_method,
                source_url=FULLTEXT_URL, document_type=f"SEC {row['form']}", primary_url=row["url"],
                provenance=[FULLTEXT_URL, row["url"]], collected_at=fetched_at,
                first_seen_at=fetched_at, last_seen_at=fetched_at,
                source_native_metadata={
                    "adsh": row["adsh"], "form": row["form"], "ciks": row["ciks"],
                    "focus_terms": [t.strip('"') for t in row["terms"]],
                    "first_tracked_mention": bool(row["first_mention_terms"]),
                },
            ))

        status = "failed" if errors and not filings and len(errors) == len(self.source["search_terms"]) else (
            "partial" if errors else ("success" if candidates else "empty"))
        return DiscoveryResult(
            self.source_id, self.discovery_method, status, candidates=candidates,
            fetched_at=fetched_at, errors=errors,
            pagination={KNOWN_FILERS_KEY: updated_known} if status != "failed" else {},
        )
