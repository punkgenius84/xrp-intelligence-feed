from datetime import datetime, timedelta, timezone

import pytest

from discovery.dispatch import load_discovery_sources
from discovery.normalization import normalize_candidate
from discovery.xrpl_rpc import RIPPLE_EPOCH
from discovery.xrpl_supply import (ACCOUNT_LABELS_URL, RLUSD_CURRENCY, SUPPLY_KEY, SUPPLY_SOURCE_ID,
                                   XRPLSupplyDiscovery, validate_xrpl_supply_source)
from intelligence.entities import detect_entities
from intelligence.relevance import score_relevance
from intelligence.source_quality import classify_source_quality

SOURCE = next(s for s in load_discovery_sources() if s["source_id"] == SUPPLY_SOURCE_ID)
NOW = datetime(2026, 12, 27, 21, tzinfo=timezone.utc)
M = 1_000_000


class Resp:
    def __init__(self, body, status=200):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


def schedule(total_mxrp, first):
    """Escrows of 1 billion a month from `first` (year, month) until the total is used up."""
    year, month, out = *first, []
    while total_mxrp > 0:
        out.append((min(1000, total_mxrp), datetime(year, month, 1, tzinfo=timezone.utc)))
        total_mxrp -= 1000
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


class Chain:
    """What the ledgers held on December 27, 2026, unless told otherwise."""

    def __init__(self, xrpl=711.7, ethereum=2441.4, escrow=None):
        self.xrpl, self.ethereum = xrpl, ethereum
        self.escrow = schedule(30800, (2027, 1)) if escrow is None else escrow
        self.down, self.odd, self.labels, self.calls = set(), {}, 30, []

    def get(self, url, **_):
        assert url == ACCOUNT_LABELS_URL
        rows = [{"name": "Ripple", "account": f"rRipple{n}"} for n in range(self.labels)]
        return Resp([*rows, {"name": "Ripple Fan Club", "account": "rFan"}, {"name": "Bitstamp", "account": "rBit"}])

    def post(self, url, json=None, **_):
        self.calls.append(json["method"])
        if url in self.down:
            return Resp({}, 503)
        params = json["params"][0]
        if json["method"] == "eth_call":
            return Resp({"result": hex(int(self.odd.get(url, self.ethereum) * M) * 10 ** 18)})
        if json["method"] == "gateway_balances":
            return Resp({"result": {"obligations": {RLUSD_CURRENCY: str(self.odd.get(url, self.xrpl) * M)}}})
        assert json["method"] == "account_objects"
        mine = [{"Account": "rRipple1", "Amount": str(amount * M * M),
                 "FinishAfter": int(when.timestamp()) - RIPPLE_EPOCH} for amount, when in self.escrow]
        # Token escrows and the receiver's copy of an escrow must not be counted.
        other = [{"Account": "rRipple1", "Amount": {"currency": "RLUSD", "value": "5"}}]
        if params["account"] == "rRipple1":
            if "marker" not in params:
                return Resp({"result": {"account_objects": mine[:20] + other, "marker": "next"}})
            return Resp({"result": {"account_objects": mine[20:]}})
        if params["account"] == "rRipple2":
            return Resp({"result": {"account_objects": mine}})
        if params["account"] == "rRipple3":
            return Resp({"result": {"error": "actNotFound"}})
        return Resp({"result": {"account_objects": []}})


def run(chain, now=NOW, state=None):
    result = XRPLSupplyDiscovery(SOURCE, session=chain, now=lambda: now, out=lambda _: None).collect(state)
    return result, {"sources": {SUPPLY_SOURCE_ID: {"pagination": result.pagination}}}


def score(candidate):
    item = normalize_candidate(candidate)
    detect_entities(item)
    classify_source_quality(item)
    return score_relevance(item)[0]


@pytest.fixture
def baseline():
    result, state = run(Chain())
    assert result.status == "success" and not result.candidates
    stored = result.pagination[SUPPLY_KEY]
    assert stored["escrow"] == {"month": "2026-12", "total": 30_800 * M}
    assert stored["rlusd"]["high_xrpl"] == 1_247 * M  # the October 2026 peak, not today's level
    return state


def test_rlusd_is_read_every_six_hours_and_small_moves_are_quiet(baseline):
    chain = Chain()
    result, _ = run(chain, NOW + timedelta(minutes=30), baseline)
    assert result.status == "success" and not chain.calls
    # XRPL side down 25% while Ethereum rises by the same amount: treasury moving between chains.
    result, _ = run(Chain(xrpl=533, ethereum=2620), NOW + timedelta(hours=7), baseline)
    assert not result.candidates


def test_round_number_highs_post_once(baseline):
    result, state = run(Chain(ethereum=2800), NOW + timedelta(hours=7), baseline)
    (total,) = result.candidates
    assert total.title == "RLUSD supply passes $3.5 billion for the first time"
    assert "$712 million is on the XRP Ledger (20%) and $2.8 billion on Ethereum" in total.summary
    assert "doesn't mean anyone bought XRP" in total.summary and score(total) >= 30
    _, state = run(Chain(ethereum=2700), NOW + timedelta(hours=40), state)  # dips under
    result, _ = run(Chain(ethereum=2800), NOW + timedelta(hours=70), state)  # and back over
    assert not result.candidates


