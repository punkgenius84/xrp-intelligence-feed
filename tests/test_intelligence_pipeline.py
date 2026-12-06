from datetime import datetime, timezone

import pytest

from intelligence.configuration import load_intelligence_config
from intelligence.events import event_from_dict, event_to_dict
from intelligence.llm.schemas import Claim
from intelligence.llm.base import LLMError, LLMResponse
from intelligence.llm.enrichment import analyze_item
from intelligence.pipeline import cluster_event_id, enrich_clusters, event_id_for, select_items
from models import NewsItem
from storage.intelligence_state import JsonIntelligenceState, IntelligenceStateError


def item(score, candidate):
    return NewsItem(
        title=candidate,
        url=f"https://example.test/{candidate}",
        source="Example",
        relevance_score=score,
        candidate_id=candidate,
        published_at=datetime.now(timezone.utc),
    )


def test_evidence_does_not_substitute_collection_time_for_publication_time():
    from datetime import timedelta
    from intelligence.evidence import evidence_from_item

    collected_at = datetime(2026, 10, 20, 12, tzinfo=timezone.utc)
    undated = NewsItem(
        title="Undated official announcement",
        url="https://example.test/undated",
        source="Example",
        collected_at=collected_at,
    )

    evidence = evidence_from_item(undated)

    assert evidence.published_at == ""

    published_at = collected_at - timedelta(days=2)
    dated = NewsItem(
        title="Dated official announcement",
        url="https://example.test/dated",
        source="Example",
        collected_at=collected_at,
        published_at=published_at,
    )
    assert evidence_from_item(dated).published_at == published_at.isoformat()


def test_select_items_is_bounded_and_score_ordered():
    config = load_intelligence_config()
    config = config.__class__(
        enabled=False,
        model=config.model,
        max_items_per_run=2,
        min_relevance_score=50,
        timeout_seconds=45,
    )
    selected = select_items(
        [item(55, "a"), item(90, "b"), item(70, "c"), item(20, "d")],
        config,
    )
    assert [x.candidate_id for x in selected] == ["b", "c"]


def test_event_id_is_stable():
    assert event_id_for(item(80, "abc")) == event_id_for(item(20, "abc"))


def test_event_round_trip_serialization():
    from intelligence.evidence import Evidence
    from intelligence.events import IntelligenceEvent

    event = IntelligenceEvent(
        event_id="evt-1",
        event_type="partnership",
        summary="A partnership was announced.",
        significance="Potentially relevant.",
        entities=["Ripple"],
        claims=[
            Claim(
                text="The source reports a partnership.",
                claim_type="reported_fact",
                certainty="high",
                evidence=["summary"],
            )
        ],
        conflicts=["Source A says planned; Source B says launched."],
        uncertainties=["The article does not establish implementation timing."],
        member_ids=["a", "b"],
        supersedes=["evt-a", "evt-b"],
        evidence=[
            Evidence(
                source_id="example",
                source="Example",
                url="https://example.test/article",
                published_at="2026-10-01T00:00:00+00:00",
                title="Example",
                source_quality="primary",
            )
        ],
        model="test-model",
    )
    assert event_from_dict(event_to_dict(event)) == event


def test_event_round_trip_rejects_malformed_evidence():
    with pytest.raises(ValueError, match="evidence fields"):
        event_from_dict(
            {
                "event_id": "evt-1",
                "event_type": "other",
                "summary": "x",
                "significance": "y",
                "claims": [],
                "entities": [],
                "uncertainties": [],
                "evidence": [{"source_id": "example"}],
                "model": "test",
            }
        )


def test_intelligence_state_round_trip_and_bound(tmp_path):
    store = JsonIntelligenceState(tmp_path / "intelligence.json")
    state = store.load()
    state["events"] = {
        str(i): {"updated_at": f"2026-10-{i:02d}"}
        for i in range(1, 502)
    }
    store.save(state)
    loaded = store.load()
    assert len(loaded["events"]) == 500


def test_corrupt_intelligence_state_fails_closed(tmp_path):
    path = tmp_path / "intelligence.json"
    path.write_text("not json", encoding="utf-8")
    with pytest.raises(IntelligenceStateError):
        JsonIntelligenceState(path).load()


