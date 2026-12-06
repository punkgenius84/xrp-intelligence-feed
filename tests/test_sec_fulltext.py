import json
from datetime import datetime, timezone

from discovery.http import HttpResponse
from discovery.sec_fulltext import (FULLTEXT_URL, KNOWN_FILERS_KEY, SECEdgarFullTextDiscovery,
                                    parse_fulltext_hits)

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
SOURCE = {
    "source_id": "sec-edgar-fulltext", "name": "SEC EDGAR full-text search", "authority_tier": 1,
    "category": "regulatory", "discovery_method": "sec_edgar_fulltext", "source_url": FULLTEXT_URL,
    "enabled": True, "lookback_days": 7, "search_terms": ['"XRP"', '"RLUSD"'], "forms": ["8-K", "10-Q"],
    "max_items": 40,
}


def hit(adsh, cik, name, form="10-Q", date="2026-12-04", filename="q3.htm"):
    return {"_id": f"{adsh}:{filename}", "_source": {
        "adsh": adsh, "ciks": [cik], "display_names": [f"{name}  (CIK {cik})"], "form": form,
        "file_date": date, "file_description": "Quarterly report",
    }}


def payload(*hits):
    return json.dumps({"hits": {"total": {"value": len(hits)}, "hits": list(hits)}}).encode()


class FakeHttp:
    def __init__(self, by_term):
        self.by_term = by_term
        self.urls = []

    def get(self, url, **_):
        self.urls.append(url)
        for term, body in self.by_term.items():
            if term in url:
                return HttpResponse(200, {"content-type": "application/json"}, body, url)
        return HttpResponse(200, {}, payload(), url)


def test_parse_builds_sec_document_urls_and_skips_malformed():
    rows = parse_fulltext_hits(payload(
        hit("0001234567-26-000111", "0000098765", "REGIONAL BANCORP (RBNC)"),
        {"_id": "bad", "_source": {"ciks": []}},
    ))
    assert len(rows) == 1
    row = rows[0]
    assert row["company"] == "REGIONAL BANCORP (RBNC)"
    assert row["url"] == "https://www.sec.gov/Archives/edgar/data/98765/000123456726000111/q3.htm"


def test_first_run_is_baseline_then_new_filers_are_flagged():
    first_http = FakeHttp({"XRP": payload(hit("0001234567-26-000111", "98765", "REGIONAL BANCORP"))})
    first = SECEdgarFullTextDiscovery(SOURCE, http=first_http, now=lambda: NOW).collect({})
    assert first.status == "success"
    assert "first filing" not in first.candidates[0].summary  # baseline run flags nobody
    known = first.pagination[KNOWN_FILERS_KEY]
    assert known['"XRP"'] == ["98765"]

    state = {"sources": {"sec-edgar-fulltext": {"pagination": {KNOWN_FILERS_KEY: known}}}}
    second_http = FakeHttp({"XRP": payload(
        hit("0001234567-26-000111", "98765", "REGIONAL BANCORP"),
        hit("0009999999-26-000222", "55555", "MIDWEST PAYMENTS INC", form="8-K", date="2026-12-05", filename="ex99.htm"),
    )})
    second = SECEdgarFullTextDiscovery(SOURCE, http=second_http, now=lambda: NOW).collect(state)
    by_company = {c.title.split(" files ")[0]: c for c in second.candidates}
    assert "first filing mentioning XRP from this filer" in by_company["MIDWEST PAYMENTS INC"].summary
    assert "first filing" not in by_company["REGIONAL BANCORP"].summary
    assert by_company["MIDWEST PAYMENTS INC"].source_native_metadata["focus_terms"] == ["XRP"]
    assert second.candidates[0].title == "MIDWEST PAYMENTS INC files 8-K mentioning XRP"  # newest first
    assert "forms=8-K%2C10-Q" in second_http.urls[0]


def test_same_filing_matching_two_terms_is_one_candidate():
    body = payload(hit("0001234567-26-000111", "98765", "REGIONAL BANCORP"))
    result = SECEdgarFullTextDiscovery(SOURCE, http=FakeHttp({"XRP": body, "RLUSD": body}), now=lambda: NOW).collect({})
    assert len(result.candidates) == 1
    assert result.candidates[0].title.endswith("mentioning XRP, RLUSD")


def test_edgar_candidate_clears_relevance_gate():
    from intelligence.entities import detect_entities  # noqa: F401  (entity detection used by scoring)
    import main

    result = SECEdgarFullTextDiscovery(
        SOURCE, http=FakeHttp({"XRP": payload(hit("0001234567-26-000111", "98765", "REGIONAL BANCORP", form="8-K"))}),
        now=lambda: NOW,
    ).collect({})
    from discovery.normalization import normalize_candidate
    item = normalize_candidate(result.candidates[0])
    main._score_observed_relevance([item], 30)
    assert item.relevance_score >= 30, item.score_reasons


def test_falls_back_to_unfiltered_query_and_filters_forms_locally():
    class TwoStep:
        def __init__(self):
            self.urls = []

        def get(self, url, **_):
            self.urls.append(url)
            if "forms=" in url:
                return HttpResponse(200, {}, payload(), url)  # filter returns nothing
            return HttpResponse(200, {}, payload(
                hit("0001234567-26-000111", "98765", "REGIONAL BANCORP", form="10-Q"),
                hit("0001234567-26-000999", "11111", "SOME FUND", form="424B3"),
            ), url)

    http = TwoStep()
    result = SECEdgarFullTextDiscovery({**SOURCE, "search_terms": ['"XRP"']}, http=http, now=lambda: NOW).collect({})
    assert "category=custom" in http.urls[0] and "forms=" not in http.urls[1]
    assert [c.title for c in result.candidates] == ["REGIONAL BANCORP files 10-Q mentioning XRP"]


def test_empty_lists_from_earlier_empty_runs_still_mean_baseline():
    state = {"sources": {"sec-edgar-fulltext": {"pagination": {KNOWN_FILERS_KEY: {'"XRP"': [], '"RLUSD"': []}}}}}
    http = FakeHttp({"XRP": payload(hit("0001234567-26-000111", "98765", "REGIONAL BANCORP"))})
    result = SECEdgarFullTextDiscovery(SOURCE, http=http, now=lambda: NOW).collect(state)
    assert "first filing" not in result.candidates[0].summary
