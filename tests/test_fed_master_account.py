from datetime import datetime, timedelta, timezone

import pytest

from discovery.change_events import KEEP_FOR
from discovery.fed_master_account import (FED_ACCOUNT_CSV, FED_ACCOUNT_KEY, FED_ACCOUNT_SOURCE_ID,
                                          FedAccountRequestsDiscovery, parse_requests)
from discovery.dispatch import load_discovery_sources
from discovery.http import DiscoveryHttpError, HttpResponse

NOW = datetime(2026, 12, 27, 21, tzinfo=timezone.utc)
SOURCE = next(s for s in load_discovery_sources() if s["source_id"] == FED_ACCOUNT_SOURCE_ID)
HEADER = ('"Institution Name","Date Submitted","Federal Deposit Insurance","Action","Action Date",'
          '"Access Request Tier (Initial)","City","State","Reserve Bank District"')
# The real row, as published December 18, 2026.
CUSTODY = '"STANDARD CUSTODY & TRUST CO. LLC","3/18/2025","Not Federally Insured","Pending","","Tier 3","NEW YORK","NY","New York"'
OTHERS = [f'"BANK {n}","1/2/2025","FDIC","Approved","2/2/2025","Tier 1","X","NY","New York"' for n in range(150)]


def page(*rows):
    return ("\ufeff" + "\r\n".join([HEADER, *OTHERS, *rows]) + "\r\n").encode("utf-8")


class Http:
    def __init__(self, content):
        self.content = content

    def get(self, url, **_):
        assert url == FED_ACCOUNT_CSV
        if isinstance(self.content, Exception):
            raise self.content
        return HttpResponse(200, {}, self.content, url)


def collect(content, state=None, now=NOW):
    return FedAccountRequestsDiscovery(SOURCE, http=Http(content), now=lambda: now, out=lambda _: None).collect(state)


def state_of(result):
    return {"sources": {FED_ACCOUNT_SOURCE_ID: {"pagination": result.pagination}}}


@pytest.fixture
def baseline():
    result = collect(page(CUSTODY))
    # The first run learns the current status without announcing it.
    assert result.status == "success" and not result.candidates
    return state_of(result)


def test_no_change_posts_nothing(baseline):
    assert not collect(page(CUSTODY), baseline).candidates


@pytest.mark.parametrize("status", ["Approved", "Rejected", "Withdrawn"])
def test_status_change_posts_once_and_is_kept_a_day_for_retries(baseline, status):
    changed = page(CUSTODY.replace('"Pending",""', f'"{status}","1/28/2027"'))
    first = collect(changed, baseline)
    (alert,) = first.candidates
    assert alert.title == f"Federal Reserve list now shows Ripple's account request as {status.casefold()}"
    assert "STANDARD CUSTODY & TRUST CO. LLC (Ripple's New York trust company)" in alert.summary
    assert "dated Jan 28, 2027. It was Pending before" in alert.summary
    assert "doesn't say whether" in alert.summary and alert.published_at == NOW
    again = collect(changed, state_of(first), NOW + timedelta(hours=1))
    assert [(c.fingerprint, c.event_fingerprint, c.candidate_id) for c in again.candidates] == [
        (alert.fingerprint, alert.event_fingerprint, alert.candidate_id)]
    assert not collect(changed, state_of(again), NOW + KEEP_FOR).candidates


def test_new_ripple_entry_tier_change_and_rename(baseline):
    new = '"RIPPLE NATIONAL TRUST BANK","1/4/2027","Not Federally Insured","Pending","","Tier 2","NEW YORK","NY","New York"'
    (added,) = collect(page(CUSTODY, new), baseline).candidates
    assert added.title == "Federal Reserve account request list adds a Ripple entry, marked pending"
    (tier,) = collect(page(CUSTODY.replace("Tier 3", "Tier 2")), baseline).candidates
    assert "from Tier 3 to Tier 2" in tier.title and "still Pending" in tier.summary
    renamed = CUSTODY.replace("STANDARD CUSTODY & TRUST CO. LLC", "RIPPLE NATIONAL TRUST BANK")
    (name,) = collect(page(renamed), baseline).candidates
    assert "renames" in name.title
    assert len({added.url, tier.url, name.url}) == 3  # a repeated link would be dropped as delivered


def test_missing_entry_waits_a_day_and_is_not_called_a_decision(baseline):
    gone = collect(page(), baseline)
    assert not gone.candidates
    # Back the next hour: a glitch, never mentioned.
    assert not collect(page(CUSTODY), state_of(gone), NOW + timedelta(hours=1)).candidates
    (alert,) = collect(page(), state_of(gone), NOW + timedelta(hours=25)).candidates
    assert "no longer shows" in alert.title and "isn't a decision" in alert.summary


@pytest.mark.parametrize("content", [
    b"<html>maintenance</html>", (HEADER + "\r\n" + CUSTODY).encode(),
    page(CUSTODY.replace("Pending", "Under review")), DiscoveryHttpError("no", kind="http_error", status_code=403)])
def test_broken_or_short_file_fails_without_touching_the_baseline(baseline, content):
    result = collect(content, baseline)
    assert result.status == "failed" and result.errors and not result.candidates and not result.pagination


def test_other_institutions_are_ignored():
    rows = parse_requests(page(CUSTODY, '"TRIPPLE CREEK BANK","1/1/2026","FDIC","Pending","","Tier 1","X","CO","Dallas"'))
    assert len(rows) == 152
    result = collect(page('"TRIPPLE CREEK BANK","1/1/2026","FDIC","Pending","","Tier 1","X","CO","Dallas"'))
    assert result.pagination[FED_ACCOUNT_KEY]["entries"] == {}