def test_intelligence_state_rejects_missing_updated_at(tmp_path):
    path = tmp_path / "intelligence.json"
    path.write_text(
        '{"schema_version":1,"events":{"evt-1":{"summary":"x"}}}',
        encoding="utf-8",
    )
    with pytest.raises(IntelligenceStateError):
        JsonIntelligenceState(path).load()


def test_intelligence_state_upsert_replaces_same_event(tmp_path):
    store = JsonIntelligenceState(tmp_path / "intelligence.json")
    state = store.load()
    JsonIntelligenceState.upsert(
        state,
        "evt-1",
        {"summary": "first"},
        "2026-10-01T00:00:00Z",
    )
    JsonIntelligenceState.upsert(
        state,
        "evt-1",
        {"summary": "updated"},
        "2026-10-01T01:00:00Z",
    )
    store.save(state)
    loaded = store.load()
    assert len(loaded["events"]) == 1
    assert loaded["events"]["evt-1"]["summary"] == "updated"


def test_enrichment_failure_does_not_abort_other_items():
    from intelligence.pipeline import enrich_items

    config = load_intelligence_config().__class__(
        enabled=True,
        model="test-model",
        max_items_per_run=2,
        min_relevance_score=50,
        timeout_seconds=5,
    )

    class Provider:
        def __init__(self):
            self.calls = 0

        def generate(self, **kwargs):
            from intelligence.llm.base import LLMResponse, LLMUnavailable

            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    '{"event_type":"announcement","event_summary":"First","significance":"Source-backed","claims":[{"text":"The source reports the first event.","evidence":["source summary"]}]}',
                    model="test-model",
                )
            raise LLMUnavailable("offline")

    events, failures = enrich_items(
        [item(90, "first"), item(80, "second")],
        Provider(),
        config,
    )
    assert len(events) == 1
    assert events[0].summary == "First"
    assert len(failures) == 1


def test_run_pipeline_enriches_only_when_enabled(monkeypatch, tmp_path):
    import main
    from intelligence.llm.base import LLMResponse
    from storage.correlation_state import JsonCorrelationState
    from storage.database import JsonState

    class FakeProvider:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def generate(self, **kwargs):
            return LLMResponse(
                '{"event_type":"announcement","event_summary":"Source-backed event",'
                '"significance":"Relevant to the monitored domain.",'
                '"entities":["Ripple"],"claims":[{"text":"The source reports an announcement.",'
                '"certainty":"high","evidence":["source summary"]}]}',
                model="test-model",
            )

    class FakeCollector:
        def __init__(self, source):
            self.last_report = None

        def collect(self):
            return [NewsItem(
                title="Ripple announces institutional payments partnership",
                url="https://example.test/ripple-partnership",
                source="Official Example",
                source_id="example",
                summary="Ripple announced a partnership with an institutional payments provider and digital asset payments are expanding.",
                published_at=datetime.now(timezone.utc),
                source_quality="primary",
            )]

    monkeypatch.setenv("INTELLIGENCE_ENABLED", "true")
    monkeypatch.setenv("INTELLIGENCE_MIN_SCORE", "35")
    monkeypatch.setenv("INTELLIGENCE_MAX_ITEMS", "1")
    monkeypatch.setattr(main, "OllamaProvider", FakeProvider)
    monkeypatch.setattr(main, "RSSCollector", FakeCollector)

    intelligence_store = JsonIntelligenceState(tmp_path / "intelligence.json")
    correlation_store = JsonCorrelationState(tmp_path / "correlation.json")
    result = main.run_pipeline(
        sources=[{"source_id": "example", "collection_type": "rss"}],
        state=JsonState(tmp_path / "seen.json"),
        correlation_state=correlation_store,
        intelligence_state=intelligence_store,
    )
    assert len(result.intelligence_events) == 1
    assert result.intelligence_events[0].summary == "Source-backed event"
    assert result.intelligence_events[0].evidence[0].url == "https://example.test/ripple-partnership"
    assert result.fresh[0].relevance_score >= 35
    assert result.intelligence_events[0].model == "test-model"
    persisted = intelligence_store.load()
    assert len(persisted["events"]) == 1


