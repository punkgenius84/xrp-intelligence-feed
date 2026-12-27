from datetime import date, datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from discovery.dispatch import create_strategy
from discovery.http import DiscoveryHttpError
from discovery.patent_gazette import (
    PATENT_SOURCE_ID, PatentGazetteDiscovery, describe_patent, issue_url, latest_issue, names_in,
    parse_issue_index, parse_patent_record, select_patents, validate_patent_gazette_source,
)
from intelligence.entities import detect_entities
from intelligence.relevance import score_relevance
from intelligence.source_quality import classify_source_quality
from main import _should_persist_discovery_progress

FIXTURES = Path(__file__).parent / "fixtures"
BOFA = (FIXTURES / "patent_gazette_bofa_xrpl.html").read_text(encoding="utf-8")
INDEX = (FIXTURES / "patent_gazette_index.html").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 1, 20, tzinfo=timezone.utc)
GRANTED = date(2026, 12, 1)


def _source(**overrides):
    payload = json.loads((Path(__file__).parents[1] / "config" / "discovery_sources.json").read_text())
    source = next(s for s in payload["sources"] if s["source_id"] == PATENT_SOURCE_ID)
    return {**source, **overrides}


def _page(claim, *, owner="Wells Fargo Bank, N.A.", title="Expediting math-based currency transactions",
          number="US 12,818,330 B2", family=""):
    row = '<tr><td colspan="3" class="table_data"><b>{}</b></td></tr>'
    return ("<html><body><table>" + row.format(number) + row.format(title)
            + (row.format(f"Assigned to  {owner},  San Francisco, CA (US)") if owner else "")
            + row.format("Filed on Mar. 31, 2025, as Appl. No. 19/095,246.")
            + (row.format(family) if family else "")
            + '</table><div class="claim_text_root"><b>1</b>. ' + claim + "</div></body></html>")


PLAIN = _page('A method comprising: <div class="claim_text">a math based currency (MBC) transfer;</div>')
WELLS_FAMILY = ("Application 19/095,246 is a continuation of application No. 18/601,228, filed on Mar. 11, "
                "2024, now Pat. No. 12,265,969, which is a continuation of application No. 14/752,074, "
                "filed on Jun. 26, 2015, now Pat. No. 11,188,918.")


class FakeHttp:
    def __init__(self, pages=None, errors=None, index=INDEX):
        self.pages, self.errors, self.index, self.urls = pages or {}, errors or {}, index, []

    def get(self, url, **kwargs):
        self.urls.append(url)
        if url.endswith("classification.html"):
            if "index" in self.errors:
                raise self.errors["index"]
            return SimpleNamespace(status_code=200, headers={}, content=self.index.encode(), url=url)
        number = url.rsplit("/US", 1)[1].split("-")[0]
        if number in self.errors:
            raise self.errors[number]
        return SimpleNamespace(status_code=200, headers={}, url=url,
                               content=self.pages.get(number, PLAIN).encode())


def _collect(http, *, state=None, now=NOW, **overrides):
    return PatentGazetteDiscovery(_source(**overrides), http=http, now=lambda: now,
                                  sleep=lambda _: None, out=lambda _: None).collect(state)


def _state(issue, last=0, complete=False):
    return {"sources": {PATENT_SOURCE_ID: {"pagination": {
        "patent_gazette": {"issue": issue, "last": last, "complete": complete}}}}}


def _record(claim, **kwargs):
    return parse_patent_record(_page(claim, **kwargs))


# --- the three patents this was built around

def test_bank_of_america_patent_is_named_in_the_claims():
    record = parse_patent_record(BOFA)
    assert record["number"] == "US 12,818,334 B1"
    assert record["owner"] == "Bank of America Corporation"
    assert record["filed"] == date(2025, 12, 2)
    assert record["family"] == ""
    assert record["claim"].startswith("1. A system for allocation")
    headline, summary, where = describe_patent(record, GRANTED)
    assert where == "claims"
    assert headline == ("Bank of America Corporation granted a US patent that names the XRP Ledger "
                        "in its claims")
    assert summary.startswith("IN THE CLAIMS: claim 1 names the XRP Ledger")
    assert "granted Dec 1, 2026" in summary
    # Discord cuts a feed summary at 360 characters; everything but the title must fit.
    assert "not a product or a partnership" in summary[:350]


def test_wells_fargo_family_claims_do_not_name_ripple_so_nothing_posts():
    assert describe_patent(parse_patent_record(_page(
        "A method comprising a math based currency (MBC) transfer.", family=WELLS_FAMILY)), GRANTED) is None


