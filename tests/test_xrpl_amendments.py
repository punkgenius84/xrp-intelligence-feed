from datetime import datetime, timezone

from discovery.xrpl_amendments import KNOWN_AMENDMENTS_URL, RIPPLE_EPOCH, XRPLAmendmentsDiscovery

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
SOURCE = {
    "source_id": "xrpl-amendments", "name": "XRP Ledger amendment voting", "authority_tier": 1,
    "category": "technology", "discovery_method": "xrpl_amendments_rpc",
    "source_url": KNOWN_AMENDMENTS_URL, "enabled": True,
    "rpc_urls": ["https://rpc-a.test/", "https://rpc-b.test/"],
}
MAJORITY_AT = int(datetime(2026, 12, 1, 8, tzinfo=timezone.utc).timestamp()) - RIPPLE_EPOCH
FEATURES = {"result": {"status": "success", "features": {
    "AAA": {"name": "LendingProtocol", "enabled": False, "supported": True, "count": 30, "validations": 35,
            "threshold": 28, "majority": MAJORITY_AT},
    "BBB": {"name": "PermissionedDomains", "enabled": False, "supported": True, "count": 24, "validations": 35, "threshold": 28},
    "CCC": {"name": "SmallSupport", "enabled": False, "supported": True, "count": 5, "validations": 35, "threshold": 28},
    "DDD": {"name": "AMM", "enabled": True, "supported": True},
    "EEE": {"name": "OldThing", "enabled": False, "vetoed": True, "count": 30, "validations": 35},
}}}


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs["json"]))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_majority_and_support_milestones_from_second_server():
    import requests
    session = Session([requests.ConnectionError("down"), Resp(200, FEATURES)])
    result = XRPLAmendmentsDiscovery(SOURCE, session=session, now=lambda: NOW).collect({})
    assert result.status == "success"
    assert session.calls[0][1] == {"method": "feature", "params": [{}]}
    titles = {c.source_native_id.split(":")[1]: c for c in result.candidates}
    assert set(titles) == {"LendingProtocol", "PermissionedDomains"}  # enabled/vetoed/low-support skipped
    majority = titles["LendingProtocol"]
    assert "reached 80% validator majority" in majority.title
    assert "Dec 15, 2026" in majority.title  # majority + 14 days
    assert majority.published_at == datetime(2026, 12, 1, 8, tzinfo=timezone.utc)
    assert "30 of 35 trusted validators (86%)" in majority.summary
    support = titles["PermissionedDomains"]
    assert support.source_native_id == "support:PermissionedDomains:65"
    assert "passes 65%" in support.title and "not activation" in support.summary
    assert majority.url == KNOWN_AMENDMENTS_URL + "#lendingprotocol"


def test_all_servers_down_is_a_failed_result_not_a_crash():
    import requests
    session = Session([requests.Timeout(), Resp(503, {})])
    result = XRPLAmendmentsDiscovery(SOURCE, session=session, now=lambda: NOW).collect({})
    assert result.status == "failed" and len(result.errors) == 2


def test_amendment_candidate_clears_relevance_gate():
    import main
    from discovery.normalization import normalize_candidate
    result = XRPLAmendmentsDiscovery(SOURCE, session=Session([Resp(200, FEATURES)]), now=lambda: NOW).collect({})
    for candidate in result.candidates:
        item = normalize_candidate(candidate)
        main._score_observed_relevance([item], 30)
        assert item.relevance_score >= 30, (item.title, item.score_reasons)