def test_run_pipeline_keeps_intelligence_disabled_by_default(monkeypatch, tmp_path):
    import main
    from storage.correlation_state import JsonCorrelationState
    from storage.database import JsonState

    monkeypatch.delenv("INTELLIGENCE_ENABLED", raising=False)
    monkeypatch.setattr(
        main,
        "OllamaProvider",
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("Ollama must not be constructed when intelligence is disabled")
        ),
    )

    result = main.run_pipeline(
        sources=[],
        state=JsonState(tmp_path / "seen.json"),
        correlation_state=JsonCorrelationState(tmp_path / "correlation.json"),
        intelligence_state=JsonIntelligenceState(tmp_path / "intelligence.json"),
    )
    assert result.intelligence_events == []
    assert result.intelligence_failures == []


def test_cluster_enrichment_creates_one_event_with_all_evidence(capsys):
    config = load_intelligence_config().__class__(
        enabled=True,
        model="test-model",
        max_items_per_run=5,
        min_relevance_score=50,
        timeout_seconds=5,
    )
    first = item(90, "a")
    second = item(80, "b")
    first.source_id = "source-a"
    second.source_id = "source-b"
    first.source = "Source A"
    second.source = "Source B"
    first.title = "Ripple and DBS announce institutional payments partnership"
    second.title = "DBS confirms partnership with Ripple for institutional payments"
    first.summary = "Ripple and DBS announced an institutional payments partnership."
    second.summary = "DBS and Ripple announced an institutional payments partnership."
    first.detected_entities = ["Ripple", "DBS"]
    second.detected_entities = ["Ripple", "DBS"]
    first.correlated_candidate_ids = ["b"]
    second.correlated_candidate_ids = ["a"]

    class Provider:
        def generate(self, **kwargs):
            from intelligence.llm.base import LLMResponse

            return LLMResponse(
                '{"event_type":"partnership","event_summary":"Shared event",'
                '"significance":"Two independent sources report the same event.",'
                '"entities":["Ripple","DBS"],"claims":[{"text":"Both sources report the shared event.","evidence":["source-1 summary"]}],"uncertainties":[]}',
                model="test-model",
            )

    events, failures = enrich_clusters([first, second], Provider(), config)
    output = capsys.readouterr().out
    assert "selected_items=2 clusters=1 provider_timeout_seconds=5" in output
    assert "Intelligence cluster start: 1/1" in output
    assert "status=success elapsed_ms=" in output

    assert failures == []
    assert len(events) == 1
    assert events[0].event_id == cluster_event_id(
        __import__("intelligence.event_clustering", fromlist=["EventCluster"]).EventCluster(
            cluster_id="ignored",
            members=(first, second),
        )
    )
    assert events[0].member_ids == ["a", "b"]
    assert events[0].supersedes == [event_id_for(first), event_id_for(second)]
    assert {e.source_id for e in events[0].evidence} == {"source-a", "source-b"}


def test_intelligence_state_stales_from_evidence_not_updated_at(tmp_path):
    from datetime import timedelta

    state = JsonIntelligenceState(tmp_path / "intelligence.json").load()
    JsonIntelligenceState.upsert(
        state,
        "evt-old",
        {"summary": "old", "evidence": [{
            "source_id": "example", "source": "Example",
            "url": "https://example.test/old",
            "published_at": "2026-09-01T00:00:00+00:00",
            "title": "Old", "source_quality": "primary"
        }]},
        "2026-10-01T00:00:00+00:00",
    )
    found = JsonIntelligenceState.mark_stale_older_than(
        state, now=datetime(2026, 10, 2, tzinfo=timezone.utc),
        max_age=timedelta(days=14),
    )
    assert found == ["evt-old"]
    assert state["events"]["evt-old"]["status"] == "stale"


