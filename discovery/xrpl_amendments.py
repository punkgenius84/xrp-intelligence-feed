"""XRP Ledger amendment voting, read straight from the ledger.

Protocol changes on the XRPL activate only after 80%+ of trusted validators support
them continuously for two weeks. That gives a public, on-chain heads-up that most
people never watch:
  * "reached majority": activation is scheduled ~14 days out if support holds
  * "support climbing": an amendment crossed 50% / 65% of trusted validators

Reads rippled's public `feature` method over JSON-RPC (POST). Several public servers
are tried in order; any one answering is enough.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any, Callable

import requests

from discovery.base import DiscoveryResult
from discovery.models import DiscoveryCandidate

AMENDMENTS_SOURCE_ID = "xrpl-amendments"
AMENDMENTS_METHOD = "xrpl_amendments_rpc"
RIPPLE_EPOCH = 946684800  # 2000-01-01T00:00:00Z
KNOWN_AMENDMENTS_URL = "https://xrpl.org/resources/known-amendments"
SUPPORT_BRACKETS = (50, 65)
AMENDMENTS_OBJECT_ID = "7DB0788C020F02780A673DC74757F23823FA3014C1866E72CC4CD8B226CD6EF4"
XRPSCAN_AMENDMENTS_URL = "https://api.xrpscan.com/api/v1/amendments"
KNOWN_VOTING_KEY = "xrpl_known_voting"
_NAME = re.compile(r"^[A-Za-z0-9_]{2,64}$")


def validate_xrpl_amendments_source(source: object) -> dict[str, Any]:
    required = {"source_id", "name", "authority_tier", "category", "discovery_method",
                "source_url", "enabled", "rpc_urls"}
    if not isinstance(source, dict) or set(source) != required:
        raise ValueError(f"XRPL amendments source must have exactly {sorted(required)}")
    if source["source_id"] != AMENDMENTS_SOURCE_ID or source["discovery_method"] != AMENDMENTS_METHOD:
        raise ValueError("unexpected XRPL amendments source_id or discovery_method")
    if source["source_url"] != KNOWN_AMENDMENTS_URL:
        raise ValueError("source_url must be the XRPL known-amendments reference")
    if type(source["enabled"]) is not bool or type(source["authority_tier"]) is not int:
        raise ValueError("enabled must be boolean and authority_tier an integer")
    urls = source["rpc_urls"]
    if not isinstance(urls, list) or not 1 <= len(urls) <= 5 or any(
        not isinstance(url, str) or not url.startswith("https://") for url in urls
    ):
        raise ValueError("rpc_urls must contain 1 to 5 HTTPS JSON-RPC endpoints")
    return source


def parse_features(body: Any) -> list[dict[str, Any]]:
    result = body.get("result") if isinstance(body, dict) else None
    features = result.get("features") if isinstance(result, dict) else None
    if not isinstance(features, dict) or not features:
        raise ValueError("rippled feature response has no features")
    rows = []
    for amendment_id, info in features.items():
        if not isinstance(info, dict):
            continue
        name = str(info.get("name") or "")
        if not _NAME.match(name) or info.get("enabled") or info.get("vetoed") is True or info.get("obsolete"):
            continue
        count, validations = info.get("count"), info.get("validations")
        majority = info.get("majority")
        rows.append({
            "id": str(amendment_id), "name": name,
            "count": count if isinstance(count, int) else None,
            "validations": validations if isinstance(validations, int) and validations > 0 else None,
            "threshold": info.get("threshold") if isinstance(info.get("threshold"), int) else None,
            "majority": majority if isinstance(majority, int) and majority > 0 else None,
        })
    return rows


class XRPLAmendmentsDiscovery:
    source_id = AMENDMENTS_SOURCE_ID
    discovery_method = AMENDMENTS_METHOD

    def __init__(self, source: dict[str, Any], *, session: Any | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.source = validate_xrpl_amendments_source(source)
        self.session = session or requests
        self.now = now

    def _rpc(self, url: str, method: str, params: dict) -> dict:
        response = self.session.post(
            url, json={"method": method, "params": [params]},
            headers={"User-Agent": "XRPIntelligenceFeed/0.5 (+amendment monitor)"}, timeout=20,
        )
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}")
        return response.json()

    def _majorities(self, url: str) -> dict[str, int]:
        """Amendment hash -> Ripple-epoch time it gained majority, from the on-ledger Amendments object."""
        body = self._rpc(url, "ledger_entry", {"index": AMENDMENTS_OBJECT_ID, "ledger_index": "validated"})
        node = (body.get("result") or {}).get("node") or {}
        out = {}
        for entry in node.get("Majorities") or []:
            majority = entry.get("Majority") if isinstance(entry, dict) else None
            if isinstance(majority, dict) and isinstance(majority.get("CloseTime"), int):
                out[str(majority.get("Amendment", "")).upper()] = majority["CloseTime"]
        return out

    def _vote_counts(self) -> dict[str, dict[str, int]]:
        """Best-effort vote counts by amendment name from XRPScan's public API."""
        try:
            response = self.session.get(XRPSCAN_AMENDMENTS_URL, timeout=20,
                                        headers={"User-Agent": "XRPIntelligenceFeed/0.5 (+amendment monitor)"})
            rows = response.json() if response.status_code == 200 else []
        except (requests.RequestException, ValueError):
            return {}
        counts = {}
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or "")
            count, validations = row.get("count"), row.get("validations")
            if _NAME.match(name) and isinstance(count, int) and isinstance(validations, int) and validations > 0:
                counts[name] = {"count": count, "validations": validations}
        return counts

    def _fetch(self) -> tuple[list[dict[str, Any]], list[str]]:
        errors = []
        for url in self.source["rpc_urls"]:
            try:
                body = self._rpc(url, "feature", {})
                rows = parse_features(body)
                features = body["result"]["features"]
                try:
                    majorities = self._majorities(url)
                except (requests.RequestException, ValueError, AttributeError) as exc:
                    majorities = {}
                    print(f"XRPL amendments: majority lookup failed on {url}: {exc.__class__.__name__}")
                counts = self._vote_counts()
                for row in rows:
                    row["majority"] = row["majority"] or majorities.get(row["id"].upper())
                    if row["count"] is None and row["name"] in counts:
                        row.update(counts[row["name"]])
                print(
                    f"XRPL amendments: server={url} features={len(features)} in_voting={len(rows)} "
                    f"with_vote_counts={sum(r['count'] is not None for r in rows)} "
                    f"with_majority={sum(bool(r['majority']) for r in rows)} xrpscan_counts={len(counts)} "
                    "voting=" + ", ".join(
                        f"{r['name']}:{r['count']}/{r['validations']}"
                        for r in sorted(rows, key=lambda r: -(r['count'] or 0))
                    )
                )
                return rows, []
            except (requests.RequestException, ValueError, KeyError) as exc:
                errors.append(f"{url}: {exc.__class__.__name__}")
        return [], errors

    def _candidate(self, *, native_id: str, title: str, summary: str, published: datetime,
                   fetched_at: datetime, row: dict[str, Any]) -> DiscoveryCandidate:
        url = f"{KNOWN_AMENDMENTS_URL}#{row['name'].lower()}"
        return DiscoveryCandidate(
            title=title, url=url, source=self.source["name"], published_at=published,
            summary=summary, source_type="discovery", source_id=self.source_id,
            authority_tier=self.source["authority_tier"], category=self.source["category"],
            source_native_id=native_id, candidate_id=f"{self.source_id}:{native_id}",
            discovery_method=self.discovery_method, source_url=self.source["rpc_urls"][0],
            document_type="XRPL amendment vote", primary_url=url,
            provenance=[self.source["rpc_urls"][0], url], collected_at=fetched_at,
            first_seen_at=fetched_at, last_seen_at=fetched_at,
            source_native_metadata={"amendment_id": row["id"], "amendment": row["name"]},
        )

    def collect(self, source_state: dict[str, Any] | None = None) -> DiscoveryResult:
        fetched_at = self.now()
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        if not self.source["enabled"]:
            return DiscoveryResult(self.source_id, self.discovery_method, "not_configured", fetched_at=fetched_at)
        rows, errors = self._fetch()
        if errors:
            return DiscoveryResult(self.source_id, self.discovery_method, "failed",
                                   fetched_at=fetched_at, errors=errors)
        stored = (((source_state or {}).get("sources") or {}).get(self.source_id) or {}).get("pagination") or {}
        known_voting = stored.get(KNOWN_VOTING_KEY)
        baseline = not isinstance(known_voting, list)  # first run: learn the current ballot silently
        known_names = set(known_voting or [])
        candidates = []
        for row in rows:
            if not baseline and row["name"] not in known_names and not row["majority"]:
                candidates.append(self._candidate(
                    native_id=f"voting:{row['name']}",
                    title=f"XRP Ledger amendment {row['name']} enters validator voting",
                    summary=(f"On-ledger amendment voting (rippled feature method): {row['name']} is now "
                             f"an open amendment awaiting validator votes. Activation requires 80%+ of "
                             f"trusted validators to support it continuously for two weeks; entering the "
                             f"vote is not activation."),
                    published=fetched_at, fetched_at=fetched_at, row=row,
                ))
        for row in rows:
            support = ""
            if row["count"] is not None and row["validations"]:
                pct = round(100 * row["count"] / row["validations"])
                support = f" {row['count']} of {row['validations']} trusted validators ({pct}%) currently vote yes."
            if row["majority"]:
                reached = datetime.fromtimestamp(row["majority"] + RIPPLE_EPOCH, tz=timezone.utc)
                activation = reached + timedelta(days=14)
                candidates.append(self._candidate(
                    native_id=f"majority:{row['name']}:{row['majority']}",
                    title=(f"XRP Ledger amendment {row['name']} reached 80% validator majority; "
                           f"activation scheduled around {activation:%b %-d, %Y} if support holds"),
                    summary=(f"On-ledger amendment voting (rippled feature method): the XRPL amendment "
                             f"{row['name']} gained a supermajority of trusted validators on "
                             f"{reached:%Y-%m-%d %H:%M} UTC. Under XRPL consensus rules it activates after "
                             f"holding 80%+ support for two weeks, around {activation:%Y-%m-%d}; if support "
                             f"drops below 80% first, the countdown resets.{support}"),
                    published=reached, fetched_at=fetched_at, row=row,
                ))
                continue
            if row["count"] is None or not row["validations"]:
                continue
            pct = 100 * row["count"] / row["validations"]
            crossed = [b for b in SUPPORT_BRACKETS if pct >= b]
            if crossed:
                bracket = max(crossed)
                candidates.append(self._candidate(
                    native_id=f"support:{row['name']}:{bracket}",
                    title=(f"XRP Ledger amendment {row['name']} voting support passes {bracket}% of "
                           f"trusted validators (80% needed to activate)"),
                    summary=(f"On-ledger amendment voting (rippled feature method) for {row['name']}:{support} "
                             f"Activation requires 80%+ support held for two weeks; this is a voting "
                             f"milestone, not activation."),
                    published=fetched_at, fetched_at=fetched_at, row=row,
                ))
        return DiscoveryResult(self.source_id, self.discovery_method,
                               "success" if candidates else "empty", candidates=candidates,
                               fetched_at=fetched_at,
                               pagination={KNOWN_VOTING_KEY: sorted(r["name"] for r in rows)})
