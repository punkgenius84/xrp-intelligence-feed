from datetime import datetime, timezone

import pytest
import main
from discovery.base import DiscoveryResult
from discovery.models import DiscoveryCandidate
from storage.database import JsonState
from storage.discovery_state import JsonDiscoveryState


STAMP = datetime(2026, 9, 23, 12, tzinfo=timezone.utc)


def test_discovery_candidate_uses_existing_intelligence_pipeline_and_persists_state(
        tmp_path, monkeypatch):
    candidate = DiscoveryCandidate(
        title="SEC Form 8-K filing: Ripple Labs",
        url="https://www.sec.gov/Archives/edgar/data/9999999999/999999999926000001/filing.htm",
        source="U.S. Securities and Exchange Commission",
        source_id="sec-edgar-submissions", authority_tier=1,
        category="regulatory", discovery_method="sec_submissions",
        source_url="https://data.sec.gov/submissions/CIK9999999999.json",
        source_native_id="CIK9999999999:9999999999-26-000001",
        content_hash="fixture-hash", document_type="8-K", collected_at=STAMP,
        published_at=STAMP,
        source_native_metadata={"cik": "9999999999", "filing_date": "2026-09-22",
                                "accession_number": "9999999999-26-000001"},
    )
    result = DiscoveryResult(
        source_id="sec-edgar-submissions", discovery_method="sec_submissions",
        status="success", candidates=[candidate], fetched_at=STAMP,
        state_updates={"9999999999": {"etag": '"e1"'}},
        pagination={"next_issuer_index": 0},
    )
    monkeypatch.setattr(main, "collect_source", lambda source, state: result)
    discovery_source = {
        "source_id": "sec-edgar-submissions", "name": "SEC", "authority_tier": 1,
        "category": "regulatory", "discovery_method": "sec_submissions",
        "source_url": "https://data.sec.gov/submissions/", "enabled": True,
        "issuer_ciks": ["9999999999"], "filing_forms": ["8-K"],
        "contact_email_env": "SEC_CONTACT_EMAIL", "application_name": "XRPIntelligenceFeed/0.3",
        "max_issuers_per_run": 5,
    }
    seen = JsonState(str(tmp_path / "seen.json"))
    discovery = JsonDiscoveryState(tmp_path / "discovery.json", retention_days=3650)  # STAMP is a fixed date; keep it inside retention
    result = main.run_pipeline(
        sources=[], state=seen, discovery_sources=[discovery_source], discovery_state=discovery,
    )
    assert result.collected == [candidate]
    assert result.fresh == [candidate]
    assert result.failures == []
    assert candidate.detected_entities == ["Ripple", "SEC"]
    assert candidate.source_quality == "primary"
    state = discovery.load()
    assert state["sources"]["sec-edgar-submissions"]["requests"]["9999999999"]["etag"] == '"e1"'
    assert state["sources"]["sec-edgar-submissions"]["pagination"]["next_issuer_index"] == 0
    assert state["candidates"][candidate.candidate_id]["first_seen_time"] == STAMP.isoformat()


def test_discovery_state_is_not_saved_when_intelligence_processing_fails(tmp_path, monkeypatch):
    candidate = DiscoveryCandidate(
        "XRP filing", "https://www.sec.gov/filing", "SEC",
        source_id="sec-edgar-submissions", authority_tier=1,
        discovery_method="sec_submissions", content_hash="h",
    )
    result = DiscoveryResult("sec-edgar-submissions", "sec_submissions", "success",
                             candidates=[candidate], fetched_at=STAMP)
    monkeypatch.setattr(main, "collect_source", lambda source, state: result)
    monkeypatch.setattr(main, "detect_entities",
                        lambda item: (_ for _ in ()).throw(RuntimeError("enrichment failed")))
    source = {
        "source_id": "sec-edgar-submissions", "name": "SEC", "authority_tier": 1,
        "category": "regulatory", "discovery_method": "sec_submissions",
        "source_url": "https://data.sec.gov/submissions/", "enabled": True,
        "issuer_ciks": ["9999999999"], "filing_forms": ["8-K"],
        "contact_email_env": "SEC_CONTACT_EMAIL", "application_name": "XRPIntelligenceFeed/0.3",
        "max_issuers_per_run": 5,
    }
    discovery = JsonDiscoveryState(tmp_path / "discovery.json")
    try:
        main.run_pipeline(sources=[], state=JsonState(str(tmp_path / "seen.json")),
                          discovery_sources=[source], discovery_state=discovery)
    except RuntimeError as exc:
        assert str(exc) == "enrichment failed"
    else:
        raise AssertionError("expected enrichment failure")
    assert not discovery.path.exists()


