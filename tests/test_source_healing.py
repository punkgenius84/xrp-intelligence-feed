from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import main
from discovery.dispatch import create_strategy, load_discovery_sources
from discovery.google_news_official_rss import validate_google_news_source
from discovery.healing import auto_fallback_source, plan_healing, recovery_notes

NOW = datetime(2026, 12, 15, 5, tzinfo=timezone.utc)


def official(source_id="fdic-press-releases", url="https://www.fdic.gov/news/press-releases"):
    return {"source_id": source_id, "name": "FDIC", "authority_tier": 1, "category": "government",
            "discovery_method": "fdic_press_releases", "source_url": url, "enabled": True}


def google(source_id="fdic-google-news-fallback", host="fdic.gov"):
    return {"source_id": source_id, "discovery_method": "google_news_official_rss",
            "publisher_host": host, "enabled": True,
            "source_url": f"https://news.google.com/rss/search?q=site%3A{host}"}


def state(source_id, *, failing_hours, last_attempt_hours, error="page 0: http_error (HTTP 403)",
          status="failed"):
    return {"sources": {source_id: {"health": {
        "last_status": status,
        "status_started_at": (NOW - timedelta(hours=failing_hours)).isoformat(),
        "last_attempt": (NOW - timedelta(hours=last_attempt_hours)).isoformat(),
        "last_error": error,
    }}}}


def ids(plan):
    return [source["source_id"] for source in plan.sources]


def test_blocked_covered_source_backs_off_then_rechecks():
    sources = [official(), google()]
    plan = plan_healing(sources, state("fdic-press-releases", failing_hours=115,
                                       last_attempt_hours=0.5), now=NOW)
    assert ids(plan) == ["fdic-google-news-fallback"]
    assert plan.covered == {"fdic-press-releases": "fdic-google-news-fallback"}
    assert "covered by fdic-google-news-fallback" in plan.skipped["fdic-press-releases"]

    plan = plan_healing(sources, state("fdic-press-releases", failing_hours=115,
                                       last_attempt_hours=7), now=NOW)
    assert ids(plan) == ["fdic-press-releases", "fdic-google-news-fallback"]
    assert plan.skipped == {}
    assert any("rechecking fdic-press-releases" in note for note in plan.notes)


def test_healthy_and_briefly_failing_sources_run_as_usual():
    sources = [official(), google()]
    assert ids(plan_healing(sources, {"sources": {}}, now=NOW)) == ["fdic-press-releases",
                                                                    "fdic-google-news-fallback"]
    plan = plan_healing(sources, state("fdic-press-releases", failing_hours=3,
                                       last_attempt_hours=0.5), now=NOW)
    assert plan.skipped == {} and plan.covered == {}


def test_uncovered_failing_source_gets_a_valid_automatic_fallback():
    dbs = official("dbs-newsroom", "https://www.dbs.com/newsroom/index.html")
    dbs["category"] = "institutional"
    plan = plan_healing([dbs], state("dbs-newsroom", failing_hours=30, last_attempt_hours=0.5,
                                     error="DBS: timeout"), now=NOW)
    # Not a block, so the official page is still tried every run.
    assert ids(plan) == ["dbs-newsroom", "dbs-newsroom-auto-fallback"]
    auto = plan.sources[1]
    validate_google_news_source(auto)
    create_strategy(auto)
    assert auto["publisher_host"] == "dbs.com"
    assert auto["category"] == "institutional"
    assert plan.auto_fallbacks == {"dbs-newsroom": "dbs-newsroom-auto-fallback"}


def test_google_news_sources_never_get_a_fallback_of_their_own():
    assert auto_fallback_source(google()) is None


def test_recovery_is_reported_once_the_official_page_answers():
    sources = [official(), google()]
    plan = plan_healing(sources, state("fdic-press-releases", failing_hours=115,
                                       last_attempt_hours=7), now=NOW)
    notes = recovery_notes(plan, [SimpleNamespace(source_id="fdic-press-releases", status="success")])
    assert notes == ["Source healing: fdic-press-releases recovered after 115h "
                     "(status=success); back on every run"]
    assert recovery_notes(plan, [SimpleNamespace(source_id="fdic-press-releases",
                                                 status="failed")]) == []


def test_covered_failures_print_a_note_instead_of_a_warning(capsys):
    started = (NOW - timedelta(hours=30)).isoformat()
    health = {"last_status": "failed", "status_started_at": started, "last_attempt": started,
              "last_error": "BNY: http_error (HTTP 403)"}
    result = SimpleNamespace(
        discovery_results=[SimpleNamespace(source_id="bny-newsroom"),
                           SimpleNamespace(source_id="other")],
        health={"bny-newsroom": health, "other": health},
        healing_covered={"bny-newsroom": "bny-google-news-fallback"},
    )
    main.print_source_health_warnings(result, now=NOW)
    out = capsys.readouterr().out
    assert "::warning::Source health — bny-newsroom" not in out
    assert "Source healing: bny-newsroom still failing for 30.0h" in out
    assert "::warning::Source health — other is failing" in out


def test_every_configured_blocked_source_already_has_a_same_site_cover():
    configured = load_discovery_sources()
    plan = plan_healing(configured, {"sources": {
        sid: state(sid, failing_hours=100, last_attempt_hours=1)["sources"][sid]
        for sid in ("fdic-press-releases", "bny-newsroom", "bnm-press-releases")
    }}, now=NOW)
    assert plan.covered == {
        "fdic-press-releases": "fdic-google-news-fallback",
        "bny-newsroom": "bny-google-news-fallback",
        "bnm-press-releases": "bnm-google-news-fallback",
    }
    assert set(plan.skipped) == {"fdic-press-releases", "bny-newsroom", "bnm-press-releases"}
    assert plan.auto_fallbacks == {}


def test_ledger_readings_never_get_a_news_search_as_a_stand_in():
    configured = load_discovery_sources()
    ids = ("xrpl-network-status", "xrpl-supply", "xrpl-server-releases")
    plan = plan_healing(configured, {"sources": {
        sid: state(sid, failing_hours=100, last_attempt_hours=1)["sources"][sid] for sid in ids}}, now=NOW)
    assert plan.auto_fallbacks == {} and not set(ids) & set(plan.covered)
    assert {source["source_id"] for source in plan.sources} >= set(ids)  # still tried on every run
