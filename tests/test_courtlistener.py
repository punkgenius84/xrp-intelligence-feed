from datetime import datetime, timedelta, timezone

import requests

from discovery.courtlistener_dockets import (COURT_API_URL, LAST_QUERY_KEY, CourtListenerRecapDiscovery,
                                             parse_recap_results)

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
SOURCE = {"source_id": "courtlistener-recap", "name": "Federal court dockets (CourtListener)",
          "authority_tier": 1, "category": "legal", "discovery_method": "courtlistener_recap_search",
          "source_url": COURT_API_URL, "enabled": True, "query": '"Ripple Labs" OR "XRP"',
          "lookback_days": 7, "min_interval_minutes": 60, "max_items": 10}
BODY = {"count": 2, "results": [
    {"caseName": "Doe v. Ripple Labs Inc.", "court": "N.D. Cal.", "docketNumber": "4:26-cv-01234",
     "docket_id": 111, "docket_absolute_url": "/docket/111/doe-v-ripple-labs-inc/", "dateFiled": "2026-03-01",
     "recap_documents": [
         {"description": "Exhibit 12 - internal email re: XRP sales", "entry_date_filed": "2026-12-04",
          "entry_number": 88, "absolute_url": "/docket/111/88/doe-v-ripple-labs-inc/",
          "snippet": "the <mark>XRP</mark> escrow schedule discussed with <mark>Ripple Labs</mark> treasury"},
         {"description": "Old order", "entry_date_filed": "2026-05-01", "entry_number": 10, "absolute_url": "/x/"},
     ]},
    {"caseName": "United States v. Smith", "court": "S.D.N.Y.", "docketNumber": "1:26-cr-00999",
     "docket_id": 222, "docket_absolute_url": "/docket/222/united-states-v-smith/", "dateFiled": "2026-12-05",
     "recap_documents": []},
    {"caseName": "", "docket_absolute_url": "/docket/333/"},
]}


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class Session:
    def __init__(self, response):
        self.response, self.calls = response, []

    def get(self, url, headers=None, timeout=None):
        self.calls.append((url, headers))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def test_parse_keeps_recent_entries_and_new_cases_only():
    rows = parse_recap_results(BODY, cutoff=NOW - timedelta(days=7))
    assert [r["description"] for r in rows] == ["New case opened", "Exhibit 12 - internal email re: XRP sales"]
    assert rows[1]["url"] == "https://www.courtlistener.com/docket/111/88/doe-v-ripple-labs-inc/"


def test_collect_builds_candidates_and_records_query_time(monkeypatch):
    monkeypatch.delenv("COURTLISTENER_TOKEN", raising=False)
    session = Session(Resp(200, BODY))
    result = CourtListenerRecapDiscovery(SOURCE, session=session, now=lambda: NOW).collect({})
    assert result.status == "success" and len(result.candidates) == 2
    exhibit = next(c for c in result.candidates if "Exhibit 12" in c.title)
    assert exhibit.title.startswith("Court filing in Doe v. Ripple Labs Inc.:")
    assert "case no. 4:26-cv-01234" in exhibit.summary
    assert result.pagination[LAST_QUERY_KEY] == NOW.isoformat()
    assert "type=r" in session.calls[0][0] and "Authorization" not in session.calls[0][1]
    assert "entry_date_filed_after=2026-11-29" in session.calls[0][0]
    assert "&filed_after=" not in session.calls[0][0]


def test_throttles_to_once_per_interval_and_uses_token_when_set(monkeypatch):
    state = {"sources": {"courtlistener-recap": {"pagination": {LAST_QUERY_KEY: (NOW - timedelta(minutes=20)).isoformat()}}}}
    session = Session(Resp(200, BODY))
    assert CourtListenerRecapDiscovery(SOURCE, session=session, now=lambda: NOW).collect(state).status == "not_modified"
    assert session.calls == []
    monkeypatch.setenv("COURTLISTENER_TOKEN", "abc")
    state["sources"]["courtlistener-recap"]["pagination"][LAST_QUERY_KEY] = (NOW - timedelta(minutes=61)).isoformat()
    CourtListenerRecapDiscovery(SOURCE, session=session, now=lambda: NOW).collect(state)
    assert session.calls[0][1]["Authorization"] == "Token abc"


def test_errors_are_reported_not_raised():
    result = CourtListenerRecapDiscovery(SOURCE, session=Session(requests.Timeout()), now=lambda: NOW).collect({})
    assert result.status == "failed" and result.errors


def test_court_candidate_clears_relevance_gate():
    import main
    from discovery.normalization import normalize_candidate
    result = CourtListenerRecapDiscovery(SOURCE, session=Session(Resp(200, BODY)), now=lambda: NOW).collect({})
    exhibit = normalize_candidate(next(c for c in result.candidates if "Exhibit 12" in c.title))
    main._score_observed_relevance([exhibit], 30)
    assert exhibit.relevance_score >= 30, exhibit.score_reasons


def test_unauthorized_without_token_goes_idle_quietly(monkeypatch):
    monkeypatch.delenv("COURTLISTENER_TOKEN", raising=False)
    result = CourtListenerRecapDiscovery(SOURCE, session=Session(Resp(401, {})), now=lambda: NOW).collect({})
    assert result.status == "not_configured" and not result.errors


def test_matching_snippet_is_carried_into_summary_without_markup():
    result = CourtListenerRecapDiscovery(SOURCE, session=Session(Resp(200, BODY)), now=lambda: NOW).collect({})
    exhibit = next(c for c in result.candidates if "Exhibit 12" in c.title)
    assert 'Matching text in the filing: "the XRP escrow schedule discussed with Ripple Labs treasury"' in exhibit.summary


def test_snippet_without_highlight_is_dropped_and_contact_details_are_removed():
    from discovery.courtlistener_dockets import _match_passage
    assert _match_passage("Case 3:26-cv-1 JANE DOE Email: someone@example.com Plaintiff, Pro Se") == ""
    passage = _match_passage("Reach me at jd@example.com or 555-123-4567. The <mark>XRP</mark> wallet was frozen.")
    assert "XRP wallet was frozen" in passage
    assert "@" not in passage and "555" not in passage
    assert "[email removed]" in passage and "[phone removed]" in passage


def test_query_asks_for_highlighted_matches(monkeypatch):
    monkeypatch.delenv("COURTLISTENER_TOKEN", raising=False)
    session = Session(Resp(200, BODY))
    CourtListenerRecapDiscovery(SOURCE, session=session, now=lambda: NOW).collect({})
    assert "highlight=on" in session.calls[0][0]
