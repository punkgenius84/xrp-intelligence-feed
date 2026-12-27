from datetime import datetime, timedelta, timezone

import pytest

from discovery.change_events import KEEP_FOR, alert_url, live_events, new_event
from discovery.dispatch import create_strategy, load_discovery_sources
from discovery.normalization import canonicalize_url

NOW = datetime(2026, 12, 27, 21, tzinfo=timezone.utc)
WATCHES = {"fed-master-account-requests": "fed_account_requests", "nydfs-crypto": "nydfs_releases",
           "xrpl-server-releases": "", "xrpl-network-status": "xrpl_network", "xrpl-supply": "xrpl_supply"}


def test_alerts_stay_listed_for_a_day_and_then_go():
    event = new_event("a", "Title", "Summary", "https://x.test/", NOW, "Kind")
    kept = live_events([event], [], NOW + KEEP_FOR - timedelta(minutes=1))
    assert kept == [event]
    assert live_events([event], [], NOW + KEEP_FOR) == []
    assert live_events([event], [new_event("a", "New wording", "", "https://x.test/", NOW, "Kind")], NOW) == [event]
    assert live_events([event], [], NOW, drop=["a"]) == []
    assert live_events(["junk", {"id": "b"}, None], [event], NOW) == [event]


def test_alert_links_survive_canonicalization_and_differ():
    first, second = (canonicalize_url(alert_url("https://x.test/page.htm", i)) for i in ("gap:1", "gap:2"))
    assert first == "https://x.test/page.htm?alert=gap-1" != second


@pytest.mark.parametrize("source_id, key", WATCHES.items())
def test_a_watch_never_stops_the_run(source_id, key):
    """main.py re-raises anything a source raises, so odd answers and odd state must be contained."""
    class Broken:
        def get(self, *_, **__):
            raise RuntimeError("anything")
        post = get
    source = next(s for s in load_discovery_sources() if s["source_id"] == source_id)
    client = {"session": Broken()} if source_id in {"xrpl-network-status", "xrpl-supply"} else {"http": Broken()}
    result = create_strategy(source, now=lambda: NOW, **client).collect(
        {"sources": {source_id: {"pagination": {key: {"rlusd": 5, "entries": [], "events": "x", "index": "9"}}}}})
    assert result.status == "failed" and "unexpected RuntimeError" in result.errors[0]
    assert not result.candidates and not result.pagination
