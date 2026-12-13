"""Fixes for noise seen in the Discord channel, Dec 9-12, 2026."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from discovery.courtlistener_dockets import (COURT_API_URL, CourtListenerRecapDiscovery,
                                             citation_only_mention)
from discovery.google_news_official_rss import strip_publisher_attribution
from discord.titles import display_headline
from intelligence.events import event_from_analysis
from intelligence.forecasts import stale_move
from intelligence.llm.prompts import build_cluster_user_prompt, build_user_prompt
from intelligence.llm.schemas import IntelligenceAnalysis
from scripts import run_watchdog
from storage.intelligence_delivery_history import JsonIntelligenceDeliveryHistory, publisher_day_keys

NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)


# --- Court filings that only cite a Ripple case as precedent -------------------------------

def test_unrelated_lawsuits_citing_ripple_precedent_are_citation_only():
    assert citation_only_mention(
        "Garrett v. City University of New York",
        "expert testimony must rest on reliable methods. See SEC v. Ripple Labs, Inc., 682 F. Supp. 3d 308 (S.D.N.Y. 2023)")
    assert citation_only_mention(
        "Forrest v. Meta Platforms, Inc.",
        "platform liability for impersonation ads, as in Ripple Labs Inc. v. YouTube LLC, No. 20-cv-02747")
    assert citation_only_mention(
        "The Elevance Health Companies, Inc v. Hamaspik, Inc.",
        "sealing standard applied in Securities and Exchange Commission v. Ripple Labs, Inc. to")


def test_ripple_cases_and_crypto_cases_are_kept():
    # The case itself is about Ripple.
    assert not citation_only_mention("SEC v. Ripple Labs, Inc.", "order on remedies")
    assert not citation_only_mention("Doe v. Ripple Labs Inc.", "Exhibit 12 internal email re XRP sales")
    # Unrelated caption, but the text discusses XRP itself.
    assert not citation_only_mention("United States v. Smith", "the defendant moved 2 million XRP through an exchange")
    # A crypto case citing SEC v. Ripple matters to XRP holders.
    assert not citation_only_mention(
        "SEC v. Coinbase, Inc.", "programmatic sales of digital assets, see SEC v. Ripple Labs, Inc., 682 F. Supp. 3d")
    # Ripple mentioned outside a citation.
    assert not citation_only_mention("Acme Corp. v. Beta LLC", "payments were routed through Ripple Labs software")
    # No passage to judge: report as before.
    assert not citation_only_mention("United States v. Smith", "")


class _Resp:
    status_code = 200

    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class _Session:
    def __init__(self, body):
        self.body = body

    def get(self, url, headers=None, timeout=None):
        return _Resp(self.body)


def test_collect_skips_citation_only_filings():
    source = {"source_id": "courtlistener-recap", "name": "Federal court dockets (CourtListener)",
              "authority_tier": 1, "category": "legal", "discovery_method": "courtlistener_recap_search",
              "source_url": COURT_API_URL, "enabled": True, "query": '"Ripple Labs" OR "XRP"',
              "lookback_days": 7, "min_interval_minutes": 60, "max_items": 10}
    body = {"results": [
        {"caseName": "Garrett v. City University of New York", "court": "S.D.N.Y.", "docket_id": 1,
         "docket_absolute_url": "/docket/1/garrett/", "recap_documents": [
             {"description": "Response in Opposition to Motion", "entry_date_filed": "2026-12-10",
              "entry_number": 95, "absolute_url": "/docket/1/95/garrett/",
              "snippet": "reliable methods. See SEC v. <mark>Ripple Labs</mark>, Inc., 682 F. Supp. 3d 308"}]},
        {"caseName": "Doe v. Ripple Labs Inc.", "court": "N.D. Cal.", "docket_id": 2,
         "docket_absolute_url": "/docket/2/doe/", "recap_documents": [
             {"description": "Exhibit 12", "entry_date_filed": "2026-12-10", "entry_number": 88,
              "absolute_url": "/docket/2/88/doe/", "snippet": "the <mark>XRP</mark> escrow schedule"}]},
    ]}
    result = CourtListenerRecapDiscovery(source, session=_Session(body), now=lambda: NOW).collect({})
    assert [c.title.split(":")[0] for c in result.candidates] == ["Court filing in Doe v. Ripple Labs Inc."]


# --- Google News titles ---------------------------------------------------------------------

def test_google_news_publisher_tail_is_removed():
    assert strip_publisher_attribution(
        "Lummis Says CLARITY Act Could Guide SEC, CFTC Regulation - cointelegraph.com", "cointelegraph.com"
    ) == "Lummis Says CLARITY Act Could Guide SEC, CFTC Regulation"
    assert strip_publisher_attribution(
        "Chairman Scott, Senate Banking Committee Advance Clarity Act in Historic Bipartisan Vote - U.S. Senate (.gov)",
        "U.S. Senate (.gov)",
    ) == "Chairman Scott, Senate Banking Committee Advance Clarity Act in Historic Bipartisan Vote"
    # Nothing to strip, or stripping would leave too little: unchanged.
    assert strip_publisher_attribution("Fed holds rates", "Reuters") == "Fed holds rates"
    assert strip_publisher_attribution("Brief - Reuters", "Reuters") == "Brief - Reuters"


def test_display_strips_google_tails_but_stored_titles_keep_them():
    # Delivery history keys on the exact stored title, so only the display changes.
    assert display_headline("Chairman Scott, Senate Banking Committee Advance Clarity Act in Historic "
                            "Bipartisan Vote - U.S. Senate (.gov)") == (
        "Chairman Scott, Senate Banking Committee Advance Clarity Act in Historic Bipartisan Vote")
    assert display_headline("US SEC proposes changes to broker-dealer rules for crypto assets - Reuters",
                            "Reuters") == "US SEC proposes changes to broker-dealer rules for crypto assets"
    assert display_headline("Bitcoin - what comes next for the market", "CoinDesk") == (
        "Bitcoin - what comes next for the market")


def test_google_candidate_title_is_not_rewritten():
    import inspect
    from discovery import google_news_official_rss as module
    assert "title = strip_publisher_attribution(" not in inspect.getsource(module.GoogleNewsOfficialRssDiscovery
                                                                           if hasattr(module, "GoogleNewsOfficialRssDiscovery")
                                                                           else module)


# --- Same article, two headlines, two runs --------------------------------------------------

def _event(title, source="Cointelegraph", day="2026-12-09", summary="", event_id="e"):
    evidence = [SimpleNamespace(title=title, source=source, published_at=f"{day}T16:00:00+00:00", url="u",
                                source_quality="secondary")]
    return SimpleNamespace(event_id=event_id, evidence=evidence, summary=summary, event_type="Announcement")


def test_same_publisher_same_day_rewording_is_a_duplicate(tmp_path):
    history = JsonIntelligenceDeliveryHistory(tmp_path / "h.json")
    first = _event("Lummis says US regulators could use stalled CLARITY Act as regulatory blueprint",
                   summary="US Senator Cynthia Lummis suggested federal regulators could use provisions of the stalled bill.")
    history.record_events([first], posted_at=NOW - timedelta(hours=8))
    second = _event("Lummis Says CLARITY Act Could Guide SEC, CFTC Regulation",
                    summary="Lummis stated that the CLARITY Act could guide regulation by the SEC and CFTC.",
                    event_id="e2")
    assert history.has_duplicate_event(second, now=NOW)


def test_other_publishers_and_other_days_are_not_merged(tmp_path):
    history = JsonIntelligenceDeliveryHistory(tmp_path / "h.json")
    history.record_events([_event("Goldman Sachs scraps Bitcoin income ETF as acquisitions change the playbook")],
                          posted_at=NOW)
    other_outlet = _event("Goldman Sachs drops plans for Bitcoin Premium Income ETF after NEOS acquisition",
                          source="The Block", event_id="e2")
    other_day = _event("Goldman Sachs income playbook shifts again", day="2026-12-11", event_id="e3")
    assert not (publisher_day_keys(other_outlet.evidence) & publisher_day_keys(
        _event("Goldman Sachs scraps Bitcoin income ETF as acquisitions change the playbook").evidence))
    assert not history.has_duplicate_event(other_day, now=NOW)


def test_primary_sources_are_never_merged_by_publisher_day():
    release = _event("MAS and Deutsche Bundesbank announce cross-border digital asset settlement connectivity "
                     "with settlement banks", source="MAS")
    release.evidence[0].source_quality = "primary"
    assert publisher_day_keys(release.evidence) == set()


# --- Forecasts whose deadline already passed ------------------------------------------------

def test_stale_deadlines_are_detected():
    assert stale_move("Possible: Retail brokerages launch integrated event contract hubs by mid-2026 | "
                      "Confirms if: Webull files | Kills it if: enforcement", now=NOW)
    assert stale_move("Likely: X by November 2026 | Confirms if: y", now=NOW)
    assert stale_move("Possible: X by mid‑2026 | Confirms if: y", now=NOW)
    for live in ("Likely: DeFi protocols revise rate parameters by Q1 2027 | Confirms if: Aave posts",
                 "Possible: X by end of 2026 | Confirms if: y",
                 "Likely: CFTC completes its 10-day review by Dec. 21 | Confirms if: no stay",
                 "Possible: Agencies cite the framework in joint guidance | Confirms if: notice"):
        assert not stale_move(live, now=NOW), live
    # A past year inside the "Confirms if" signal doesn't make the call stale.
    assert not stale_move("Possible: X by Q2 2027 | Confirms if: matches the 2025 pattern", now=NOW)


def test_event_drops_stale_forecasts_only():
    moves = ["Possible: Brokerages launch event hubs by mid-2020 | Confirms if: a | Kills it if: b",
             "Likely: Issuers update reserve disclosures by Q2 2099 | Confirms if: c | Kills it if: d"]
    analysis = IntelligenceAnalysis(event_type="Announcement", event_summary="Robinhood volume rose.", next_moves=moves)
    event = event_from_analysis("e", analysis, [])
    assert event.next_moves == moves[1:]


def test_prompts_tell_the_model_today():
    today = datetime.now(timezone.utc).date().isoformat()
    assert f"today_utc: {today}" in build_user_prompt(title="t", summary="s", source="x")
    item = SimpleNamespace(source="x", source_id="x", title="t", summary="s")
    assert f"today_utc: {today}" in build_cluster_user_prompt([item])


# --- Ops warning stays out of the public channel --------------------------------------------

def test_watchdog_never_posts_to_the_public_news_webhook(monkeypatch, capsys):
    posted = []
    monkeypatch.setattr(run_watchdog.requests, "get", lambda *a, **k: SimpleNamespace(json=lambda: {}))
    monkeypatch.setattr(run_watchdog.requests, "post", lambda url, **k: posted.append(url))
    monkeypatch.setenv("RUN_STARTED_EPOCH", "0")  # a very long run, so a warning fires
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/public")
    monkeypatch.delenv("DISCORD_OPS_WEBHOOK_URL", raising=False)
    run_watchdog.main()
    assert posted == []
    assert "::warning title=Feed timing::" in capsys.readouterr().out
    monkeypatch.setenv("DISCORD_OPS_WEBHOOK_URL", "https://discord.com/api/webhooks/ops")
    run_watchdog.main()
    assert posted == ["https://discord.com/api/webhooks/ops"]
