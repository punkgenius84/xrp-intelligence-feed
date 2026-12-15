from datetime import datetime, timedelta, timezone

import pytest

from discovery.models import DiscoveryCandidate
from intelligence.deduplication import deduplicate
from intelligence.entities import detect_entities
from intelligence.participant_dig import (candidate_links, dig_event_participants,
                                          find_watchlist_hits, load_watchlist, looks_like_event)
from intelligence.relevance import score_relevance
from intelligence.source_quality import classify_source_quality

NOW = datetime(2026, 12, 15, 5, tzinfo=timezone.utc)
RELEASE = "https://www.cftc.gov/PressRoom/PressReleases/9332-26"
EVENT = "https://www.cftc.gov/PressRoom/Events/opaeventroundtable121526"

PANEL_WITHOUT_RIPPLE = """<html><body><h1>CFTC Announces 24/7 Trading Roundtable Participants</h1>
<p>Session One: Futures Industry Association (moderator), Kalshi, Robinhood.</p>
<p>Session Three: Coinbase, Optiver. A ripple effect on markets was discussed.</p>
<a href="/PressRoom/Events/opaeventroundtable121526">Roundtable event page</a>
<a href="/media/14941/RoundtablePublicFacing_Agenda121526/download">Agenda</a>
<a href="https://www.youtube.com/cftc">Watch</a>
<a href="/About/Contact">Contact</a></body></html>"""

PANEL_WITH_RIPPLE = PANEL_WITHOUT_RIPPLE.replace(
    "Coinbase, Optiver.", "Coinbase, Brad Garlinghouse, Chief Executive Officer, Ripple, Optiver.")


@pytest.fixture(autouse=True)
def enable_check(monkeypatch):
    monkeypatch.setenv("PARTICIPANT_DIG", "1")


def release(title="CFTC Announces 24/7 Trading Roundtable Participants", *, url=RELEASE,
            category="regulatory", tier=1, published=NOW - timedelta(days=14), summary=""):
    return DiscoveryCandidate(
        title=title, url=url, source="U.S. Commodity Futures Trading Commission",
        published_at=published, summary=summary, source_id="cftc-general-press-releases",
        authority_tier=tier, category=category, candidate_id="cftc-press-releases:9332-26",
    )


def fetcher(pages):
    calls = []

    def fetch(url):
        calls.append(url)
        return pages.get(url)

    fetch.calls = calls
    return fetch


def test_watchlist_config_loads_and_matches_case_sensitively():
    watchlist = load_watchlist()
    assert find_watchlist_hits("a ripple effect", watchlist) == []
    assert find_watchlist_hits("Brad Garlinghouse of Ripple", watchlist) == [
        "Ripple", "Brad Garlinghouse (Ripple CEO)"]
    assert looks_like_event("CFTC to Host Roundtable on 24/7 Trading", watchlist)
    assert looks_like_event("Senate Banking Committee hearing on market structure", watchlist)
    assert not looks_like_event("CFTC Charges 11 Companies in $550 Million Fraud Scheme", watchlist)


def test_named_ripple_executive_creates_one_alert_that_scores_as_ripple_news():
    pages = {RELEASE: PANEL_WITH_RIPPLE}
    alerts = dig_event_participants([release()], fetcher=fetcher(pages), now=NOW,
                                    log=lambda _: None)
    assert len(alerts) == 1
    alert = alerts[0]
    assert alert.title == "Ripple named as a participant: CFTC Announces 24/7 Trading Roundtable Participants"
    assert alert.url == RELEASE
    assert alert.published_at == NOW
    assert alert.candidate_id == "cftc-press-releases:9332-26:participants"
    assert "Brad Garlinghouse (Ripple CEO)" in alert.summary
    assert "Original notice posted 2026-12-01" in alert.summary
    detect_entities(alert)
    classify_source_quality(alert)
    score, _ = score_relevance(alert)
    assert "Ripple" in alert.detected_entities
    assert score >= 30


def test_name_on_a_linked_same_site_page_is_found_and_off_site_links_are_not_read():
    event_page = "<html><body><p>Panelists: Ripple (Monica Long), CME Group.</p></body></html>"
    pages = {RELEASE: PANEL_WITHOUT_RIPPLE, EVENT: event_page}
    fetch = fetcher(pages)
    alerts = dig_event_participants([release()], fetcher=fetch, now=NOW, log=lambda _: None)
    assert [a.title.split(":")[0] for a in alerts] == ["Ripple named as a participant"]
    assert "Monica Long (Ripple)" in alerts[0].summary
    assert all(url.startswith("https://www.cftc.gov/") for url in fetch.calls)
    assert len(fetch.calls) <= 3