def test_discovery_state_save_failure_does_not_permanently_mark_candidate_seen(
        tmp_path, monkeypatch):
    candidate = DiscoveryCandidate(
        title="SEC Form 8-K filing: Ripple Labs",
        url="https://www.sec.gov/Archives/edgar/data/9999999999/filing.htm",
        source="SEC", source_id="sec-edgar-submissions", authority_tier=1,
        category="regulatory", discovery_method="sec_submissions",
        content_hash="fixture-hash", published_at=STAMP,
    )
    result = DiscoveryResult("sec-edgar-submissions", "sec_submissions", "success",
                             candidates=[candidate], fetched_at=STAMP)
    monkeypatch.setattr(main, "collect_source", lambda source, state: result)
    source = {
        "source_id": "sec-edgar-submissions", "name": "SEC", "authority_tier": 1,
        "category": "regulatory", "discovery_method": "sec_submissions",
        "source_url": "https://data.sec.gov/submissions/", "enabled": True,
        "issuer_ciks": ["9999999999"], "filing_forms": ["8-K"],
        "contact_email_env": "SEC_CONTACT_EMAIL", "application_name": "XRPIntelligenceFeed/0.3",
        "max_issuers_per_run": 5,
    }

    class FailOnceDiscoveryState(JsonDiscoveryState):
        fail = True

        def save(self, value, **kwargs):
            if self.fail:
                self.fail = False
                raise RuntimeError("simulated discovery-state write failure")
            return super().save(value, **kwargs)

    seen = JsonState(str(tmp_path / "seen.json"))
    discovery = FailOnceDiscoveryState(tmp_path / "discovery.json")
    args = dict(sources=[], state=seen, discovery_sources=[source], discovery_state=discovery)
    try:
        main.run_pipeline(**args)
    except RuntimeError as exc:
        assert str(exc) == "simulated discovery-state write failure"
    else:
        raise AssertionError("expected discovery-state write failure")

    assert seen.load() == set()
    retry_result = main.run_pipeline(**args)
    assert retry_result.fresh == [candidate]
    assert seen.load()


def test_federal_register_pagination_only_update_persists_through_pipeline(tmp_path, monkeypatch):
    progress = {
        "digital assets": {
            "boundary_document_number": "2026-00100",
            "deep_page_hint": 5,
            "lookback_days": 7,
            "frontier_status": "active",
        }
    }
    result = DiscoveryResult(
        "federal-register-api", "federal_register_api", "success", fetched_at=STAMP,
        pagination={"requests_made": 4, "federal_register_terms": progress},
    )
    monkeypatch.setattr(main, "collect_source", lambda source, state: result)
    discovery = JsonDiscoveryState(tmp_path / "discovery.json")
    main.run_pipeline(
        sources=[], state=JsonState(str(tmp_path / "seen.json")),
        discovery_sources=[{"source_id": "federal-register-api"}], discovery_state=discovery,
    )
    saved = discovery.load()["sources"]["federal-register-api"]["pagination"]
    assert saved["federal_register_terms"] == progress


def test_partial_federal_register_result_without_completed_progress_does_not_persist_cursor(
        tmp_path, monkeypatch):
    result = DiscoveryResult(
        "federal-register-api", "federal_register_api", "partial", fetched_at=STAMP,
        errors=["partial response"], pagination={"requests_made": 4},
    )
    monkeypatch.setattr(main, "collect_source", lambda source, state: result)
    discovery = JsonDiscoveryState(tmp_path / "discovery.json")
    main.run_pipeline(
        sources=[], state=JsonState(str(tmp_path / "seen.json")),
        discovery_sources=[{"source_id": "federal-register-api"}], discovery_state=discovery,
    )
    saved = discovery.load()["sources"]["federal-register-api"]
    assert "pagination" not in saved
    assert saved["health"]["last_status"] == "partial"
    assert saved["health"]["consecutive_failures"] == 0
    assert saved["health"]["consecutive_empty"] == 1


def test_ofac_pagination_only_update_persists_through_pipeline(tmp_path, monkeypatch):
    progress = {"boundary_id": "20260922", "boundary_date": "2026-09-22",
                "deep_page_hint": 3, "lookback_days": 7}
    result = DiscoveryResult(
        "ofac-recent-actions", "ofac_recent_actions_html", "success", fetched_at=STAMP,
        pagination={"requests_made": 1, "ofac_recent_actions": progress},
    )
    monkeypatch.setattr(main, "collect_source", lambda source, state: result)
    discovery = JsonDiscoveryState(tmp_path / "discovery.json")
    main.run_pipeline(
        sources=[], state=JsonState(str(tmp_path / "seen.json")),
        discovery_sources=[{"source_id": "ofac-recent-actions"}], discovery_state=discovery,
    )
    saved = discovery.load()["sources"]["ofac-recent-actions"]["pagination"]
    assert saved["ofac_recent_actions"] == progress


