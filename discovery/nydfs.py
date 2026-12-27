"""New York's financial regulator (NYDFS): crypto and stablecoin news only.

NYDFS supervises RLUSD's issuer, licenses crypto firms (the BitLicense) and writes New
York's stablecoin rules. Three of its pages are read: the newsroom, industry letters
(guidance) and enforcement actions. Most of what NYDFS publishes is about insurance and
mortgages, so an item counts only when

  * its headline or NYDFS's own category is about crypto, or
  * it is an order against a known crypto company, or
  * it is a press release that mentions crypto at least three times.

Each new press release is opened once for that last check. A press release and the letter
or order it announces come out the same day; only the press release is kept.

What this can't see: pages posted more than a few days after the date they carry, orders
published only as a PDF against a crypto company not in the list below, and license
approvals, which NYDFS adds to a list of names without an announcement.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import html
import re
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from discovery.base import DiscoveryResult
from discovery.change_events import check_int, check_source, never_raise, stored_progress, utc
from discovery.http import BoundedHttpClient, DiscoveryHttpError
from discovery.models import DiscoveryCandidate
from intelligence.article_text import extract_article_text

NYDFS_SOURCE_ID = "nydfs-crypto"
NYDFS_METHOD = "nydfs_pages_html"
NYDFS_ROOT = "https://www.dfs.ny.gov/"
NYDFS_KEY = "nydfs_releases"
NEWSROOM = NYDFS_ROOT + "Newsroom"
LETTERS = NYDFS_ROOT + "industry_guidance/industry_letters"
ORDERS = NYDFS_ROOT + "industry_guidance/enforcement_actions"
_REGULATOR = "New York State Department of Financial Services"
_CRYPTO = re.compile(
    r"\bvirtual[- ]currenc|\bcrypto(?!graph)|\bstable\s?coin|\bblock\s?chain|\bdigital[- ](?:asset|currenc|token)|"
    r"\bbit\s?license|\btokeni[sz]|\bbitcoin|\bethereum\b|\bripple\b|\bRLUSD\b|\bXRP\b|\bUSDC\b", re.IGNORECASE)
_CRYPTO_FIRMS = re.compile(
    r"\bripple\b|\bstandard custody\b|\bpaxos\b|\bcoinbase\b|\bgemini\b|\bcircle internet\b|\bbitgo\b|"
    r"\bbitstamp\b|\brobinhood crypto\b|\bgenesis global\b|\bbitflyer\b|\bbitpay\b|\bkraken\b|\bpayward\b|"
    r"\banchorage digital\b|\bmoonpay\b|\bbakkt\b|\betoro\b|\bzero hash\b|\bnydig\b|\bblock, inc|\bfireblocks\b|"
    r"\bcrypto\.com\b|\bbinance\b|\btether\b|\bfidelity digital\b", re.IGNORECASE)
_MENTIONS = 3
_MAX_READS = 6
_CARD = re.compile(
    r'listing-view__card-headline.*?<a href="([^"]+)"[^>]*>(.*?)</a>.*?<time datetime="([^"]+)"', re.DOTALL)
_ROW = re.compile(r"<tr>\s*<td[^>]*>\s*(\d{4}-\d{2}-\d{2})\s*</td>\s*<td[^>]*>(.*?)</td>\s*<td[^>]*>(.*?)</td>",
                  re.DOTALL)
_LINK = re.compile(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', re.DOTALL)


def validate_nydfs_source(source: object) -> dict[str, Any]:
    source = check_source(source, source_id=NYDFS_SOURCE_ID, method=NYDFS_METHOD, url=NYDFS_ROOT,
                          extra=("lookback_days",))
    check_int(source, "lookback_days", 1, 30)
    return source


def _text(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _official(link: str) -> str | None:
    url = urljoin(NYDFS_ROOT, html.unescape(link).strip())
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in {"www.dfs.ny.gov", "dfs.ny.gov"}:
        return None
    return url


def parse_newsroom(page: str) -> list[dict[str, Any]]:
    items = []
    for link, title, stamp in _CARD.findall(page):
        url = _official(link)
        try:
            published = utc(datetime.fromisoformat(stamp))
        except ValueError:
            continue
        if url and _text(title):
            items.append({"kind": "release", "url": url, "title": _text(title), "category": "",
                          "published": published})
    return items


def parse_table(page: str, kind: str) -> list[dict[str, Any]]:
    """Industry letters and enforcement actions share one table layout."""
    items = []
    for day, cell, category in _ROW.findall(page):
        link = _LINK.search(cell)
        url = _official(link.group(1)) if link else None
        try:
            published = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if url:
            items.append({"kind": kind, "url": url, "category": _text(category), "published": published,
                          "title": _text(link.group(2)) if kind == "letter" else
                          re.split(r"\s*Satisfaction Date", _text(cell))[0]})
    return items


def is_crypto(item: dict[str, Any]) -> bool:
    if _CRYPTO.search(f"{item['title']} {item['category']}"):
        return True
    return item["kind"] == "order" and bool(_CRYPTO_FIRMS.search(item["title"]))


class NYDFSDiscovery:
    source_id = NYDFS_SOURCE_ID
    discovery_method = NYDFS_METHOD

    def __init__(self, source: dict[str, Any], *, http: BoundedHttpClient | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.source = validate_nydfs_source(source)
        self.http = http or BoundedHttpClient(user_agent="XRPIntelligenceFeed/0.5")
        self.now = now

    def _page(self, url: str) -> str:
        response = self.http.get(url, expected_content_types=("text/html", "application/xhtml+xml"))
        return response.content.decode("utf-8", errors="replace")

    def _candidate(self, item: dict[str, Any], body: str, now: datetime) -> DiscoveryCandidate:
        title = item["title"]
        if item["kind"] == "letter":
            lead, title = "Industry letter", f"{_REGULATOR} issues letter: {title}"
        elif item["kind"] == "order":
            lead = "Enforcement action"
            title = title if title.startswith("New York") else f"New York State {title}"
        else:
            lead = "Press release"
        summary = f"{lead} from the {_REGULATOR} (NYDFS), which licenses crypto companies in the state."
        if body:
            # The page repeats the headline first; the news starts after it.
            text = "\n".join(line for line in body.split("\n") if line.strip() != item["title"])
            summary += " " + " ".join(text.split())[:900]
        native_id = urlsplit(item["url"]).path.rstrip("/").rsplit("/", 1)[-1].casefold()
        return DiscoveryCandidate(
            title=title[:280], url=item["url"], source=self.source["name"], published_at=item["published"],
            summary=summary, source_type="discovery", source_id=self.source_id, authority_tier=1,
            category=self.source["category"], source_native_id=native_id,
            candidate_id=f"{self.source_id}:{native_id}", discovery_method=self.discovery_method,
            source_url={"release": NEWSROOM, "letter": LETTERS, "order": ORDERS}[item["kind"]],
            document_type=f"NYDFS {lead.casefold()}", primary_url=item["url"],
            provenance=[NYDFS_ROOT, item["url"]], collected_at=now, first_seen_at=now, last_seen_at=now,
            source_native_metadata={"kind": item["kind"], "category": item["category"]},
        )

    @never_raise
    def collect(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        now = self.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        def result(status: str, **kwargs: Any) -> DiscoveryResult:
            return DiscoveryResult(self.source_id, self.discovery_method, status, fetched_at=now, **kwargs)

        if not self.source["enabled"]:
            return result("not_configured")
        items: list[dict[str, Any]] = []
        errors: list[str] = []
        for url, parse in ((NEWSROOM, parse_newsroom), (LETTERS, lambda p: parse_table(p, "letter")),
                           (ORDERS, lambda p: parse_table(p, "order"))):
            try:
                found = parse(self._page(url))
            except DiscoveryHttpError as exc:
                detail = f" (HTTP {exc.status_code})" if exc.status_code else ""
                errors.append(f"NYDFS {urlsplit(url).path}: {exc.kind}{detail}")
                continue
            if not found:
                errors.append(f"NYDFS {urlsplit(url).path}: no items found (layout changed?)")
            items += found
        if not items:
            return result("failed", errors=errors)

        cutoff = now - timedelta(days=self.source["lookback_days"])
        # {url: excerpt of a release about crypto, or "" for one that isn't}
        verdicts = stored_progress(source_state, self.source_id, NYDFS_KEY).get("verdicts")
        verdicts = {k: v for k, v in (verdicts if isinstance(verdicts, dict) else {}).items()
                    if isinstance(v, str)}
        kept: dict[str, str] = {}
        chosen: list[tuple[dict[str, Any], str]] = []
        reads = 0
        for item in items:
            if not cutoff <= item["published"] <= now + timedelta(days=1):
                continue
            body = ""
            if item["kind"] == "release":
                url = item["url"]
                if url in verdicts:
                    kept[url] = verdicts[url]
                elif reads < _MAX_READS:
                    reads += 1
                    try:
                        text = extract_article_text(self._page(url))
                        about = is_crypto(item) or len(_CRYPTO.findall(text)) >= _MENTIONS
                        kept[url] = text[:1500] if about else ""
                    except DiscoveryHttpError as exc:  # not recorded, so the next run tries again
                        errors.append(f"NYDFS {urlsplit(url).path}: {exc.kind}")
                body = kept.get(url, "")
                if not body and not is_crypto(item):
                    continue
            elif not is_crypto(item):
                continue
            chosen.append((item, body))
        release_days = {item["published"].date() for item, _ in chosen if item["kind"] == "release"}
        candidates: dict[str, DiscoveryCandidate] = {}
        for item, body in chosen:
            day = item["published"].date()
            if item["kind"] != "release" and any(abs((day - other).days) <= 1 for other in release_days):
                continue
            candidate = self._candidate(item, body, now)
            candidates.setdefault(candidate.candidate_id, candidate)
        return result("partial" if errors else "success", candidates=list(candidates.values()),
                      errors=errors, pagination={NYDFS_KEY: {"verdicts": kept}})
