"""New versions of xrpld (formerly rippled), the software XRP Ledger servers run.

Reads the release feed of github.com/XRPLF/xrpld, which needs no account. Only finished
versions such as 3.5.0 post; betas, release candidates and custom builds don't. When the
notes link the xrpl.org blog post for the version, the alert uses that link, so the blog
post isn't announced a second time.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any, Callable
import xml.etree.ElementTree as ET

from discovery.base import DiscoveryResult
from discovery.change_events import check_int, check_source, never_raise, parse_time
from discovery.http import BoundedHttpClient, DiscoveryHttpError
from discovery.models import DiscoveryCandidate
from discovery.normalization import plain_text

RELEASES_SOURCE_ID = "xrpl-server-releases"
RELEASES_METHOD = "xrpl_releases_atom"
RELEASES_PAGE = "https://github.com/XRPLF/xrpld/releases"
RELEASES_FEED = "https://github.com/XRPLF/xrpld/releases.atom"
_VERSION = re.compile(r"^v?(\d+\.\d+\.\d+)$")
_BLOG = re.compile(r"https://xrpl\.org/blog/\d{4}/[A-Za-z0-9._-]+")
_URGENT = re.compile(r"\bemergency release\b|\bas soon as possible\b|\baction required\b|"
                     r"\bamendment[- ]blocked\b|\bsecurity[- ]sensitive\b", re.IGNORECASE)
_NOTE = re.compile(r"\b(?:feat|fix|perf): (.{12,140}?)(?= by @| in #|$)")


def parse_releases(content: bytes) -> list[dict[str, str]]:
    """Tag, time and notes (HTML) of every entry in GitHub's Atom feed."""
    atom = "{http://www.w3.org/2005/Atom}"
    return [{"tag": (entry.findtext(f"{atom}id") or "").rsplit("/", 1)[-1],
             "updated": entry.findtext(f"{atom}updated") or "",
             "notes": entry.findtext(f"{atom}content") or ""}
            for entry in ET.fromstring(content).iter(f"{atom}entry")]


def validate_xrpl_releases_source(source: object) -> dict[str, Any]:
    source = check_source(source, source_id=RELEASES_SOURCE_ID, method=RELEASES_METHOD,
                          url=RELEASES_PAGE, extra=("lookback_days",))
    check_int(source, "lookback_days", 1, 30)
    return source


def _summary(version: str, notes: str) -> str:
    text = " ".join(re.sub(r"\s+([,.;:])", r"\1", plain_text(notes)).split())
    lead = (f"xrpld {version} is out. It's the software that XRP Ledger servers and validators run "
            "(formerly called rippled).")
    if _URGENT.search(text):
        lead += " The notes tell server operators to upgrade promptly."
    # A full changelog is hundreds of lines; the hand-written notes come first when there are any.
    if "Unfiltered Changes" in text or text.startswith("What's Changed"):
        changes = [" ".join(c.split()) for c in _NOTE.findall(text)][:3]
        detail = f" Changes include: {'; '.join(changes)}." if changes else ""
        # Said only here: hand-written notes explain themselves which features are already on.
        return lead + detail + " New protocol features need a validator vote before they switch on."
    if len(text) > 600:
        text = text[:600].rsplit(". ", 1)[0].rstrip(".") + "."
    return f"{lead} {text}".strip()


class XRPLReleasesDiscovery:
    source_id = RELEASES_SOURCE_ID
    discovery_method = RELEASES_METHOD

    def __init__(self, source: dict[str, Any], *, http: BoundedHttpClient | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.source = validate_xrpl_releases_source(source)
        self.http = http or BoundedHttpClient(user_agent="XRPIntelligenceFeed/0.5")
        self.now = now

    @never_raise
    def collect(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        now = self.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)

        def result(status: str, **kwargs: Any) -> DiscoveryResult:
            return DiscoveryResult(self.source_id, self.discovery_method, status, fetched_at=now, **kwargs)

        if not self.source["enabled"]:
            return result("not_configured")
        try:
            entries = parse_releases(self.http.get(RELEASES_FEED).content)
        except DiscoveryHttpError as exc:
            detail = f" (HTTP {exc.status_code})" if exc.status_code else ""
            return result("failed", errors=[f"xrpld releases: {exc.kind}{detail}"])
        except ET.ParseError:
            return result("failed", errors=["xrpld releases: the feed is not valid XML"])
        if not entries:
            return result("failed", errors=["xrpld releases: the feed has no entries (layout changed?)"])
        cutoff = now - timedelta(days=self.source["lookback_days"])
        candidates = []
        for entry in entries:
            tag, notes = entry["tag"], entry["notes"]
            match = _VERSION.match(tag)
            published = parse_time(entry["updated"])
            if not match or published is None or published < cutoff:
                continue
            version = match.group(1)
            blogs = [link for link in dict.fromkeys(_BLOG.findall(notes)) if version in link]
            page = f"{RELEASES_PAGE}/tag/{tag}"
            candidates.append(DiscoveryCandidate(
                title=f"XRP Ledger server software xrpld {version} released",
                url=blogs[0] if blogs else page, source=self.source["name"], published_at=published,
                summary=_summary(version, notes), source_type="discovery", source_id=self.source_id,
                authority_tier=1, category=self.source["category"], source_native_id=version,
                candidate_id=f"{self.source_id}:{version}", discovery_method=self.discovery_method,
                source_url=RELEASES_FEED, document_type="XRPL software release", primary_url=page,
                provenance=[RELEASES_FEED, page], collected_at=now, first_seen_at=now, last_seen_at=now,
                source_native_metadata={"version": version},
            ))
        return result("success", candidates=candidates)