def test_intelligence_state_keeps_recent_evidence_active(tmp_path):
    from datetime import timedelta

    state = JsonIntelligenceState(tmp_path / "intelligence.json").load()
    JsonIntelligenceState.upsert(
        state,
        "evt-recent",
        {"summary": "recent", "evidence": [{
            "source_id": "example", "source": "Example",
            "url": "https://example.test/recent",
            "published_at": "2026-10-01T00:00:00+00:00",
            "title": "Recent", "source_quality": "primary"
        }]},
        "2026-10-01T12:00:00+00:00",
    )
    assert JsonIntelligenceState.mark_stale_older_than(
        state, now=datetime(2026, 10, 2, tzinfo=timezone.utc),
        max_age=timedelta(days=14),
    ) == []
    assert state["events"]["evt-recent"]["status"] == "active"


def test_intelligence_state_leaves_superseded_events_alone(tmp_path):
    from datetime import timedelta

    state = JsonIntelligenceState(tmp_path / "intelligence.json").load()
    JsonIntelligenceState.upsert(
        state,
        "evt-old",
        {"summary": "old", "evidence": [{
            "source_id": "example", "source": "Example",
            "url": "https://example.test/old",
            "published_at": "2026-09-01T00:00:00+00:00",
            "title": "Old", "source_quality": "primary"
        }]},
        "2026-09-01T00:00:00+00:00",
    )
    JsonIntelligenceState.mark_superseded(
        state, "evt-old", "evt-new", "2026-10-01T00:00:00+00:00"
    )
    assert JsonIntelligenceState.mark_stale_older_than(
        state, now=datetime(2026, 10, 2, tzinfo=timezone.utc),
        max_age=timedelta(days=14),
    ) == []
    assert state["events"]["evt-old"]["status"] == "superseded"


def test_intelligence_state_skips_malformed_evidence_dates(tmp_path):
    from datetime import timedelta

    state = JsonIntelligenceState(tmp_path / "intelligence.json").load()
    JsonIntelligenceState.upsert(
        state,
        "evt-unknown-age",
        {"summary": "unknown", "evidence": [{
            "source_id": "example", "source": "Example",
            "url": "https://example.test/unknown",
            "published_at": "not-a-date",
            "title": "Unknown", "source_quality": "primary"
        }]},
        "2026-09-01T00:00:00+00:00",
    )
    assert JsonIntelligenceState.mark_stale_older_than(
        state, now=datetime(2026, 10, 2, tzinfo=timezone.utc),
        max_age=timedelta(days=14),
    ) == []
    assert state["events"]["evt-unknown-age"]["status"] == "active"


def test_intelligence_state_stale_sweep_is_idempotent(tmp_path):
    from datetime import timedelta

    state = JsonIntelligenceState(tmp_path / "intelligence.json").load()
    JsonIntelligenceState.upsert(
        state,
        "evt-old",
        {"summary": "old", "evidence": [{
            "source_id": "example", "source": "Example",
            "url": "https://example.test/old",
            "published_at": "2026-09-01T00:00:00+00:00",
            "title": "Old", "source_quality": "primary"
        }]},
        "2026-09-01T00:00:00+00:00",
    )
    now = datetime(2026, 10, 2, tzinfo=timezone.utc)
    assert JsonIntelligenceState.mark_stale_older_than(
        state, now=now, max_age=timedelta(days=14)
    ) == ["evt-old"]
    assert JsonIntelligenceState.mark_stale_older_than(
        state, now=now, max_age=timedelta(days=14)
    ) == []



def test_event_round_trip_rejects_claim_without_evidence():
    with pytest.raises(ValueError, match="missing an evidence reference"):
        event_from_dict({
            "event_id": "evt-1",
            "event_type": "other",
            "summary": "x",
            "significance": "y",
            "claims": [{"text": "Unsupported persisted claim", "evidence": []}],
            "entities": [],
            "uncertainties": [],
            "evidence": [{
                "source_id": "example",
                "source": "Example",
                "url": "https://example.test/article",
                "published_at": "2026-10-01T00:00:00+00:00",
                "title": "Example",
                "source_quality": "primary",
            }],
            "model": "test",
        })



