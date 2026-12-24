"""CFTC product filings: new contracts that exchanges self-certify or submit for approval.

When an exchange lists a new contract it files it with the CFTC (Regulation 40.2
self-certification or 40.3 approval). These filings never appear in the press-release
feed, so a contract such as ForecastEx's "XRP Price Forecast Contract" (Dec 14, 2026)
was invisible to the bot. The CFTC lists every filing on one table,
/IndustryOversight/IndustryFilings/TradingOrganizationProducts, which can be filtered
by exchange code (?Organization=FEX). Each run reads the first page for each
configured exchange and keeps only rows whose product name names XRP, the XRP Ledger,
Ripple or RLUSD.

The table's columns are Organization, Product Name, Type, Status, Date, Category,
Subcategory, Remarks and Documents. Parsing goes by header names, so a column that
moves or is added does not break it, and each row's identity is the numeric filing id
in its Documents link (/TradingOrganizationProducts/<id>).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import re
from typing import Any, Callable
from urllib.parse import quote, urljoin, urlsplit

from discovery.base import DiscoveryResult
from discovery.http import BoundedHttpClient, DiscoveryHttpError
from discovery.models import DiscoveryCandidate
from storage.discovery_state import JsonDiscoveryState

CFTC_PRODUCTS_SOURCE_ID = "cftc-product-filings"
CFTC_PRODUCTS_METHOD = "cftc_product_filings_html"
CFTC_PRODUCTS_URL = "https://www.cftc.gov/IndustryOversight/IndustryFilings/TradingOrganizationProducts"
_HOSTS = {"www.cftc.gov", "cftc.gov"}
_FILING_PATH = re.compile(r"^/IndustryOversight/IndustryFilings/TradingOrganizationProducts/(\d{1,10})/?$")
_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_ORG_CODE = re.compile(r"^[A-Z0-9][A-Z0-9 ]{0,14}$")

# Case-sensitive so "xrp" in an unrelated slug or "ripple effect" in prose do not match.
_XRP_TERMS = re.compile(r"\b(?:XRP|XRPL|XRP Ledger|Ripple|RLUSD|Ripple USD)\b")

# Exchange codes the CFTC uses on this table. Unknown codes are shown as the code.
ORGANIZATION_NAMES = {
    "FEX": "ForecastEx (Interactive Brokers)",
    "KEX": "Kalshi",
    "COIN": "Coinbase Derivatives",
    "CME": "CME",
    "CBOT": "CBOT",
    "CFE": "Cboe Futures Exchange",
    "BTNL": "Bitnomial",
    "GMNI": "Gemini Titan",
    "QCEX": "QCX (Polymarket US)",
    "CDNA": "Crypto.com Derivatives North America",
    "ICE US": "ICE Futures U.S.",
    "NYMEX": "NYMEX",
    "MIAX": "MIAX Futures",
    "LEX": "LedgerX",
    "PROPHX": "ProphetX",
    "TRENDEX": "Trendex",
}

_STATUS_PHRASES = {
    "certified": "self-certified",
    "approved": "won CFTC approval for",
    "approval pending": "asked the CFTC to approve",
    "approval pending (45/90)": "asked the CFTC to approve",
    "withdrawn": "withdrew",
    "disapproved": "was denied CFTC approval for",
}


def validate_cftc_products_source(source: object) -> dict[str, Any]:
    required = {"source_id", "name", "authority_tier", "category", "discovery_method",
                "source_url", "enabled", "lookback_days", "organizations", "max_items"}
    if not isinstance(source, dict) or set(source) != required:
        raise ValueError(f"CFTC product filings source must have exactly {sorted(required)}")
    for key in ("source_id", "name", "category", "discovery_method", "source_url"):
        if not isinstance(source[key], str) or not source[key].strip():
            raise ValueError(f"{key} must be a non-empty string")
    if source["source_id"] != CFTC_PRODUCTS_SOURCE_ID:
        raise ValueError(f"source_id must be {CFTC_PRODUCTS_SOURCE_ID!r}")
    if source["discovery_method"] != CFTC_PRODUCTS_METHOD:
        raise ValueError(f"discovery_method must be {CFTC_PRODUCTS_METHOD!r}")
    if source["source_url"] != CFTC_PRODUCTS_URL:
        raise ValueError("source_url must be the official CFTC product filings page")
    if type(source["authority_tier"]) is not int or source["authority_tier"] != 1:
        raise ValueError("CFTC authority_tier must be 1")
    if type(source["enabled"]) is not bool:
        raise ValueError("enabled must be boolean")
    if type(source["lookback_days"]) is not int or not 1 <= source["lookback_days"] <= 60:
        raise ValueError("lookback_days must be an integer from 1 to 60")
    if type(source["max_items"]) is not int or not 1 <= source["max_items"] <= 50:
        raise ValueError("max_items must be an integer from 1 to 50")
    orgs = source["organizations"]
    if (not isinstance(orgs, list) or not 1 <= len(orgs) <= 20
            or any(not isinstance(code, str) or not _ORG_CODE.fullmatch(code) for code in orgs)
            or len(set(orgs)) != len(orgs)):
        raise ValueError("organizations must be 1 to 20 distinct CFTC exchange codes")
    return source


def organization_url(code: str) -> str:
    return f"{CFTC_PRODUCTS_URL}?Organization={quote(code)}"


class _TableParser(HTMLParser):
    """Collect header labels and, per body row, cell texts and the links in each cell."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.headers: list[str] = []
        self.rows: list[list[dict[str, Any]]] = []
        self._row: list[dict[str, Any]] | None = None
        self._cell: dict[str, Any] | None = None
        self._cell_tag = ""
        self._href: str | None = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript"}:
            self._skip += 1
        elif tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = {"text": [], "links": []}
            self._cell_tag = tag
        elif tag == "a" and self._cell is not None:
            self._href = dict(attrs).get("href") or ""

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript"}:
            self._skip = max(0, self._skip - 1)
        elif tag == "a":
            if self._cell is not None and self._href is not None:
                self._cell["links"].append(self._href)
            self._href = None
        elif tag in {"td", "th"} and self._cell is not None and self._row is not None:
            self._cell["text"] = " ".join("".join(self._cell["text"]).split())
            self._cell["tag"] = self._cell_tag
            self._row.append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row and all(cell["tag"] == "th" for cell in self._row):
                if not self.headers:
                    self.headers = [cell["text"].casefold() for cell in self._row]
            elif self._row:
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if not self._skip and self._cell is not None:
            self._cell["text"].append(data)


