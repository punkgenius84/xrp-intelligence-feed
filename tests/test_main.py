from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import main
from models import NewsItem


def test_main_catches_pipeline_value_error_like_registry_errors(monkeypatch):
    monkeypatch.setattr(
        main,
        "settings_from_env",
        lambda: SimpleNamespace(dry_run=False),
    )

    def fail(*args, **kwargs):
        raise ValueError("bad discovery configuration")

    monkeypatch.setattr(main, "run_pipeline", fail)

    with pytest.raises(SystemExit, match="Pipeline configuration error: bad discovery configuration"):
        main.main()


def test_main_keeps_discovery_registry_errors_labeled_as_discovery_configuration(monkeypatch):
    monkeypatch.setattr(
        main,
        "settings_from_env",
        lambda: SimpleNamespace(dry_run=False),
    )

    def fail(*args, **kwargs):
        raise main.DiscoveryRegistryError("bad discovery registry")

    monkeypatch.setattr(main, "run_pipeline", fail)

    with pytest.raises(SystemExit, match="Discovery configuration error: bad discovery registry"):
        main.main()


def test_source_health_warning_after_24_hours(capsys):
    from datetime import datetime, timezone
    result = main.PipelineResult(
        discovery_results=[SimpleNamespace(source_id="swift")],
        health={
            "swift": {
                "last_status": "failed",
                "status_started_at": "2026-09-22T12:00:00+00:00",
                "last_attempt": "2026-09-23T11:45:00+00:00",
                "last_error": "HTTP 403",
            }
        },
    )
    main.print_source_health_warnings(
        result,
        now=datetime(2026, 9, 23, 12, tzinfo=timezone.utc),
    )
    output = capsys.readouterr().out
    assert "swift is failing" in output
    assert "24.0h" in output
    assert "HTTP 403" in output


def test_source_health_warning_ignores_recent_or_healthy_sources(capsys):
    from datetime import datetime, timezone
    result = main.PipelineResult(
        discovery_results=[
            SimpleNamespace(source_id="recent"),
            SimpleNamespace(source_id="healthy"),
        ],
        health={
            "recent": {
                "last_status": "empty",
                "status_started_at": "2026-09-23T01:00:00+00:00",
                "last_attempt": "2026-09-23T11:45:00+00:00",
                "last_error": "",
            },
            "healthy": {
                "last_status": "success",
                "status_started_at": "2026-09-22T00:00:00+00:00",
                "last_attempt": "2026-09-23T11:45:00+00:00",
                "last_error": "",
            },
        },
    )
    main.print_source_health_warnings(
        result,
        now=datetime(2026, 9, 23, 12, tzinfo=timezone.utc),
    )
    assert capsys.readouterr().out == ""


def test_intelligence_publish_requires_evidence_url(tmp_path, monkeypatch):
    from intelligence.events import IntelligenceEvent
    from types import SimpleNamespace
    from storage.intelligence_delivery_history import JsonIntelligenceDeliveryHistory
    from storage.intelligence_outbox import JsonIntelligenceOutboxState
    monkeypatch.setattr(
        main, "JsonIntelligenceDeliveryHistory",
        lambda: JsonIntelligenceDeliveryHistory(tmp_path / "intelligence_delivery_history.json"),
    )
    event = IntelligenceEvent(
        event_id="evt-1",
        event_type="announcement",
        summary="Test event",
        significance="Test significance",
        evidence=[],
    )
    settings = SimpleNamespace(dry_run=False, webhook_url="https://discord.com/api/webhooks/test/token")
    with pytest.raises(SystemExit, match="evidence URL"):
        main.publish_intelligence_events(
            [event], settings, publish_enabled=True,
            outbox_store=JsonIntelligenceOutboxState(tmp_path / "intelligence_outbox.json"),
        )