def test_claim_grounding_rejects_unsupported_named_entity():
    source = NewsItem(
        title="Ripple announces partnership with DBS",
        url="https://example.test/ripple-dbs",
        source="Example",
        source_id="example",
        summary="Ripple and DBS announced a partnership for institutional payments.",
        published_at=datetime.now(timezone.utc),
    )

    class Provider:
        def generate(self, **kwargs):
            return LLMResponse(
                '{"event_type":"partnership","event_summary":"Partnership",'
                '"significance":"Relevant","claims":[{"text":"Circle announced the partnership.",'
                '"evidence":["source summary"]}]}',
                model="test-model",
            )

    with pytest.raises(LLMError, match="unsupported evidence anchor"):
        analyze_item(source, Provider())


def test_claim_grounding_rejects_unsupported_numeric_fact():
    source = NewsItem(
        title="Ripple announces partnership",
        url="https://example.test/partnership",
        source="Example",
        source_id="example",
        summary="Ripple announced a partnership with an institutional payments provider.",
        published_at=datetime.now(timezone.utc),
    )

    class Provider:
        def generate(self, **kwargs):
            return LLMResponse(
                '{"event_type":"partnership","event_summary":"Partnership",'
                '"significance":"Relevant","claims":[{"text":"The partnership is worth $5 billion.",'
                '"evidence":["source summary"]}]}',
                model="test-model",
            )

    with pytest.raises(LLMError, match="unsupported evidence anchor"):
        analyze_item(source, Provider())


def test_claim_grounding_accepts_supported_named_entity():
    source = NewsItem(
        title="Ripple announces partnership with DBS",
        url="https://example.test/ripple-dbs",
        source="Example",
        source_id="example",
        summary="Ripple and DBS announced a partnership for institutional payments.",
        published_at=datetime.now(timezone.utc),
    )

    class Provider:
        def generate(self, **kwargs):
            return LLMResponse(
                '{"event_type":"partnership","event_summary":"Partnership",'
                '"significance":"Relevant","claims":[{"text":"Ripple announced the partnership with DBS.",'
                '"evidence":["source summary"]}]}',
                model="test-model",
            )

    assert analyze_item(source, Provider()).claims


def test_acquisition_guard_rejects_potentially_acquire_language():
    source = NewsItem(
        title="Example signs agreement to potentially acquire Company",
        url="https://example.test/acquisition",
        source="Example",
        source_id="example",
        summary="The company signed an agreement to potentially acquire Company.",
        published_at=datetime.now(timezone.utc),
    )

    class Provider:
        def generate(self, **kwargs):
            return LLMResponse(
                '{"event_type":"acquisition","event_summary":"Acquisition",'
                '"significance":"Relevant","claims":[{"text":"An acquisition was announced.",'
                '"evidence":["source summary"]}]}',
                model="test-model",
            )

    with pytest.raises(LLMError, match="acquisition event type"):
        analyze_item(source, Provider())



def test_cluster_enrichment_includes_prior_events_only_as_context():
    from intelligence.llm.base import LLMResponse

    config = load_intelligence_config().__class__(
        enabled=True,
        model="test-model",
        max_items_per_run=1,
        min_relevance_score=50,
        timeout_seconds=5,
    )
    current = item(90, "current-settlement")
    current.title = "Ripple expands institutional payments for bank settlement"
    current.summary = "The service supports cross-border settlement."
    current.url = "https://example.test/current-settlement"
    current.source_id = "current-source"
    captured = {}

    class Provider:
        def generate(self, **kwargs):
            captured["user"] = kwargs["user"]
            return LLMResponse(
                '{"event_type":"institutional_adoption",'
                '"event_summary":"The source reports a cross-border settlement service.",'
                '"significance":"This could matter for institutional payments.",'
                '"entities":["Ripple"],'
                '"claims":[{"text":"The source reports a cross-border settlement service.",'
                '"evidence":["source summary"]}]}',
                model="test-model",
            )

    history = {
        "evt-historical-bank": {
            "status": "superseded",
            "summary": "Ripple announced an institutional payments partnership with a bank.",
            "significance": "The relationship could affect cross-border settlement.",
            "entities": ["Ripple", "institutional payments"],
            "evidence": [{
                "title": "Ripple and bank announce institutional payments partnership",
                "url": "https://example.test/historical-bank",
                "published_at": "2025-06-10T12:00:00+00:00",
            }],
        }
    }

    events, failures = enrich_clusters([current], Provider(), config, history)

    assert failures == []
    assert len(events) == 1
    assert "PRIOR INTELLIGENCE HISTORY" in captured["user"]
    assert "evt-historical-bank" in captured["user"]
    assert "status=superseded" in captured["user"]
    assert "not current-event evidence" in captured["user"]
    assert events[0].evidence[0].url == current.url