def _filing_identity(href: str) -> tuple[str, str] | None:
    absolute = urljoin(CFTC_PRODUCTS_URL + "/", href.strip())
    parts = urlsplit(absolute)
    if parts.scheme != "https" or (parts.hostname or "").casefold() not in _HOSTS:
        return None
    match = _FILING_PATH.fullmatch(parts.path)
    if not match:
        return None
    filing_id = match.group(1)
    return filing_id, f"{CFTC_PRODUCTS_URL}/{filing_id}"


def _date(text: str) -> datetime | None:
    match = _DATE.search(text or "")
    if not match:
        return None
    month, day, year = (int(part) for part in match.groups())
    try:
        return datetime(year, month, day, tzinfo=timezone.utc)
    except ValueError:
        return None


_DEFAULT_COLUMNS = ["organization", "product name", "type", "status", "date", "category",
                    "subcategory", "remarks", "documents"]


def parse_cftc_product_filings(page: str) -> list[dict[str, Any]]:
    """Return [{filing_id, url, organization, product, type, status, date, category,
    subcategory}] in page order, one per filing id."""
    parser = _TableParser()
    parser.feed(page)
    headers = parser.headers or _DEFAULT_COLUMNS
    filings: dict[str, dict[str, Any]] = {}
    for row in parser.rows:
        cells = {headers[index]: cell for index, cell in enumerate(row) if index < len(headers)}
        identity = None
        for cell in row:
            for href in cell["links"]:
                identity = _filing_identity(href)
                if identity:
                    break
            if identity:
                break
        product = cells.get("product name", {}).get("text", "")
        if identity is None or not product:
            continue
        filing_id, url = identity
        filings.setdefault(filing_id, {
            "filing_id": filing_id, "url": url,
            "organization": cells.get("organization", {}).get("text", ""),
            "product": product[:300],
            "type": cells.get("type", {}).get("text", ""),
            "status": cells.get("status", {}).get("text", ""),
            "date": _date(cells.get("date", {}).get("text", "")),
            "category": cells.get("category", {}).get("text", ""),
            "subcategory": cells.get("subcategory", {}).get("text", ""),
        })
    return list(filings.values())


def names_xrp(product: str) -> bool:
    return bool(_XRP_TERMS.search(product or ""))


def _status_verb(filing: dict[str, Any]) -> str:
    status = filing["status"].strip().casefold()
    verb = _STATUS_PHRASES.get(status)
    if verb is None:
        verb = next((phrase for key, phrase in _STATUS_PHRASES.items() if status.startswith(key)),
                    "filed")
    return verb


def filing_title(filing: dict[str, Any]) -> str:
    org = ORGANIZATION_NAMES.get(filing["organization"], filing["organization"] or "An exchange")
    verb = _status_verb(filing)
    suffix = " with the CFTC" if verb in {"self-certified", "filed", "withdrew"} else ""
    return f"{org} {verb} the {filing['product']}{suffix}"


