"""One Google News search for XRP funds becoming available at a broker, bank or adviser.

The other Google News sources each read one site. Fund access news ("Vanguard opens XRP ETF
access") can come from any outlet, so this search is open and the filter is on the results: the
publisher has to be on the source's own list, and the headline has to name an XRP fund, a place to
buy it, and the change. Holdings filings, flows and price talk use the same names and are dropped.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

import feedparser

from discovery.base import DiscoveryResult
from discovery.change_events import never_raise, utc
from discovery.google_news_official_rss import (_clean, _google_link, _published, _publisher_article_url)
from discovery.http import BoundedHttpClient, DiscoveryHttpError
from discovery.models import DiscoveryCandidate

FUND_ACCESS_METHOD = "google_news_fund_access"
_HOST = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+$")

_FUND = re.compile(
    r"\b(?:XRPC|XRPZ|GXRP|TOXR|XRPR)\b"
    r"|\bXRP\b.*\b(?:ETFs?|ETPs?|funds?|trust)\b|\b(?:ETFs?|ETPs?|funds?)\b.*\bXRP\b", re.IGNORECASE)
_PLACE = re.compile(
    r"\b(?:Fidelity|Schwab|Vanguard|Merrill|Morgan Stanley|Wells Fargo|J\.?P\.? ?Morgan|UBS|Citi(?:bank|group)?|"
    r"Bank of America|Goldman Sachs|Edward Jones|Raymond James|LPL|Ameriprise|Robinhood|E-?\*?Trade|"
    r"Interactive Brokers|SoFi|Webull|eToro|TradeStation|Ally|broker(?:s|age|ages)?|wirehouses?|"
    r"wealth|advis[eo]rs?|clients|customers|retirement|401\(k\)s?|IRAs?)\b", re.IGNORECASE)
_ACCESS = re.compile(
    r"\b(?:available|availability|access(?:ible)?|open(?:s|ed|ing)?|allow(?:s|ed|ing)?|lets?|permit(?:s|ted)?|"
    r"offer(?:s|ed|ing)?|add(?:s|ed|ing)?|list(?:s|ed|ing)?|launch(?:es|ed|ing)?|roll(?:s|ed|ing)? out|"
    r"enabl(?:es?|ed|ing)|approv(?:es?|ed|al)|recommend(?:s|ed)?|trading|unblocks?|lifts?|restrict(?:s|ed)?|"
    r"block(?:s|ed)?|halts?|removes?|drops?)\b", re.IGNORECASE)
_NOT_ACCESS = re.compile(
    r"\bpresale\b|\bprice (?:prediction|analysis|forecast|target)|\bpredict|\bforecast|\bdisclos|\bholdings?\b|"
    r"\bstakes?\b|\bexposure\b|\b(?:in|out)flows?\b|\b13F\b|\bcollateral\b|\bcould\b|\bmight\b|"
    r"^(?:how|what|why|should|can|will)\b|\bhow to\b|\?", re.IGNORECASE)


def names_fund_access(title: str) -> bool:
    return bool(_FUND.search(title) and _PLACE.search(title) and _ACCESS.search(title)
                and not _NOT_ACCESS.search(title))


def validate_fund_access_source(source: object) -> dict[str, Any]:
    required = {"source_id", "name", "authority_tier", "category", "discovery_method",
                "source_url", "enabled", "lookback_days", "max_items", "publishers"}
    if not isinstance(source, dict) or set(source) != required:
        raise ValueError(f"fund access source must have exactly {sorted(required)}")
    for key in ("source_id", "name", "category"):
        if not isinstance(source[key], str) or not source[key].strip():
            raise ValueError(f"{key} must be a non-empty string")
    if source["discovery_method"] != FUND_ACCESS_METHOD:
        raise ValueError(f"discovery_method must be {FUND_ACCESS_METHOD!r}")
    if type(source["authority_tier"]) is not int or source["authority_tier"] != 2:
        raise ValueError("authority_tier must be 2: these are news outlets and press wires")
    if type(source["enabled"]) is not bool:
        raise ValueError("enabled must be boolean")
    for key, high in (("lookback_days", 30), ("max_items", 100)):
        if type(source[key]) is not int or not 1 <= source[key] <= high:
            raise ValueError(f"{key} must be an integer from 1 to {high}")
    parts = urlsplit(str(source["source_url"]))
    query = parse_qs(parts.query).get("q", [""])[0]
    if (parts.scheme != "https" or parts.hostname != "news.google.com" or parts.path != "/rss/search"
            or not re.search(r"\bXRP\b", query) or not re.search(r"\bwhen:\d+d\b", query)):
        raise ValueError("source_url must be a Google News RSS search naming XRP with a when: limit")
    publishers = source["publishers"]
    if (not isinstance(publishers, dict) or not publishers
            or any(not isinstance(host, str) or not _HOST.match(host)
                   or not isinstance(name, str) or not name.strip()
                   for host, name in publishers.items())):
        raise ValueError("publishers must map lower-case site names to publisher names")
    return source


class FundAccessDiscovery:
    discovery_method = FUND_ACCESS_METHOD

    def __init__(self, source: dict[str, Any], *, http: BoundedHttpClient | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.source = validate_fund_access_source(source)
        self.source_id = source["source_id"]
        self.http = http or BoundedHttpClient(
            user_agent="XRPIntelligenceFeed/0.5 (+bounded Google News RSS discovery)")
        self.now = now

    def _publisher(self, href: str) -> tuple[str, str] | None:
        host = (urlsplit(href).hostname or "").casefold()
        for site, name in self.source["publishers"].items():
            if host == site or host.endswith("." + site):
                return site, name
        return None

    @never_raise
    def collect(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        now = utc(self.now())

        def result(status: str, **kwargs: Any) -> DiscoveryResult:
            return DiscoveryResult(self.source_id, FUND_ACCESS_METHOD, status, fetched_at=now, **kwargs)

        if not self.source["enabled"]:
            return result("not_configured")
        try:
            response = self.http.get(self.source["source_url"], expected_content_types=(
                "application/rss+xml", "application/xml", "text/xml", "application/atom+xml"))
        except DiscoveryHttpError as exc:
            detail = f" (HTTP {exc.status_code})" if exc.status_code else ""
            return result("failed", errors=[f"{self.source['name']}: {exc.kind}{detail}"])
        parsed = feedparser.parse(response.content)
        if response.status_code != 200 or not getattr(parsed, "version", ""):
            return result("failed", errors=[f"{self.source['name']}: no feed (HTTP {response.status_code})"])

        cutoff = now - timedelta(days=self.source["lookback_days"])
        entries = list(parsed.entries)
        candidates: dict[str, DiscoveryCandidate] = {}
        listed = 0
        for entry in entries[: self.source["max_items"]]:
            publisher = self._publisher(_clean((entry.get("source") or {}).get("href")))
            title, link = _clean(entry.get("title")), _google_link(entry.get("link"))
            if publisher is None or not title or link is None:
                continue
            listed += 1
            try:
                published = _published(entry)
            except ValueError:
                continue
            site, name = publisher
            headline = re.sub(rf"\s+-\s+(?:{re.escape(name)}|(?:www\.)?{re.escape(site)})$", "", title,
                              flags=re.IGNORECASE)
            if not cutoff <= published <= now + timedelta(hours=24) or not names_fund_access(headline):
                continue
            native_id = link.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
            direct = _publisher_article_url(entry, site)
            candidates.setdefault(native_id, DiscoveryCandidate(
                title=title, url=direct or link, source=name, published_at=published,
                summary=f"Google News discovery; publisher attribution: {name}. {headline}",
                source_type="discovery", source_id=self.source_id,
                authority_tier=self.source["authority_tier"], category=self.source["category"],
                source_native_id=native_id, candidate_id=f"{self.source_id}:{native_id}",
                discovery_method=FUND_ACCESS_METHOD, source_url=self.source["source_url"],
                document_type="Google News RSS discovery", primary_url=direct or link,
                discovery_lead_url=link,
                provenance=[self.source["source_url"], link] + ([direct] if direct else []),
                collected_at=now, first_seen_at=now, last_seen_at=now,
                source_native_metadata={"publisher_attribution": name},
            ))
        print(f"XRP fund access search: results={len(entries)} from_listed_publishers={listed} "
              f"about_access={len(candidates)}")
        # A quiet week is normal here, so a search that worked counts as a success either way.
        return result("success", candidates=sorted(
            candidates.values(), key=lambda c: (c.published_at, c.source_native_id), reverse=True))