def test_failed_enrichment_candidates_are_released_from_seen_state():
    from types import SimpleNamespace
    from intelligence.pipeline import restore_failed_items_for_retry

    now = datetime.now(timezone.utc)
    failed = SimpleNamespace(
        candidate_id="failed-candidate", fingerprint="fp-failed",
        event_fingerprint="event-failed", relevance_score=64,
        published_at=now, collected_at=now,
    )
    succeeded = SimpleNamespace(
        candidate_id="successful-candidate", fingerprint="fp-success",
        event_fingerprint="event-success", relevance_score=57,
        published_at=now, collected_at=now,
    )
    config = SimpleNamespace(min_relevance_score=30, max_items_per_run=12)
    seen = {"fp-failed", "event-failed", "fp-success", "event-success"}
    successful_event = SimpleNamespace(
        event_id="evt-" + __import__("hashlib").sha256(b"successful-candidate").hexdigest()[:24],
        member_ids=[],
    )

    retry_ids = restore_failed_items_for_retry(
        [failed, succeeded], [successful_event], ["transient Ollama timeout"], seen, config
    )

    assert retry_ids == ["failed-candidate"]
    assert "fp-failed" not in seen
    assert "event-failed" not in seen
    assert "fp-success" in seen
    assert "event-success" in seen


def test_no_enrichment_failures_do_not_change_seen_state():
    from types import SimpleNamespace
    from intelligence.pipeline import restore_failed_items_for_retry

    now = datetime.now(timezone.utc)
    item = SimpleNamespace(
        candidate_id="candidate", fingerprint="fp", event_fingerprint="event",
        relevance_score=64, published_at=now, collected_at=now,
    )
    seen = {"fp", "event"}
    retry_ids = restore_failed_items_for_retry(
        [item], [], [], seen,
        SimpleNamespace(min_relevance_score=30, max_items_per_run=12),
    )
    assert retry_ids == []
    assert seen == {"fp", "event"}



def test_single_member_cluster_uses_single_source_analysis_contract(capsys):
    import json
    import intelligence.pipeline as pipeline
    from intelligence.llm.base import LLMResponse

    config = load_intelligence_config().__class__(
        enabled=True,
        model="test-model",
        max_items_per_run=1,
        min_relevance_score=50,
        timeout_seconds=5,
    )
    candidate = item(90, "single-source")
    candidate.title = "Ripple announces an institutional payments partnership"
    candidate.summary = "Ripple announced an institutional payments partnership."
    candidate.source = "Official Example"
    candidate.source_id = "official-example"

    captured = {}

    class Provider:
        def generate(self, **kwargs):
            captured["user"] = kwargs["user"]
            return LLMResponse(
                json.dumps({
                    "event_type": "partnership",
                    "event_summary": "Ripple announced an institutional payments partnership.",
                    "significance": "The relationship may expand institutional payment capabilities.",
                    "entities": ["Ripple"],
                    "claims": [{
                        "text": "Ripple announced an institutional payments partnership.",
                        "certainty": "high",
                        "evidence": ["source summary"],
                    }],
                }),
                model="test-model",
            )

    original_cluster_analysis = pipeline.analyze_cluster

    def reject_cluster_path(*args, **kwargs):
        raise AssertionError("a one-member cluster must use analyze_item")

    pipeline.analyze_cluster = reject_cluster_path
    try:
        events, failures = pipeline.enrich_clusters([candidate], Provider(), config)
    finally:
        pipeline.analyze_cluster = original_cluster_analysis

    output = capsys.readouterr().out
    assert failures == []
    assert len(events) == 1
    assert events[0].member_ids == ["single-source"]
    assert events[0].evidence[0].source_id == "official-example"
    assert "SINGLE-SOURCE OUTPUT CONTRACT" in captured["user"]
    assert '"source summary"' in captured["user"]
    assert "source-1 summary" not in captured["user"]
    assert "status=success" in output