def _drop_superseded_withdrawals(filings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A withdrawn filing that the same exchange refiled under the same name is the old copy,
    not news (ForecastEx withdrew its Dec 9 XRP filing after the Dec 14 one was certified)."""
    live = {(f["organization"], f["product"].casefold()) for f in filings
            if f["status"].strip().casefold() != "withdrawn"}
    return [f for f in filings
            if f["status"].strip().casefold() != "withdrawn"
            or (f["organization"], f["product"].casefold()) not in live]


class CFTCProductFilingsDiscovery:
    source_id = CFTC_PRODUCTS_SOURCE_ID
    discovery_method = CFTC_PRODUCTS_METHOD

    def __init__(self, source: dict[str, Any], *, http: BoundedHttpClient | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.source = validate_cftc_products_source(source)
        self.http = http or BoundedHttpClient(user_agent="XRPIntelligenceFeed/0.3")
        self.now = now

    def collect(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        fetched_at = self.now()
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        if not self.source["enabled"]:
            return DiscoveryResult(self.source_id, self.discovery_method, "not_configured",
                                   fetched_at=fetched_at)
        state = source_state if isinstance(source_state, dict) else {}
        errors: list[str] = []
        state_updates: dict[str, dict[str, str]] = {}
        unchanged = 0
        read_rows = 0
        filings: dict[str, dict[str, Any]] = {}
        for code in self.source["organizations"]:
            feed_id = f"org-{code.replace(' ', '_')}"
            validators = JsonDiscoveryState.request_validators(state, self.source_id, feed_id)
            url = organization_url(code)
            try:
                response = self.http.get(
                    url, etag=validators.get("etag", ""),
                    last_modified=validators.get("last_modified", ""),
                    expected_content_types=("text/html", "application/xhtml+xml"),
                )
            except DiscoveryHttpError as exc:
                detail = f" (HTTP {exc.status_code})" if exc.status_code else ""
                errors.append(f"CFTC product filings {code}: {exc.kind}{detail}")
                continue
            if response.status_code == 304:
                unchanged += 1
                kept = {key: response.headers.get(key, validators.get(key, ""))
                        for key in ("etag", "last_modified")}
                state_updates[feed_id] = {k: v for k, v in kept.items() if v}
                continue
            if response.status_code != 200:
                errors.append(f"CFTC product filings {code}: unexpected HTTP status {response.status_code}")
                continue
            rows = parse_cftc_product_filings(response.content.decode("utf-8", errors="replace"))
            read_rows += len(rows)
            for row in rows:
                # The filter shows the exchange's own rows; trust the row's code when present.
                row["organization"] = row["organization"] or code
                if names_xrp(row["product"]):
                    filings.setdefault(row["filing_id"], row)
            state_updates[feed_id] = {key: response.headers[key]
                                      for key in ("etag", "last_modified") if response.headers.get(key)}

        if not read_rows and not unchanged and not errors:
            errors.append("CFTC product filings: no filing rows found on any exchange page")
        cutoff = fetched_at - timedelta(days=self.source["lookback_days"])
        kept_filings = [f for f in _drop_superseded_withdrawals(list(filings.values()))
                        if f["date"] is None or f["date"] >= cutoff]
        kept_filings.sort(key=lambda f: (f["date"] or fetched_at, f["filing_id"]), reverse=True)
        candidates: list[DiscoveryCandidate] = []
        for filing in kept_filings[: self.source["max_items"]]:
            published = filing["date"] or fetched_at
            if published > fetched_at:
                published = fetched_at
            org_name = ORGANIZATION_NAMES.get(filing["organization"], filing["organization"])
            when = (filing["date"].strftime("%B %d, %Y").replace(" 0", " ")
                    if filing["date"] else "an unlisted date")
            kind = ", ".join(part for part in (filing["category"], filing["subcategory"]) if part)
            summary = (f"CFTC product filing: {org_name} ({filing['organization']}) "
                       f"{_status_verb(filing)} the {filing['product']} on {when}. "
                       f"Type: {filing['type'] or 'not listed'}."
                       + (f" CFTC category: {kind}." if kind else "")
                       + " A self-certified contract can list without CFTC approval; the CFTC can still"
                         " stay or review it.")
            candidates.append(DiscoveryCandidate(
                title=filing_title(filing), url=filing["url"], source=self.source["name"],
                published_at=published, summary=summary, source_type="discovery",
                source_id=self.source_id, authority_tier=1, category=self.source["category"],
                source_native_id=filing["filing_id"],
                candidate_id=f"{self.source_id}:{filing['filing_id']}",
                discovery_method=self.discovery_method,
                source_url=organization_url(filing["organization"] or self.source["organizations"][0]),
                primary_url=filing["url"],
                provenance=[organization_url(filing["organization"]), filing["url"]],
                document_type="CFTC Product Filing", collected_at=fetched_at,
                source_native_metadata={
                    "organization": filing["organization"], "product": filing["product"],
                    "status": filing["status"], "type": filing["type"],
                    "filing_date": filing["date"].date().isoformat() if filing["date"] else "",
                    "subcategory": filing["subcategory"],
                },
            ))
        if candidates:
            status = "partial" if errors else "success"
        elif errors and not read_rows and not unchanged:
            status = "failed"
        elif errors:
            status = "partial"
        elif unchanged == len(self.source["organizations"]):
            status = "not_modified"
        else:
            status = "empty"
        return DiscoveryResult(self.source_id, self.discovery_method, status,
                               candidates=candidates, fetched_at=fetched_at, errors=errors,
                               state_updates=state_updates)