def test_no_watchlist_name_or_unreadable_page_leaves_normal_scoring_alone():
    logs = []
    assert dig_event_participants([release()], fetcher=fetcher({RELEASE: PANEL_WITHOUT_RIPPLE}),
                                  now=NOW, log=logs.append) == []
    assert any("names no watchlist entity" in line for line in logs)
    logs.clear()
    assert dig_event_participants([release()], fetcher=fetcher({}), now=NOW, log=logs.append) == []
    assert any("couldn't read" in line for line in logs)


def test_only_recent_official_regulator_event_items_are_checked():
    fetch = fetcher({})
    items = [
        release("CFTC Charges 11 Companies in Fraud Scheme"),                     # not an event
        release(url="https://news.google.com/rss/articles/abc"),                  # redirect link
        release(category="company"),                                              # company newsroom
        release(tier=2),                                                          # not official
        release(published=NOW - timedelta(days=90)),                              # too old
        release("Ripple joins CFTC roundtable"),                                  # already named
    ]
    assert dig_event_participants(items, fetcher=fetch, now=NOW, log=lambda _: None) == []
    assert fetch.calls == []


def test_asset_only_mention_is_not_called_a_participant():
    pages = {RELEASE: "<p>Discussion of XRP futures margin.</p>"}
    alerts = dig_event_participants([release()], fetcher=fetcher(pages), now=NOW, log=lambda _: None)
    assert alerts[0].title.startswith("Official event page mentions XRP: ")


def test_per_run_cap_and_switch_off(monkeypatch):
    items = [release(url=f"https://www.cftc.gov/PressRoom/PressReleases/{n}-26") for n in range(20)]
    fetch = fetcher({})
    dig_event_participants(items, fetcher=fetch, now=NOW, log=lambda _: None)
    assert len(fetch.calls) == load_watchlist()["max_items_per_run"]
    monkeypatch.setenv("PARTICIPANT_DIG", "0")
    fetch = fetcher({})
    assert dig_event_participants(items, fetcher=fetch, now=NOW, log=lambda _: None) == []
    assert fetch.calls == []


def test_alert_is_deduplicated_on_later_runs_but_not_blocked_by_the_original():
    original = release()
    alert = dig_event_participants([original], fetcher=fetcher({RELEASE: PANEL_WITH_RIPPLE}),
                                   now=NOW, log=lambda _: None)[0]
    seen = set()
    _, seen = deduplicate([original], seen)       # original release seen weeks ago
    fresh, seen = deduplicate([original, alert], seen)
    assert fresh == [alert]
    again = dig_event_participants([original], fetcher=fetcher({RELEASE: PANEL_WITH_RIPPLE}),
                                   now=NOW + timedelta(minutes=30), log=lambda _: None)[0]
    fresh, _ = deduplicate([original, again], seen)
    assert fresh == []


def test_candidate_links_keep_same_site_agenda_and_event_pages():
    links = [("/PressRoom/Events/opaeventroundtable121526", "Roundtable event page"),
             ("/media/14941/RoundtablePublicFacing_Agenda121526/download", "Agenda"),
             ("https://evil.example.com/agenda", "Agenda"),
             ("/About/Contact", "Contact")]
    chosen = candidate_links(links, RELEASE, load_watchlist())
    assert chosen == [EVENT, "https://www.cftc.gov/media/14941/RoundtablePublicFacing_Agenda121526/download"]


def test_pipeline_adds_the_alert_before_scoring(tmp_path, monkeypatch):
    import main
    import intelligence.participant_dig as dig
    from discovery.base import DiscoveryResult
    from storage.database import JsonState
    from storage.discovery_state import JsonDiscoveryState

    candidate = release(published=datetime.now(timezone.utc) - timedelta(days=2))
    candidate.source_id = "cftc-press-releases"
    result = DiscoveryResult("cftc-press-releases", "cftc_rss", "success", candidates=[candidate])
    monkeypatch.setattr(main, "collect_source", lambda configured, state: result)
    monkeypatch.setattr(dig, "_default_fetcher", lambda: fetcher({RELEASE: PANEL_WITH_RIPPLE}))
    cftc = next(s for s in load_discovery_sources_for_test() if s["source_id"] == "cftc-press-releases")
    out = main.run_pipeline(
        sources=[], state=JsonState(str(tmp_path / "seen.json")),
        discovery_sources=[cftc], discovery_state=JsonDiscoveryState(tmp_path / "d.json"),
    )
    alerts = [item for item in out.fresh if item.title.startswith("Ripple named as a participant")]
    assert len(alerts) == 1
    assert alerts[0].relevance_score >= 30


def load_discovery_sources_for_test():
    from discovery.dispatch import load_discovery_sources
    return load_discovery_sources()


def test_market_participant_rules_are_not_events():
    watchlist = load_watchlist()
    assert not looks_like_event("CFTC Seeks Public Comment on Rulemaking to Protect Retail Market Participants", watchlist)
    assert looks_like_event("CFTC Announces 24/7 Trading Roundtable Participants", watchlist)