def test_select_items_prefers_direct_xrp_when_relevance_scores_tie():
    config = load_intelligence_config()
    config = config.__class__(
        enabled=True,
        model=config.model,
        max_items_per_run=1,
        min_relevance_score=50,
        timeout_seconds=5,
    )
    general = item(70, "general-institutional-story")
    direct = item(70, "direct-xrp-story")
    direct.relevance_categories = ["direct_xrp_xrpl"]

    selected = select_items([general, direct], config)

    assert [candidate.candidate_id for candidate in selected] == ["direct-xrp-story"]


def test_rejected_model_attempts_log_exact_claims_and_evidence(capsys):
    from intelligence.pipeline import enrich_clusters

    config = load_intelligence_config().__class__(
        enabled=True,
        model="test-model",
        max_items_per_run=1,
        min_relevance_score=50,
        timeout_seconds=5,
    )
    candidate = NewsItem(
        title="Ripple announces an institutional partnership",
        url="https://example.test/ripple-partnership",
        source="Official Example",
        source_id="official-example",
        summary="Ripple announced an institutional partnership.",
        relevance_score=90,
        candidate_id="unsupported-claim-case",
        published_at=datetime.now(timezone.utc),
    )
    invalid_response = (
        '{"event_type":"partnership",'
        '"event_summary":"Ripple announced an institutional partnership.",'
        '"significance":"The source describes an institutional relationship.",'
        '"entities":["Ripple"],'
        '"claims":[{"text":"Ripple announced a $5 billion institutional partnership.",'
        '"certainty":"high","evidence":["source summary"]}]}'
    )

    class Provider:
        def generate(self, **kwargs):
            return LLMResponse(invalid_response, model="test-model")

    events, failures = enrich_clusters([candidate], Provider(), config)
    output = capsys.readouterr().out

    assert events == []
    assert len(failures) == 1
    assert "Intelligence selected candidate" in output
    assert "Ripple announces an institutional partnership" in output
    assert "model_attempt_audit" in output
    assert "attempt_1" in output and "attempt_2" in output
    assert "attempt_3" not in output
    assert "Ripple announced a $5 billion institutional partnership." in output
    assert "source summary" in output
    assert "unsupported evidence anchor" in output


def test_forecast_fields_flow_from_model_to_event_and_survive_round_trip():
    from intelligence.pipeline import enrich_items
    from intelligence.llm.base import LLMResponse

    config = load_intelligence_config().__class__(
        enabled=True, model="test-model", max_items_per_run=1,
        min_relevance_score=50, timeout_seconds=5,
    )

    class Provider:
        def generate(self, **kwargs):
            return LLMResponse(
                '{"event_type":"announcement","event_summary":"first","significance":"Routine.",'
                '"xrp_angle":"No direct XRP/Ripple angle.",'
                '"next_moves":["Likely: follow-up filing | Confirms if: EDGAR 8-K | Kills it if: withdrawal"],'
                '"claims":[{"text":"The source reports first.","evidence":["source title"]}]}',
                model="test-model",
            )

    events, failures = enrich_items([item(90, "first")], Provider(), config)
    assert failures == []
    event = events[0]
    assert event.xrp_angle == "No direct XRP/Ripple angle."
    assert event.next_moves[0].startswith("Likely: follow-up filing")
    restored = event_from_dict(event_to_dict(event))
    assert restored.next_moves == event.next_moves
    assert restored.xrp_angle == event.xrp_angle


def test_old_stored_events_without_forecast_fields_still_load():
    from intelligence.events import IntelligenceEvent

    value = event_to_dict(IntelligenceEvent(event_id="e", event_type="other", summary="s", significance=""))
    value.pop("xrp_angle")
    value.pop("next_moves")
    restored = event_from_dict(value)
    assert restored.xrp_angle == "" and restored.next_moves == []


