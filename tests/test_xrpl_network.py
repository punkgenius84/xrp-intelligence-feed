from datetime import datetime, timedelta, timezone

import pytest
import requests

from discovery.dispatch import load_discovery_sources
from discovery.normalization import normalize_candidate
from discovery.xrpl_network import (NETWORK_KEY, NETWORK_SOURCE_ID, XRPLNetworkDiscovery,
                                    validate_xrpl_network_source)
from discovery.xrpl_rpc import RIPPLE_EPOCH
from intelligence.entities import detect_entities
from intelligence.relevance import score_relevance
from intelligence.source_quality import classify_source_quality

SOURCE = next(s for s in load_discovery_sources() if s["source_id"] == NETWORK_SOURCE_ID)
URLS = {s["url"]: s["operator"] for s in SOURCE["servers"]}
# The real stop of February 4, 2025, read back from the ledger on December 27, 2026.
LAST, STOPPED = 93927174, datetime(2025, 2, 4, 21, 54, 21, tzinfo=timezone.utc)
RESUMED = datetime(2025, 2, 4, 22, 58, 20, tzinfo=timezone.utc)


class Resp:
    def __init__(self, body, status=200):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class Ledger:
    """A network that closes a ledger every 3.87 s except during the stop."""

    def __init__(self, now, *, resumed=RESUMED):
        self.now, self.resumed, self.down, self.behind, self.calls = now, resumed, set(), {}, 0

    def close(self, index):
        if index <= LAST:
            return STOPPED.timestamp() - round((LAST - index) * 3.87)
        return self.resumed.timestamp() + round((index - LAST - 1) * 3.87)

    def newest(self):
        t = self.now.timestamp()
        if t < self.resumed.timestamp():
            return LAST - max(0, int((STOPPED.timestamp() - t) / 3.87) + 1) if t < STOPPED.timestamp() else LAST
        return LAST + 1 + int((t - self.resumed.timestamp()) / 3.87)

    def post(self, url, json=None, **_):
        self.calls += 1
        if url in self.down:
            raise requests.Timeout("slow")
        index = json["params"][0]["ledger_index"]
        if index == "validated":
            index = self.newest() - self.behind.get(url, 0)
        return Resp({"result": {"validated": True, "ledger": {
            "ledger_index": index, "close_time": int(self.close(index)) - RIPPLE_EPOCH}}})


def run(net, state=None):
    def sleep(seconds):
        net.now += timedelta(seconds=seconds)
    start = net.now
    result = XRPLNetworkDiscovery(SOURCE, session=net, now=lambda: start, sleep=sleep,
                                  out=lambda _: None).collect(state)
    return result, {"sources": {NETWORK_SOURCE_ID: {"pagination": result.pagination}}}


def at(moment, **kwargs):
    return Ledger(moment, **kwargs)


def test_normal_network_posts_nothing_first_run_or_later():
    result, state = run(at(STOPPED - timedelta(hours=9)))
    assert result.status == "success" and not result.candidates
    for hours in (8.5, 2):  # the usual half hour, and a long outage of the bot itself
        result, state = run(at(STOPPED - timedelta(hours=hours)), state)
        assert result.status == "success" and not result.candidates


def test_real_stop_is_reported_while_it_lasts_and_measured_after():
    _, state = run(at(STOPPED - timedelta(minutes=5)))
    early, state = run(at(STOPPED + timedelta(minutes=8)), state)
    assert not early.candidates  # under the 10-minute mark
    during, state = run(at(STOPPED + timedelta(minutes=25)), state)
    (halt,) = during.candidates
    assert halt.title == "XRP Ledger has stopped closing ledgers: nothing new for 25 minutes"
    assert "#93,927,174, closed at 21:54 UTC on Feb 4" in halt.summary and "4 separate operators" in halt.summary
    still, state = run(at(STOPPED + timedelta(minutes=55)), state)
    assert [c.fingerprint for c in still.candidates] == [halt.fingerprint]  # same alert, not a second one
    after, state = run(at(RESUMED + timedelta(minutes=10)), state)
    (gap,) = after.candidates  # and the "has stopped" alert is withdrawn
    assert gap.title == "XRP Ledger is running again after stopping for 64 minutes"
    assert "between #93,927,174 at 21:54 UTC on Feb 4 and #93,927,175 at 22:58 UTC on Feb 4" in gap.summary
    assert gap.url == "https://livenet.xrpl.org/ledgers/93927175" != halt.url
    later, _ = run(at(RESUMED + timedelta(hours=30)), state)
    assert not later.candidates


@pytest.mark.parametrize("answering", [0, 1, 2])
def test_servers_failing_is_never_called_a_stop(answering):
    _, state = run(at(STOPPED - timedelta(minutes=5)))
    net = at(STOPPED + timedelta(minutes=25))
    operators = sorted(set(URLS.values()))
    net.down = {url for url, operator in URLS.items() if operator not in operators[:answering]}
    result, _ = run(net, state)
    assert not result.candidates and result.status == ("partial" if answering else "failed")


def test_one_or_more_stuck_servers_do_not_matter_while_any_server_moves():
    _, state = run(at(STOPPED - timedelta(hours=3)))
    net = at(STOPPED - timedelta(hours=2))
    net.behind = {url: 900 for url in list(URLS)[1:]}  # everyone but one is an hour behind
    result, _ = run(net, state)
    assert result.status == "success" and not result.candidates


def test_ledger_moving_again_at_the_second_look_is_not_reported_as_stopped():
    _, state = run(at(STOPPED - timedelta(minutes=5)))
    result, state = run(at(RESUMED - timedelta(seconds=30)), state)
    assert not any("has stopped" in c.title for c in result.candidates)
    (gap,) = result.candidates
    assert "64 minutes" in gap.title


def test_gap_needs_a_second_operator_and_is_looked_at_again():
    _, state = run(at(STOPPED - timedelta(minutes=5)))
    net = at(RESUMED + timedelta(minutes=10))
    net.down = {url for url, operator in URLS.items() if operator != "InFTF"}
    result, state = run(net, state)
    assert result.status == "partial" and not result.candidates
    assert result.pagination[NETWORK_KEY]["index"] < LAST  # not moved past the gap
    result, _ = run(at(RESUMED + timedelta(minutes=40)), state)
    assert "64 minutes" in result.candidates[0].title


def test_short_pause_is_below_the_bar():
    resumed = STOPPED + timedelta(minutes=4)
    _, state = run(at(STOPPED - timedelta(minutes=5), resumed=resumed))
    result, _ = run(at(STOPPED + timedelta(minutes=25), resumed=resumed), state)
    assert not result.candidates


def test_both_alerts_clear_the_posting_bar():
    _, state = run(at(STOPPED - timedelta(minutes=5)))
    during, state = run(at(STOPPED + timedelta(minutes=25)), state)
    after, _ = run(at(RESUMED + timedelta(minutes=10)), state)
    for candidate in (*during.candidates, *after.candidates):
        item = normalize_candidate(candidate)
        detect_entities(item)
        classify_source_quality(item)
        assert score_relevance(item)[0] >= 30


def test_config_needs_three_operators():
    with pytest.raises(ValueError):
        validate_xrpl_network_source({**SOURCE, "servers": SOURCE["servers"][:3]})
    with pytest.raises(ValueError):
        validate_xrpl_network_source({**SOURCE, "stall_minutes": 3})