def test_xrpl_high_only_counts_above_the_known_peak(baseline):
    result, state = run(Chain(xrpl=1100, ethereum=2050), NOW + timedelta(hours=7), baseline)
    assert not result.candidates
    result, _ = run(Chain(xrpl=1260, ethereum=1900), NOW + timedelta(hours=14), state)
    (alert,) = result.candidates
    assert alert.title == "RLUSD issued on the XRP Ledger passes $1.25 billion for the first time"
    assert score(alert) >= 30


def test_quarter_end_dip_is_quiet_and_a_real_drop_posts_once(baseline):
    result, _ = run(Chain(ethereum=2030), NOW + timedelta(days=4), baseline)  # -13%
    assert not result.candidates
    result, state = run(Chain(ethereum=1800), NOW + timedelta(days=4), baseline)  # -20%
    (drop,) = result.candidates
    assert drop.title == "RLUSD supply drops 20% within a week to $2.51 billion" and score(drop) >= 30
    result, _ = run(Chain(ethereum=1780), NOW + timedelta(days=5, hours=1), state)
    assert not result.candidates


def test_rlusd_needs_two_agreeing_servers_per_chain(baseline):
    chain = Chain()
    first, second, *rest = [s["url"] for s in SOURCE["ethereum_servers"]]
    chain.odd = {first: 9000}  # one server with a wrong figure is outvoted
    result, _ = run(chain, NOW + timedelta(hours=7), baseline)
    assert result.status == "success" and not result.candidates
    chain.down = {second, *rest}
    result, _ = run(chain, NOW + timedelta(hours=7), baseline)
    assert result.status == "partial" and not result.candidates
    assert result.pagination[SUPPLY_KEY]["rlusd"] == baseline["sources"][SUPPLY_SOURCE_ID]["pagination"][SUPPLY_KEY]["rlusd"]


JAN = datetime(2027, 1, 10, 3, tzinfo=timezone.utc)


def test_the_ordinary_month_is_not_posted(baseline):
    # January 1: 1 billion unlocks, the total dips under 30 billion until Ripple re-locks.
    chain = Chain(escrow=schedule(29800, (2027, 2)))
    result, state = run(chain, datetime(2027, 1, 2, tzinfo=timezone.utc), baseline)
    assert not result.candidates and "account_objects" not in chain.calls
    result, state = run(Chain(escrow=schedule(30500, (2027, 2))), JAN, state)
    assert result.status == "success" and not result.candidates
    assert result.pagination[SUPPLY_KEY]["escrow"] == {"month": "2027-01", "total": 30_500 * M}


@pytest.mark.parametrize("left, title", [
    (29900, "Ripple kept 900 million XRP from January's escrow unlock, more than usual"),
    (30750, "Ripple kept only 50 million XRP from January's escrow unlock, less than usual"),
    (31000, "Ripple's locked XRP grew by 200 million XRP in January instead of shrinking"),
])
def test_an_unusual_month_is_posted(baseline, left, title):
    result, state = run(Chain(escrow=schedule(left, (2027, 2))), JAN, baseline)
    alert = result.candidates[0]
    assert alert.title == title and score(alert) >= 30
    assert "30.8 billion XRP a month earlier" in alert.summary and "isn't the same as sold" in alert.summary
    assert not [c for c in run(Chain(escrow=schedule(left, (2027, 2))), JAN + timedelta(days=2), state)[0].candidates]


def test_falling_below_thirty_billion_is_posted(baseline):
    stored = baseline["sources"][SUPPLY_SOURCE_ID]["pagination"][SUPPLY_KEY]
    stored["escrow"] = {"month": "2026-12", "total": 30_200 * M}
    result, _ = run(Chain(escrow=schedule(29900, (2027, 2))), JAN, baseline)
    (alert,) = result.candidates
    assert alert.title == "Ripple's escrow falls below 30 billion XRP for the first time" and score(alert) >= 30


def test_escrow_waits_for_an_unfinished_release_and_survives_missing_data(baseline):
    waiting = schedule(30800, (2027, 1))  # the January escrow hasn't been finished yet
    result, state = run(Chain(escrow=waiting), JAN, baseline)
    assert not result.candidates and result.pagination[SUPPLY_KEY]["escrow"]["month"] == "2026-12"
    chain = Chain(escrow=schedule(30500, (2027, 2)))
    chain.labels = 3  # the label list came back nearly empty: never read that as "escrow is gone"
    result, state = run(chain, JAN + timedelta(hours=7), state)
    assert result.status == "partial" and not result.candidates
    assert result.pagination[SUPPLY_KEY]["escrow"]["total"] == 30_800 * M
    result, _ = run(Chain(escrow=schedule(30500, (2027, 2))), JAN + timedelta(hours=14), state)
    assert result.pagination[SUPPLY_KEY]["escrow"] == {"month": "2027-01", "total": 30_500 * M}


def test_a_missed_month_sets_a_new_baseline_without_a_claim(baseline):
    result, _ = run(Chain(escrow=schedule(29000, (2027, 4))), datetime(2027, 3, 12, tzinfo=timezone.utc), baseline)
    assert not result.candidates and result.pagination[SUPPLY_KEY]["escrow"]["month"] == "2027-03"


def test_config_is_validated():
    for change in ({"drop_percent": 1}, {"kept_low_mxrp": 500}, {"escrow_day": 1}, {"extra": 1}):
        with pytest.raises(ValueError):
            validate_xrpl_supply_source({**SOURCE, **change})
