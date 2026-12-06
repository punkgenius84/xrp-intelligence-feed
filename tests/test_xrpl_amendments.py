from datetime import datetime, timezone

import requests

from discovery.xrpl_amendments import (KNOWN_AMENDMENTS_URL, KNOWN_VOTING_KEY, RIPPLE_EPOCH,
                                       XRPLAmendmentsDiscovery)

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
SOURCE = {
    "source_id": "xrpl-amendments", "name": "XRP Ledger amendment voting", "authority_tier": 1,
    "category": "technology", "discovery_method": "xrpl_amendments_rpc",
    "source_url": KNOWN_AMENDMENTS_URL, "enabled": True,
    "rpc_urls": ["https://rpc-a.test/", "https://rpc-b.test/"],
}
MAJORITY_AT = int(datetime(2026, 12, 1, 8, tzinfo=timezone.utc).timestamp()) - RIPPLE_EPOCH
# What a public server really returns (seen live): names, no vote counts, no majority.
PUBLIC_FEATURES = {"result": {"status": "success", "features": {
    "AAA": {"name": "LendingProtocol", "enabled": False, "supported": True},
    "BBB": {"name": "PermissionedDomains", "enabled": False, "supported": True},
    "CCC": {"name": "SmallSupport", "enabled": False, "supported": True},
    "DDD": {"name": "AMM", "enabled": True, "supported": True},
    "EEE": {"name": "OldThing", "enabled": False, "vetoed": True},
}}}
LEDGER = {"result": {"node": {"LedgerEntryType": "Amendments",
                              "Majorities": [{"Majority": {"Amendment": "aaa", "CloseTime": MAJORITY_AT}}]}}}
XRPSCAN = [
    {"name": "LendingProtocol", "count": 30, "validations": 35},
    {"name": "PermissionedDomains", "count": 24, "validations": 35},
    {"name": "SmallSupport", "count": 5, "validations": 35},
]


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class Session:
    def __init__(self, *, down=(), features=PUBLIC_FEATURES, ledger=LEDGER, xrpscan=XRPSCAN):
        self.down, self.features, self.ledger, self.xrpscan = set(down), features, ledger, xrpscan
        self.posts = []

    def post(self, url, json=None, **_):
        self.posts.append((url, json["method"]))
        if url in self.down:
            raise requests.ConnectionError("down")
        return Resp(200, self.features if json["method"] == "feature" else self.ledger)

    def get(self, url, **_):
        return Resp(200, self.xrpscan) if self.xrpscan is not None else Resp(503, {})


def collect(session, state=None):
    return XRPLAmendmentsDiscovery(SOURCE, session=session, now=lambda: NOW).collect(state or {})


def test_majority_from_ledger_object_and_support_from_xrpscan_with_failover():
    session = Session(down={"https://rpc-a.test/"})
    result = collect(session)
    assert result.status == "success"
    assert ("https://rpc-b.test/", "ledger_entry") in session.posts
    by_name = {c.source_native_id.split(":")[1]: c for c in result.candidates}
    assert set(by_name) == {"LendingProtocol", "PermissionedDomains"}  # enabled/vetoed/low support skipped
    majority = by_name["LendingProtocol"]
    assert "reached 80% validator majority" in majority.title and "Dec 15, 2026" in majority.title
    assert majority.published_at == datetime(2026, 12, 1, 8, tzinfo=timezone.utc)
    assert "30 of 35 trusted validators (86%)" in majority.summary
    assert by_name["PermissionedDomains"].source_native_id == "support:PermissionedDomains:65"
    assert majority.url == KNOWN_AMENDMENTS_URL + "#lendingprotocol"


def test_without_vote_counts_only_ledger_majority_is_reported():
    result = collect(Session(xrpscan=None))
    assert [c.source_native_id.split(":")[0] for c in result.candidates] == ["majority"]


def test_new_amendment_entering_vote_is_flagged_after_silent_baseline():
    first = collect(Session(ledger={"result": {"node": {}}}, xrpscan=None))
    assert first.candidates == []  # baseline learns the current ballot
    known = first.pagination[KNOWN_VOTING_KEY]
    assert known == ["LendingProtocol", "PermissionedDomains", "SmallSupport"]
    features = {"result": {"features": {**PUBLIC_FEATURES["result"]["features"],
                                        "FFF": {"name": "ConfidentialTransfer", "enabled": False}}}}
    state = {"sources": {"xrpl-amendments": {"pagination": {KNOWN_VOTING_KEY: known}}}}
    second = collect(Session(features=features, ledger={"result": {"node": {}}}, xrpscan=None), state)
    assert [c.title for c in second.candidates] == ["XRP Ledger amendment ConfidentialTransfer enters validator voting"]


def test_all_servers_down_is_a_failed_result_not_a_crash():
    result = collect(Session(down={"https://rpc-a.test/", "https://rpc-b.test/"}))
    assert result.status == "failed" and len(result.errors) == 2


def test_amendment_candidates_clear_relevance_gate():
    import main
    from discovery.normalization import normalize_candidate
    features = {"result": {"features": {**PUBLIC_FEATURES["result"]["features"],
                                        "FFF": {"name": "ConfidentialTransfer", "enabled": False}}}}
    state = {"sources": {"xrpl-amendments": {"pagination": {KNOWN_VOTING_KEY: ["LendingProtocol"]}}}}
    result = collect(Session(features=features), state)
    assert result.candidates
    for candidate in result.candidates:
        item = normalize_candidate(candidate)
        main._score_observed_relevance([item], 30)
        assert item.relevance_score >= 30, (item.title, item.score_reasons)