def test_intelligence_publish_holds_event_with_future_dated_evidence(monkeypatch, tmp_path):
    from datetime import datetime, timedelta, timezone
    from intelligence.events import IntelligenceEvent
    from intelligence.evidence import Evidence
    from storage.intelligence_delivery_history import JsonIntelligenceDeliveryHistory
    from storage.intelligence_outbox import JsonIntelligenceOutboxState

    monkeypatch.setattr(
        main, "JsonIntelligenceDeliveryHistory",
        lambda: JsonIntelligenceDeliveryHistory(tmp_path / "intelligence_delivery_history.json"),
    )
    sent = []

    class FakeWebhook:
        def __init__(self, url):
            self.url = url
        def send(self, message):
            sent.append(message)

    monkeypatch.setattr(main, "DiscordWebhook", FakeWebhook)
    event = IntelligenceEvent(
        event_id="evt-future",
        event_type="announcement",
        summary="Future-dated evidence must not be published",
        significance="Fail-closed date validation",
        evidence=[
            Evidence(
                source_id="source-1",
                source="Official source",
                url="https://example.com/future",
                published_at=(datetime.now(timezone.utc) + timedelta(days=3)).isoformat(),
                title="Official announcement",
                source_quality="primary",
            )
        ],
    )
    settings = SimpleNamespace(dry_run=False, webhook_url="https://discord.com/api/webhooks/test/token")
    outbox = JsonIntelligenceOutboxState(tmp_path / "intelligence_outbox.json")
    messages = []
    assert main.publish_intelligence_events(
        [event], settings, publish_enabled=True, outbox_store=outbox, out=messages.append,
    ) == 0
    assert sent == []
    assert len(outbox.load()) == 1
    assert any("future" in message.lower() and "held" in message.lower() for message in messages)