def test_continuation_is_called_an_old_family():
    record = _record("A method comprising paying with XRP cryptocurrency.", family=WELLS_FAMILY)
    assert (record["family"], record["family_since"]) == ("continuation", date(2015, 6, 26))
    summary = describe_patent(record, GRANTED)[1]
    assert "Not a new invention" in summary and "goes back to at least 2015" in summary


def test_provisional_alone_is_not_an_older_family():
    record = _record("A method using XRP tokens.", family=(
        "Claims priority of provisional application No. 63/000,001, filed on Jan. 5, 2024."))
    assert record["family"] == ""
    assert "new invention" in describe_patent(record, GRANTED)[1]


def test_international_filing_alone_is_not_an_older_family():
    record = _record("A method using XRP tokens.", family=(
        "Application 18/318,481 is a continuation of application No. PCT/CN2021/129699, filed on Nov. 10, 2021."))
    assert record["family"] == ""
    both = _record("A method using XRP tokens.", family=(
        "Application 18/318,481 is a continuation of application No. PCT/CN2021/129699, filed on Nov. 10, "
        "2021, which is a continuation of application No. 16/000,001, filed on May 2, 2018."))
    assert (both["family"], both["family_since"]) == ("continuation", date(2018, 5, 2))


def test_continuation_in_part_is_new_material():
    record = _record("A method using XRP tokens.", family=(
        "This application is a continuation in part of application No. 17/000,001, filed on Jan. 5, 2021."))
    assert record["family"] == "in-part"
    assert "adds new material" in describe_patent(record, GRANTED)[1]


# --- claims, list of examples, title, owner

def test_list_of_coins_reads_as_one_option():
    headline, summary, where = describe_patent(_record(
        "The method wherein the digital currency is one of Bitcoin, Ethereum, or XRP."), GRANTED)
    assert where == "claims-list"
    assert "as one option" in headline
    assert "alongside Bitcoin and Ethereum" in summary


def test_title_only_says_the_claim_does_not_name_it():
    _, summary, where = describe_patent(_record(
        "A method of settling a digital asset.", title="Bridging assets on the XRP Ledger"), GRANTED)
    assert where == "title" and "claim 1 doesn't name it" in summary


def test_ripple_owned_patent_posts_without_claiming_xrp():
    headline, summary, where = describe_patent(_record(
        "A method of reaching consensus.", owner="Ripple Labs Inc.", title="Consensus validation"), GRANTED)
    assert where == "owner"
    assert headline == "Ripple Labs Inc. granted a US patent: Consensus validation"
    assert "claim 1 doesn't name XRP" in summary


def test_missing_claim_is_said_not_guessed():
    record = parse_patent_record(_page("", title="Paying with XRP cryptocurrency").replace(
        "claim_text_root", "something_else"))
    assert record["claim"] == ""
    assert "no claim to check" in describe_patent(record, GRANTED)[1]


@pytest.mark.parametrize("text", [
    "a ripple voltage on the token bus", "Ripple current is reduced across the ledger",
    "a Ripple-carry adder for cryptographic tokens", "the ripple effect of a currency",
    "Ripple control of a digital token", "an XRP sensor measures x-ray photons",
    "a rippled surface", "Ripple is measured at the capacitor",
])
def test_engineering_ripple_and_other_xrp_do_not_match(text):
    assert names_in(text) == []


@pytest.mark.parametrize("text,expected", [
    ("recorded on an XRP ledger (“XRPL”)", ["the XRP Ledger"]),
    ("a RippleNet payment in a currency", ["Ripple"]),
    ("Bitcoin, Litecoin, Ripple, or the like", ["Ripple"]),
    ("a stablecoin such as RLUSD", ["RLUSD"]),
    ("holding XRP in a digital wallet", ["XRP"]),
])
def test_real_names_match(text, expected):
    assert names_in(text) == expected


# --- which issue, which patents

def test_issue_address_and_dates():
    assert issue_url(date(2026, 12, 1)).endswith("/week48/OG/")
    assert issue_url(date(2026, 12, 22)).endswith("/week51/OG/")
    assert issue_url(date(2027, 1, 5)).endswith("/week01/OG/")
    assert latest_issue(datetime(2026, 12, 27, 20, tzinfo=timezone.utc)) == date(2026, 12, 22)
    assert latest_issue(datetime(2026, 12, 29, 9, tzinfo=timezone.utc)) == date(2026, 12, 22)
    assert latest_issue(datetime(2026, 12, 29, 14, tzinfo=timezone.utc)) == date(2026, 12, 29)