def test_enrichment_tags_storyline_feeds_context_and_builds_recap():
    from intelligence.pipeline import enrich_clusters
    from intelligence.llm.base import LLMResponse

    config = load_intelligence_config().__class__(
        enabled=True, model="test-model", max_items_per_run=2,
        min_relevance_score=50, timeout_seconds=5,
    )
    prompts = []

    class Provider:
        def generate(self, **kwargs):
            prompts.append(kwargs["user"])
            return LLMResponse(
                '{"event_type":"announcement","event_summary":"quantum update","significance":"Routine.",'
                '"storyline":"Post-quantum crypto security",'
                '"claims":[{"text":"The source reports it.","evidence":["source title"]}]}',
                model="test-model",
            )

    storylines = {}
    from intelligence.storylines import record_storyline_event
    record_storyline_event(storylines, "Post-quantum crypto security", event_id="old",
                           summary="Ripple moves faster on quantum safety.", date="2026-12-04T00:00:00+00:00")
    events, failures = enrich_clusters([item(90, "binance quantum upgrade")], Provider(), config, storylines=storylines)
    assert failures == []
    assert "ACTIVE STORYLINES" in prompts[0] and "Post-quantum crypto security" in prompts[0]
    assert events[0].storyline == "Post-quantum crypto security"
    assert events[0].storyline_recap.startswith("development #2")
    assert "Ripple moves faster on quantum safety" in events[0].storyline_recap


def test_time_budget_defers_remaining_clusters(monkeypatch):
    from intelligence import pipeline
    from intelligence.llm.base import LLMResponse

    config = load_intelligence_config().__class__(
        enabled=True, model="test-model", max_items_per_run=3, min_relevance_score=50, timeout_seconds=5,
    )
    import itertools
    ticks = itertools.count(0, 40)  # every clock read advances 40s
    monkeypatch.setattr(pipeline.time, "monotonic", lambda: float(next(ticks)))
    monkeypatch.setenv("INTELLIGENCE_TIME_BUDGET_SECONDS", "60")

    class Provider:
        def generate(self, **kwargs):
            return LLMResponse(
                '{"event_type":"announcement","event_summary":"done","significance":"Routine.",'
                '"claims":[{"text":"The source reports it.","evidence":["source title"]}]}', model="m")

    events, failures = pipeline.enrich_clusters(
        [item(90, "alpha story one"), item(80, "beta story two"), item(70, "gamma story three")], Provider(), config,
    )
    assert len(events) == 1
    assert len(failures) == 2 and all("deferred by time budget" in f for f in failures)


def test_pipeline_offers_open_calls_applies_verdicts_and_records_new_calls():
    from datetime import datetime, timedelta, timezone
    from intelligence.pipeline import enrich_clusters
    from intelligence.forecasts import record_forecasts
    from intelligence.llm.base import LLMResponse

    config = load_intelligence_config().__class__(
        enabled=True, model="test-model", max_items_per_run=1, min_relevance_score=50, timeout_seconds=5,
    )
    state = {}
    [fid] = record_forecasts(
        state, event_id="old", entities=["Binance"],
        moves=["Likely: Binance publishes proof of reserves for migrated cold wallets"
               " | Confirms if: Binance proof of reserves audit released | Kills it if: no audit"],
        made_at=(datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),
    )
    prompts = []

    class Provider:
        def generate(self, **kwargs):
            prompts.append(kwargs["user"])
            return LLMResponse(
                '{"event_type":"announcement","event_summary":"proof of reserves","significance":"Routine.",'
                f'"resolves":[{{"forecast_id":"{fid}","outcome":"confirmed","reason":"Audit released."}}],'
                '"next_moves":["Possible: OKX follows with its own audit | Confirms if: OKX audit | Kills it if: none"],'
                '"claims":[{"text":"The source reports it.","evidence":["source title"]}]}',
                model="test-model",
            )

    events, failures = enrich_clusters(
        [item(90, "binance proof of reserves audit for migrated cold wallets")], Provider(), config,
        forecast_state=state,
    )
    assert failures == []
    assert "OPEN FORECASTS" in prompts[0] and fid in prompts[0]
    assert state["forecasts"][fid]["status"] == "confirmed"
    assert events[0].forecast_resolutions[0].startswith("✅ Confirms our")
    assert any(r["call"].startswith("OKX follows") and r["status"] == "open" for r in state["forecasts"].values())