def test_intelligence_publish_holds_undated_evidence(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from intelligence.events import IntelligenceEvent
    from intelligence.evidence import Evidence
    from storage.intelligence_delivery_history import JsonIntelligenceDeliveryHistory
    from storage.intelligence_outbox import JsonIntelligenceOutboxState

    monkeypatch.setattr(
        main, "JsonIntelligenceDeliveryHistory",
        lambda: JsonIntelligenceDeliveryHistory(tmp_path / "intelligence_delivery_history.json"),
    )
    sent = []

    class FakeWebhook:
        def __init__(self, url):
            self.url = url
        def send(self, message):
            sent.append(message)

    monkeypatch.setattr(main, "DiscordWebhook", FakeWebhook)
    event = IntelligenceEvent(
        event_id="evt-undated",
        event_type="announcement",
        summary="Undated source must not be treated as fresh",
        significance="Publication time is unknown",
        evidence=[
            Evidence(
                source_id="source-1",
                source="Official source",
                url="https://example.com/undated",
                published_at="",
                title="Official announcement",
                source_quality="primary",
            )
        ],
    )
    settings = SimpleNamespace(dry_run=False, webhook_url="https://discord.com/api/webhooks/test/token")
    outbox = JsonIntelligenceOutboxState(tmp_path / "intelligence_outbox.json")
    messages = []

    assert main.publish_intelligence_events(
        [event], settings, publish_enabled=True, outbox_store=outbox, out=messages.append,
    ) == 0
    assert sent == []
    assert len(outbox.load()) == 1
    assert any("timestamp" in message.lower() and "held" in message.lower() for message in messages)


def test_intelligence_publish_posts_to_existing_channel(monkeypatch, tmp_path):
    from intelligence.events import IntelligenceEvent
    from intelligence.evidence import Evidence
    from types import SimpleNamespace
    from storage.intelligence_delivery_history import JsonIntelligenceDeliveryHistory
    monkeypatch.setattr(
        main, "JsonIntelligenceDeliveryHistory",
        lambda: JsonIntelligenceDeliveryHistory(tmp_path / "intelligence_delivery_history.json"),
    )

    sent = []

    class FakeWebhook:
        def __init__(self, url):
            self.url = url
        def send(self, message):
            sent.append(message)

    event = IntelligenceEvent(
        event_id="evt-1",
        event_type="announcement",
        summary="Test event",
        significance="Test significance",
        evidence=[
            Evidence(
                source_id="source-1",
                source="Official source",
                url="https://example.com/source",
                published_at=datetime.now(timezone.utc).isoformat(),
                title="Source title",
                source_quality="primary",
            )
        ],
    )
    monkeypatch.setattr(main, "DiscordWebhook", FakeWebhook)
    settings = SimpleNamespace(dry_run=False, webhook_url="https://discord.com/api/webhooks/test/token")
    from storage.intelligence_outbox import JsonIntelligenceOutboxState
    assert main.publish_intelligence_events(
        [event], settings, publish_enabled=True,
        outbox_store=JsonIntelligenceOutboxState(tmp_path / "intelligence_outbox.json"),
    ) == 1
    assert sent
    assert "https://example.com/source" in sent[0]


def test_discovery_success_persists_without_validators_or_pagination():
    result = SimpleNamespace(status="success", candidates=[object()], state_updates={}, pagination={})
    assert main._should_persist_discovery_progress(result) is True


def test_discovery_empty_persists_without_validators_or_pagination():
    result = SimpleNamespace(status="empty", candidates=[], state_updates={}, pagination={})
    assert main._should_persist_discovery_progress(result) is True


def test_discovery_observations_persist_without_candidates_or_validators():
    result = SimpleNamespace(
        status="partial", candidates=[], state_updates={}, pagination={},
        observations=[{"native_id": "/blog/undated", "title": "Undated official headline",
                       "url": "https://www.coinbase.com/blog/undated"}],
    )
    assert main._should_persist_discovery_progress(result) is True


def test_discovery_failed_does_not_count_as_successful_progress():
    result = SimpleNamespace(status="failed", candidates=[], state_updates={}, pagination={})
    assert main._should_persist_discovery_progress(result) is False



def test_publish_feed_reconciles_recovery_outbox_with_delivery_history(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from storage.delivery_history import JsonDeliveryHistory
    from storage.outbox import JsonOutboxState, QueuedPublication

    published_at = datetime(2026, 10, 11, 12, tzinfo=timezone.utc)
    item = QueuedPublication(
        key="discord|candidate-1|hash-1",
        candidate_id="candidate-1",
        content_hash="hash-1",
        title="Previously delivered item",
        url="https://example.test/item",
        source="Example",
        published_at=published_at,
        collected_at=published_at,
        relevance_score=55,
        detected_entities=["Ripple"],
        score_reasons=["high-value entity"],
    )
    outbox_path = tmp_path / "outbox.json"
    history_path = tmp_path / "delivery_history.json"
    outbox = JsonOutboxState(outbox_path)
    outbox.save([item])
    # Simulate legacy history whose key differs, while the official URL is
    # still identical. URL reconciliation must prevent replay across key migrations.
    from storage.delivery_history import PostedItem
    JsonDeliveryHistory(history_path).save([
        PostedItem(
            key="legacy-discord-key",
            source=item.source,
            title=item.title,
            url=item.url,
            published_at=item.published_at,
            posted_at=published_at,
            relevance_score=item.relevance_score,
            score_reason="high-value entity",
        )
    ], now=published_at)

    monkeypatch.setattr(main, "JsonDeliveryHistory", lambda: JsonDeliveryHistory(history_path))
    published = []
    monkeypatch.setattr(
        main,
        "publish",
        lambda items, settings: (
            published.extend(items),
            SimpleNamespace(posted_keys=[]),
        )[1],
    )
    monkeypatch.setattr(
        main,
        "load_intelligence_config",
        lambda: SimpleNamespace(enabled=False, publish_enabled=False),
    )

    settings = SimpleNamespace(
        dry_run=False,
        webhook_url="https://discord.com/api/webhooks/test/token",
        max_age_days=0,  # fixed 2026 dates in this test must not age out of the window
    )
    # Simulate stale seen-state: a fresh NewsItem with the same stable
    # publication identity appears in the current run's results.
    fresh_item = SimpleNamespace(
        candidate_id=item.candidate_id,
        content_hash=item.content_hash,
        title=item.title,
        url=item.url,
        source=item.source,
    )
    main.publish_feed([fresh_item], [], settings, outbox)

    assert outbox.load() == []
    assert published == []

def test_publish_feed_does_not_replay_successfully_delivered_item_on_next_run(monkeypatch, tmp_path, capsys):
    from datetime import datetime, timezone
    from storage.delivery_history import JsonDeliveryHistory
    from storage.outbox import JsonOutboxState, QueuedPublication

    stamp = datetime.now(timezone.utc)
    item = QueuedPublication(
        key="discord|candidate-repeat|hash-repeat",
        candidate_id="candidate-repeat",
        content_hash="hash-repeat",
        title="One-time delivery regression",
        url="https://example.test/one-time-delivery",
        source="Example",
        published_at=stamp,
        collected_at=stamp,
        relevance_score=55,
        detected_entities=["Ripple", "XRP"],
        score_reasons=["official source"],
    )
    outbox = JsonOutboxState(tmp_path / "outbox.json")
    history_path = tmp_path / "delivery_history.json"
    monkeypatch.setattr(main, "JsonDeliveryHistory", lambda: JsonDeliveryHistory(history_path))
    monkeypatch.setattr(
        main,
        "load_intelligence_config",
        lambda: SimpleNamespace(enabled=False, publish_enabled=False),
    )
    publish_calls = []

    def fake_publish(items, settings):
        publish_calls.append([item.url for item in items])
        return SimpleNamespace(posted_keys={item.key for item in items})

    monkeypatch.setattr(main, "publish", fake_publish)
    settings = SimpleNamespace(
        dry_run=False,
        webhook_url="https://discord.com/api/webhooks/test/token",
        max_age_days=14,
    )

    main.publish_feed([item], [], settings, outbox)
    main.publish_feed([item], [], settings, outbox)

    assert publish_calls == [[item.url], []]
    assert len(JsonDeliveryHistory(history_path).load()) == 1
    output = capsys.readouterr().out
    assert "Discord delivery state: queued_after_stale_filter=0 history_entries=0 already_delivered_removed=0 pending_after_reconciliation=1" in output
    assert "Discord delivery result: posted_this_run=1 queue_remaining=0" in output
    assert "Discord delivery state: queued_after_stale_filter=0 history_entries=1 already_delivered_removed=0 pending_after_reconciliation=0" in output
    assert "Discord delivery result: posted_this_run=0 queue_remaining=0" in output


def test_publish_feed_passes_intelligence_outbox_for_retry_delivery(monkeypatch):
    settings = SimpleNamespace(dry_run=False, webhook_url="https://discord.com/api/webhooks/test/token")
    sentinel_outbox = object()
    captured = {}

    monkeypatch.setattr(main, "publish", lambda items, settings: SimpleNamespace(posted_keys=[]))
    monkeypatch.setattr(
        main,
        "load_intelligence_config",
        lambda: SimpleNamespace(enabled=True, publish_enabled=True),
    )

    def capture(events, settings, *, publish_enabled, outbox_store=None, stale_after_days=30):
        captured["events"] = events
        captured["publish_enabled"] = publish_enabled
        captured["outbox_store"] = outbox_store
        captured["stale_after_days"] = stale_after_days
        return 0

    monkeypatch.setattr(main, "publish_intelligence_events", capture)
    main.publish_feed([], [], settings, None, sentinel_outbox)

    # Intelligence uses the same freshness window as the news feed (DEFAULT_MAX_AGE_DAYS
    # here, since the settings carry no max_age_days), capped by the intelligence default.
    assert captured == {
        "events": [],
        "publish_enabled": True,
        "outbox_store": sentinel_outbox,
        "stale_after_days": min(30, main.DEFAULT_MAX_AGE_DAYS),
    }


def test_source_health_warning_uses_github_actions_annotation(capsys):
    from datetime import datetime, timezone

    result = main.PipelineResult(
        discovery_results=[SimpleNamespace(source_id="swift")],
        health={
            "swift": {
                "last_status": "failed",
                "status_started_at": "2026-09-22T12:00:00+00:00",
                "last_attempt": "2026-09-23T11:45:00+00:00",
                "last_error": "HTTP 403",
            }
        },
    )

    main.print_source_health_warnings(
        result,
        now=datetime(2026, 9, 23, 12, tzinfo=timezone.utc),
    )

    assert "::warning::Source health — swift is failing" in capsys.readouterr().out


def test_unexpected_rss_source_exception_isolated_from_other_pipeline_work(monkeypatch, tmp_path):
    from storage.correlation_state import JsonCorrelationState
    from storage.database import JsonState
    from storage.discovery_state import JsonDiscoveryState

    source = {
        "source_id": "rss-boom",
        "name": "RSS boom",
        "url": "https://example.test/feed",
        "authority_tier": 1,
        "category": "regulatory",
        "entity_coverage": ["XRP"],
        "collection_type": "rss",
    }

    def explode(self):
        raise RuntimeError("feedparser internals exploded")

    monkeypatch.setattr(main.RSSCollector, "collect", explode)
    monkeypatch.setattr(
        main,
        "load_intelligence_config",
        lambda: SimpleNamespace(enabled=False),
    )

    result = main.run_pipeline(
        sources=[source],
        discovery_sources=[],
        state=main._NoSaveState(JsonState(tmp_path / "seen.json")),
        correlation_state=main._NoSaveState(JsonCorrelationState(tmp_path / "correlation.json")),
        discovery_state=main._NoSaveState(JsonDiscoveryState(tmp_path / "discovery.json")),
    )

    assert result.collected == []
    assert result.failures == ["rss-boom: unexpected collection error: feedparser internals exploded"]


def test_score_feed_reports_shadow_intelligence_eligibility(monkeypatch, capsys):
    monkeypatch.setattr(
        main,
        "load_intelligence_config",
        lambda: SimpleNamespace(
            enabled=True,
            min_relevance_score=35,
            max_items_per_run=5,
        ),
    )
    result = main.PipelineResult()
    main.score_feed(result)
    output = capsys.readouterr().out
    assert "Intelligence eligibility: 0 fresh candidates; 0 meet minimum relevance score 35; 0 selected (limit 5)" in output
    assert "no fresh candidates were available for enrichment" in output


def test_score_feed_shows_fresh_candidates_below_intelligence_minimum(monkeypatch, capsys):
    item = SimpleNamespace(
        relevance_score=20,
        title="Fresh low-score candidate",
        source="Example source",
        score_reasons=["no high-value entity match", "context keyword only"],
    )
    monkeypatch.setattr(
        main,
        "load_intelligence_config",
        lambda: SimpleNamespace(
            enabled=True,
            min_relevance_score=35,
            max_items_per_run=5,
        ),
    )
    result = main.PipelineResult(
        collected=[item],
        fresh=[item],
        publishable=[],
    )

    main.score_feed(result)
    output = capsys.readouterr().out
    assert "Intelligence below-minimum candidates (showing 1 of 1; capped at 5):" in output
    assert "[20] Fresh low-score candidate — Example source" in output
    assert "no high-value entity match" in output
    assert "context keyword only" in output



def test_score_feed_shows_relevance_near_misses_when_llm_is_disabled(monkeypatch, capsys):
    item = SimpleNamespace(
        relevance_score=24,
        title="Fresh payment infrastructure candidate",
        source="Official source",
        score_reasons=["institutional keyword (+7)", "context keyword (+4)"],
    )
    monkeypatch.setattr(
        main,
        "load_intelligence_config",
        lambda: SimpleNamespace(enabled=False),
    )
    result = main.PipelineResult(
        collected=[item],
        fresh=[item],
        publishable=[],
    )

    main.score_feed(result)
    output = capsys.readouterr().out
    assert "Relevance below-publish candidates (showing 1 of 1; capped at 5; publish threshold 30):" in output
    assert "[24] Fresh payment infrastructure candidate — Official source" in output
    assert "institutional keyword (+7)" in output
    assert "context keyword (+4)" in output


def test_partial_source_errors_are_labeled_as_warnings(capsys):
    main._print_source_failures(
        ["coinbase-blog: one official article lacks a reliable date", "sec-edgar: HTTP 500"],
        {"coinbase-blog"},
    )

    output = capsys.readouterr().out
    assert "Source warning (partial): coinbase-blog:" in output
    assert "Source failed: sec-edgar: HTTP 500" in output
    assert "Source failed: coinbase-blog:" not in output

def test_publish_feed_retains_outbox_if_delivery_history_cannot_be_saved(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    import pytest
    from storage.delivery_history import DeliveryHistoryError
    from storage.outbox import JsonOutboxState, QueuedPublication

    stamp = datetime.now(timezone.utc)
    item = QueuedPublication(
        key="discord|candidate-ledger-failure|hash-ledger-failure",
        candidate_id="candidate-ledger-failure",
        content_hash="hash-ledger-failure",
        title="Delivery ledger failure regression",
        url="https://example.test/ledger-failure",
        source="Example",
        published_at=stamp,
        collected_at=stamp,
        relevance_score=55,
        detected_entities=["Ripple"],
        score_reasons=["official source"],
    )
    outbox = JsonOutboxState(tmp_path / "outbox.json")
    outbox.enqueue([item])

    class BrokenHistory:
        def load(self):
            return []

        def record(self, items, posted_keys):
            raise DeliveryHistoryError("simulated disk write failure")

    monkeypatch.setattr(main, "JsonDeliveryHistory", BrokenHistory)
    monkeypatch.setattr(
        main,
        "load_intelligence_config",
        lambda: SimpleNamespace(enabled=False, publish_enabled=False),
    )
    monkeypatch.setattr(
        main,
        "publish",
        lambda items, settings: SimpleNamespace(posted_keys={item.key for item in items}),
    )
    settings = SimpleNamespace(
        dry_run=False,
        webhook_url="https://discord.com/api/webhooks/test/token",
        max_age_days=14,
    )

    with pytest.raises(SystemExit, match="recovery outbox entries were retained"):
        main.publish_feed([item], [], settings, outbox)

    assert [queued.key for queued in outbox.load()] == [item.key]




def test_run_pipeline_applies_cross_run_duplicate_gate_without_outbox_state(monkeypatch, tmp_path, capsys):
    from storage.correlation_state import JsonCorrelationState
    from storage.database import JsonState

    # Anchor to "now" so the 14-day delivery age gate never turns this into a time bomb.
    stamp = (datetime.now(timezone.utc) - timedelta(days=2)).replace(microsecond=0)
    later = stamp + timedelta(days=1)
    primary = NewsItem(
        title="MAS, Bank Negara Malaysia and Bank of Thailand partner to advance cross-border settlement in digital money through BLOOM",
        url="https://www.mas.gov.sg/news/media-releases/2026/bloom",
        source="Monetary Authority of Singapore",
        published_at=stamp,
        collected_at=stamp,
        source_id="mas-google-news-discovery",
        authority_tier=1,
        category="regulatory",
        candidate_id="mas:bloom-prior",
        content_hash="primary-hash",
        detected_entities=["Monetary Authority of Singapore", "Bank Negara Malaysia", "Bank of Thailand"],
        source_quality="primary",
        relevance_score=32,
    )
    card = main.build_correlation_card(primary)
    correlation_store = JsonCorrelationState(tmp_path / "correlation.json")
    correlation_state = correlation_store.load()
    JsonCorrelationState.upsert_card(
        correlation_state,
        candidate_id=card["candidate_id"],
        source_id=card["source_id"],
        published_at=stamp,
        high_value_entities=card["high_value_entities"],
        title_tokens=card["title_tokens"],
        content_hash=card["content_hash"],
        last_seen=stamp,
        source_quality="primary",
        relevance_score=32,
    )
    correlation_store.save(correlation_state, now=stamp)

    secondary = NewsItem(
        title="Singapore, Malaysia and Thailand central banks expand cross-border stablecoin initiative involving Ripple, Visa and Mastercard - The Block",
        url="https://news.google.com/rss/articles/example",
        source="The Block",
        published_at=later,
        collected_at=later,
        source_id="theblock-google-news-discovery",
        authority_tier=2,
        category="technology",
        candidate_id="theblock:bloom-later",
    )

    def collect_secondary(self):
        return [secondary]

    monkeypatch.setattr(main.RSSCollector, "collect", collect_secondary)
    monkeypatch.setattr(
        main,
        "load_intelligence_config",
        lambda: SimpleNamespace(enabled=False),
    )
    source = {
        "source_id": "theblock-google-news-discovery",
        "name": "The Block",
        "url": "https://example.test/feed",
        "authority_tier": 2,
        "category": "technology",
        "entity_coverage": ["XRP", "Ripple"],
        "collection_type": "rss",
    }

    result = main.run_pipeline(
        sources=[source],
        state=JsonState(tmp_path / "seen.json"),
        correlation_state=correlation_store,
    )

    assert result.publishable == []
    assert secondary.relevance_score >= 30
    assert "suppressed 1 correlated tier-2 duplicate" in capsys.readouterr().out


def test_delivery_title_key_drops_google_news_publisher_suffix():
    assert main.delivery_title_key(
        "Robinhood joins crypto firms seeking US national bank charters - cointelegraph.com", "Cointelegraph"
    ) == main.delivery_title_key("Robinhood joins crypto firms seeking US national bank charters", "Cointelegraph")
    assert main.delivery_title_key("Fed holds rates - Reuters", "Reuters") == "fed holds rates"
    # A dash that is part of the headline itself stays.
    assert main.delivery_title_key("XRP - the year in review", "CoinDesk") == "xrp the year in review"


def test_same_story_with_a_google_news_url_is_not_posted_twice(monkeypatch, tmp_path):
    # Dec 17 2026: Cointelegraph's RSS item and its Google News copy (other URL, other
    # candidate ID, " - cointelegraph.com" suffix) were both posted.
    from datetime import datetime, timedelta, timezone
    from storage.delivery_history import JsonDeliveryHistory, PostedItem
    from storage.outbox import JsonOutboxState, QueuedPublication

    now = datetime.now(timezone.utc)
    history_path = tmp_path / "delivery_history.json"
    JsonDeliveryHistory(history_path).save([
        PostedItem(
            key="discord|rss-candidate|rss-hash",
            source="Cointelegraph",
            title="Robinhood joins crypto firms seeking US national bank charters",
            url="https://cointelegraph.com/news/robinhood-joins-crypto-firms-seeking-us-national-bank-charters",
            published_at=now - timedelta(hours=13),
            posted_at=now - timedelta(hours=12),
            relevance_score=32,
            score_reason="medium keyword(s)",
        )
    ], now=now)
    copy = QueuedPublication(
        key="discord|gnews-candidate|gnews-hash",
        candidate_id="gnews-candidate",
        content_hash="gnews-hash",
        title="Robinhood joins crypto firms seeking US national bank charters - cointelegraph.com",
        url="https://news.google.com/rss/articles/example-robinhood",
        source="Cointelegraph",
        published_at=now - timedelta(hours=2),
        collected_at=now - timedelta(hours=1),
        relevance_score=32,
        detected_entities=[],
        score_reasons=["medium keyword(s)"],
    )
    other = QueuedPublication(
        key="discord|other|other-hash",
        candidate_id="other",
        content_hash="other-hash",
        title="OCC opens stablecoin licensing under Genius Act",
        url="https://example.test/occ",
        source="DL News",
        published_at=now - timedelta(hours=2),
        collected_at=now - timedelta(hours=1),
        relevance_score=36,
        detected_entities=[],
        score_reasons=["medium keyword(s)"],
    )
    outbox = JsonOutboxState(tmp_path / "outbox.json")
    outbox.save([copy, other])

    monkeypatch.setattr(main, "JsonDeliveryHistory", lambda: JsonDeliveryHistory(history_path))
    published = []
    monkeypatch.setattr(
        main,
        "publish",
        lambda items, settings: (published.extend(items), SimpleNamespace(posted_keys=[]))[1],
    )
    monkeypatch.setattr(
        main,
        "load_intelligence_config",
        lambda: SimpleNamespace(enabled=False, publish_enabled=False),
    )
    settings = SimpleNamespace(
        dry_run=False,
        webhook_url="https://discord.com/api/webhooks/test/token",
        max_age_days=3,
    )
    main.publish_feed([], [], settings, outbox)

    assert [item.title for item in published] == ["OCC opens stablecoin licensing under Genius Act"]
