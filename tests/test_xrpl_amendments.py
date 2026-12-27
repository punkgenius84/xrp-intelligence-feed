from datetime import datetime, timedelta, timezone

import requests

from discovery.xrpl_amendments import (ALERTS_KEY, KNOWN_AMENDMENTS_URL, KNOWN_VOTING_KEY,
                                       RIPPLE_EPOCH, XRPLAmendmentsDiscovery)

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


# A ballot on which nothing has been announced yet.
QUIET = {KNOWN_VOTING_KEY: ["LendingProtocol", "PermissionedDomains", "SmallSupport"],
         ALERTS_KEY: {"support": {}, "majority": {}, "events": []}}


def collect(session, state=None, now=NOW):
    return XRPLAmendmentsDiscovery(SOURCE, session=session, now=lambda: now).collect(state or {})


def saved(pagination):
    return {"sources": {"xrpl-amendments": {"pagination": pagination}}}


def ids(result):
    return [c.source_native_id for c in result.candidates]


def test_majority_from_ledger_object_and_support_from_xrpscan_with_failover():
    session = Session(down={"https://rpc-a.test/"})
    result = collect(session, saved(QUIET))
    assert result.status == "success"
    assert ("https://rpc-b.test/", "ledger_entry") in session.posts
    by_name = {c.source_native_id.split(":")[1]: c for c in result.candidates}
    assert set(by_name) == {"LendingProtocol", "PermissionedDomains"}  # enabled/vetoed/low support skipped
    majority = by_name["LendingProtocol"]
    assert "reached 80% validator majority" in majority.title and "Dec 15, 2026" in majority.title
    assert "2026-12-01 08:00 UTC" in majority.summary
    assert majority.published_at == NOW  # dated when found, so a late find isn't dropped as old news
    assert "30 of 35 trusted validators (86%)" in majority.summary
    assert by_name["PermissionedDomains"].source_native_id == "support:PermissionedDomains:65"
    assert majority.url.startswith(KNOWN_AMENDMENTS_URL + "?alert=majority-LendingProtocol-")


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
    result = collect(Session(features=features), saved({**QUIET, KNOWN_VOTING_KEY: ["LendingProtocol"]}))
    assert {i.split(":")[0] for i in ids(result)} == {"majority", "support", "voting"}
    for candidate in result.candidates:
        item = normalize_candidate(candidate)
        main._score_observed_relevance([item], 30)
        assert item.relevance_score >= 30, (item.title, item.score_reasons)


def test_votes_on_the_same_page_do_not_block_each_other():
    """Delivery history drops a link it has posted, and fragments are stripped before that."""
    from discovery.normalization import normalize_candidate
    result = collect(Session(), saved(QUIET))
    urls = {normalize_candidate(c).url for c in result.candidates}
    assert len(urls) == len(result.candidates) == 2
    assert KNOWN_AMENDMENTS_URL not in urls


def test_switching_over_keeps_posted_milestones_quiet_but_reports_a_running_countdown():
    # The live state before this change: names only, with a support alert already posted.
    before = saved({KNOWN_VOTING_KEY: ["LendingProtocol", "PermissionedDomains", "SmallSupport"]})
    first = collect(Session(), before)
    assert ids(first) == [f"majority:LendingProtocol:{MAJORITY_AT}"]
    assert first.pagination[ALERTS_KEY]["support"]["PermissionedDomains"] == 65


def test_each_milestone_is_listed_for_a_day_and_never_announced_again():
    first = collect(Session(), saved(QUIET))
    again = collect(Session(), saved(first.pagination), NOW + timedelta(hours=1))
    assert ids(again) == ids(first)
    assert [(c.title, c.url, c.published_at) for c in again.candidates] == [
        (c.title, c.url, c.published_at) for c in first.candidates]
    later = collect(Session(), saved(again.pagination), NOW + timedelta(hours=25))
    assert later.candidates == [] and later.status == "success"
    assert collect(Session(), saved(later.pagination), NOW + timedelta(days=8)).candidates == []


def test_support_moving_from_50_to_65_is_a_new_alert_but_a_dip_and_return_is_not():
    def votes(count):
        return Session(ledger={"result": {"node": {}}},
                       xrpscan=[{"name": "SmallSupport", "count": count, "validations": 35}])
    state, seen = QUIET, []
    for day, count in enumerate((18, 16, 18, 23, 20, 23)):
        result = collect(votes(count), saved(state), NOW + timedelta(days=2 * day))
        seen.append(ids(result))
        state = result.pagination
    assert seen == [["support:SmallSupport:50"], [], [], ["support:SmallSupport:65"], [], []]


def test_losing_and_regaining_the_majority_restarts_the_countdown_with_a_new_alert():
    first = collect(Session(), saved(QUIET))
    lost = collect(Session(ledger={"result": {"node": {}}},
                           xrpscan=[{"name": "LendingProtocol", "count": 25, "validations": 35}]),
                   saved(first.pagination), NOW + timedelta(days=2))
    assert ids(lost) == []  # not "passes 65%": support went down
    regained_at = MAJORITY_AT + 9 * 86400
    ledger = {"result": {"node": {"Majorities": [{"Majority": {"Amendment": "AAA", "CloseTime": regained_at}}]}}}
    regained = collect(Session(ledger=ledger), saved(lost.pagination), NOW + timedelta(days=5))
    assert ids(regained) == [f"majority:LendingProtocol:{regained_at}"]


def test_a_finished_countdown_is_not_announced():
    assert ids(collect(Session(), saved(QUIET), NOW + timedelta(days=30))) == ["support:PermissionedDomains:65"]


def test_a_backup_server_on_older_software_does_not_make_old_votes_look_new():
    older = {"result": {"features": {"AAA": PUBLIC_FEATURES["result"]["features"]["AAA"]}}}
    quiet = {"ledger": {"result": {"node": {}}}, "xrpscan": None}
    during = collect(Session(features=older, **quiet), saved(QUIET))
    after = collect(Session(**quiet), saved(during.pagination))
    assert during.candidates == after.candidates == []


def test_progress_is_saved_between_runs():
    import main
    assert {KNOWN_VOTING_KEY, ALERTS_KEY} <= main._PAGINATION_PROGRESS_KEYS