def test_index_and_class_selection():
    index = parse_issue_index(INDEX)
    assert index["issue"] == GRANTED and index["folder"] == "html/1553-1"
    assert select_patents(index["groups"], ["G06Q", "H04L_9"]) == [
        "12818330", "12818334", "12818400", "12819000"]


def test_reads_in_batches_then_stops_until_next_week():
    http = FakeHttp({"12818334": BOFA})
    first = _collect(http, max_pages_per_run=2)
    assert first.status == "success" and len(first.candidates) == 1
    assert first.pagination["patent_gazette"] == {"issue": "2026-12-01", "last": 12818334, "complete": False}
    assert _should_persist_discovery_progress(first)

    http = FakeHttp()
    second = _collect(http, state=_state("2026-12-01", 12818334))
    assert second.status == "empty" and second.pagination["patent_gazette"]["complete"] is True
    assert _should_persist_discovery_progress(second)
    assert not any("12818334" in url for url in http.urls)

    http = FakeHttp()
    third = _collect(http, state=_state("2026-12-01", 12819000, True))
    assert third.status == "empty" and http.urls == [] and third.pagination == {}


def test_candidate_scores_over_the_posting_bar_and_is_dated_when_found():
    item = _collect(FakeHttp({"12818334": BOFA})).candidates[0]
    assert item.published_at == NOW and item.candidate_id == "uspto-patent-gazette:12818334"
    assert item.url.endswith("/week48/OG/html/1553-1/US12818334-20261201.html")
    assert item.source_native_metadata["named_in"] == "claims"
    detect_entities(item)
    classify_source_quality(item)
    score_relevance(item)
    assert item.relevance_score >= 30


def test_fetch_error_resumes_at_the_same_patent():
    http = FakeHttp(errors={"12818334": DiscoveryHttpError("x", kind="timeout")})
    result = _collect(http)
    assert result.status == "partial"
    assert result.pagination["patent_gazette"] == {"issue": "2026-12-01", "last": 12818330, "complete": False}


def test_one_missing_page_is_skipped():
    http = FakeHttp(errors={"12818330": DiscoveryHttpError("x", kind="http_error", status_code=404)})
    result = _collect(http)
    assert result.status == "partial" and result.pagination["patent_gazette"]["complete"] is True


def test_changed_layout_fails_without_moving_on():
    blank = "<html><body>redesigned</body></html>"
    result = _collect(FakeHttp({n: blank for n in ("12818330", "12818334", "12818400", "12819000")}))
    assert result.status == "failed" and result.pagination == {}
    result = _collect(FakeHttp(index="<html></html>"))
    assert result.status == "failed"


def test_more_finds_than_the_cap_wait_for_the_next_run():
    http = FakeHttp({n: BOFA for n in ("12818330", "12818334", "12818400")})
    result = _collect(http, max_items=2)
    assert len(result.candidates) == 2
    assert result.pagination["patent_gazette"]["last"] == 12818334


def test_late_or_last_years_issue_waits_quietly_then_warns():
    old = INDEX.replace("20261201", "20251202")
    assert _collect(FakeHttp(index=old)).status == "empty"
    late = datetime(2026, 12, 4, 20, tzinfo=timezone.utc)
    assert _collect(FakeHttp(index=old), now=late).status == "failed"
    gone = {"index": DiscoveryHttpError("x", kind="http_error", status_code=404)}
    assert _collect(FakeHttp(errors=gone)).status == "empty"
    assert _collect(FakeHttp(errors=gone), now=late).status == "failed"


def test_long_outage_does_not_dig_up_old_grants():
    http = FakeHttp()
    _collect(http, state=_state("2026-10-06", 5, True))
    assert "/week47/" in http.urls[0]


@pytest.mark.parametrize("change", [
    {"source_url": "https://example.com/"}, {"classes": []}, {"classes": ["G06Q", "G06Q"]},
    {"classes": ["payments"]}, {"max_pages_per_run": 0}, {"lookback_days": 90}, {"authority_tier": 2},
])
def test_bad_configuration_is_refused(change):
    with pytest.raises(ValueError):
        validate_patent_gazette_source(_source(**change))


def test_dispatch_creates_the_adapter():
    assert isinstance(create_strategy(_source()), PatentGazetteDiscovery)