def test_unknown_pagination_does_not_persist_without_state_updates(tmp_path, monkeypatch):
    result = DiscoveryResult(
        "new-paginated-source", "new_method", "success", fetched_at=STAMP,
        pagination={"opaque_cursor": {"next": "cursor-2"}, "requests_made": 2},
    )
    monkeypatch.setattr(main, "collect_source", lambda source, state: result)
    discovery = JsonDiscoveryState(tmp_path / "discovery.json")
    main.run_pipeline(
        sources=[], state=JsonState(str(tmp_path / "seen.json")),
        discovery_sources=[{"source_id": "new-paginated-source"}], discovery_state=discovery,
    )
    saved = discovery.load()["sources"]["new-paginated-source"]
    assert "pagination" not in saved


def test_correlation_state_save_failure_does_not_mark_candidate_seen(
        tmp_path, monkeypatch):
    candidate = DiscoveryCandidate(
        title="Ripple digital asset payment framework",
        url="https://example.com/ripple-framework",
        source="Ripple",
        source_id="ripple-press-center",
        authority_tier=1,
        category="payments",
        discovery_method="test",
        content_hash="fixture-hash",
        published_at=STAMP,
    )
    result = DiscoveryResult(
        "ripple-press-center", "test", "success",
        candidates=[candidate], fetched_at=STAMP,
    )
    monkeypatch.setattr(main, "collect_source", lambda source, state: result)
    source = {"source_id": "ripple-press-center"}

    class FailOnceCorrelationState(main.JsonCorrelationState):
        fail = True

        def save(self, value, **kwargs):
            if self.fail:
                self.fail = False
                raise RuntimeError("simulated correlation-state write failure")
            return super().save(value, **kwargs)

    seen = JsonState(str(tmp_path / "seen.json"))
    correlation = FailOnceCorrelationState(tmp_path / "correlation.json")
    args = dict(
        sources=[],
        state=seen,
        discovery_sources=[source],
        discovery_state=JsonDiscoveryState(tmp_path / "discovery.json"),
        correlation_state=correlation,
    )

    with pytest.raises(RuntimeError, match="simulated correlation-state write failure"):
        main.run_pipeline(**args)

    assert seen.load() == set()
    retry_result = main.run_pipeline(**args)
    assert retry_result.fresh == [candidate]
    assert seen.load()



def test_undated_official_observations_persist_first_seen_and_title_changes(
        tmp_path, monkeypatch):
    route = "/blog/undated-official-announcement"
    url = "https://www.coinbase.com" + route
    first_observation = {
        "native_id": route,
        "url": url,
        "title": "Coinbase official announcement",
    }
    first_result = DiscoveryResult(
        source_id="coinbase-blog", discovery_method="institutional_press_html",
        status="partial", fetched_at=STAMP, observations=[first_observation],
    )
    changed_at = datetime(2026, 9, 24, 12, tzinfo=timezone.utc)
    changed_observation = {
        **first_observation,
        "title": "Coinbase official announcement updated",
    }
    changed_result = DiscoveryResult(
        source_id="coinbase-blog", discovery_method="institutional_press_html",
        status="partial", fetched_at=changed_at, observations=[changed_observation],
    )
    results = iter([first_result, changed_result])
    monkeypatch.setattr(main, "collect_source", lambda source, state: next(results))

    seen = JsonState(str(tmp_path / "seen.json"))
    discovery = JsonDiscoveryState(tmp_path / "discovery.json")
    source = {"source_id": "coinbase-blog", "track_undated_observations": True}
    args = dict(
        sources=[], state=seen, discovery_sources=[source], discovery_state=discovery,
    )

    first_pipeline = main.run_pipeline(**args)
    first_record = discovery.load()["sources"]["coinbase-blog"]["observations"][route]
    assert first_pipeline.collected == []
    assert first_pipeline.fresh == []
    assert first_record["title"] == first_observation["title"]
    assert first_record["first_seen_time"] == STAMP.isoformat()
    assert first_record["last_seen_time"] == STAMP.isoformat()
    assert discovery.load()["candidates"] == {}

    second_pipeline = main.run_pipeline(**args)
    second_record = discovery.load()["sources"]["coinbase-blog"]["observations"][route]
    assert second_pipeline.collected == []
    assert second_pipeline.fresh == []
    assert second_record["title"] == changed_observation["title"]
    assert second_record["first_seen_time"] == STAMP.isoformat()
    assert second_record["last_seen_time"] == changed_at.isoformat()
    assert discovery.load()["candidates"] == {}
