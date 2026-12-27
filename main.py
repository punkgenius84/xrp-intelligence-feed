from concurrent.futures import ThreadPoolExecutor
import html
import re
import unicodedata
import time
import os
from urllib.parse import urlsplit
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser

from collectors.rss import FeedCollectionError, RSSCollector
from discovery.base import DiscoveryResult
from discovery.healing import plan_healing, recovery_notes
from discovery.dispatch import (DiscoveryDispatchError, DiscoveryRegistryError,
                                collect_source, load_discovery_sources)
from discovery.models import DiscoveryCandidate
from discovery.normalization import normalize_candidate
from discord.publisher import (DEFAULT_MAX_AGE_DAYS, publish, settings_from_env,
                               split_future_dated, split_stale)
from discord.intelligence import format_intelligence_event
from discord.topics import topic_for_event
from discord.webhook import DiscordError, DiscordWebhook
from intelligence.catch_up import effective_max_age_days, record_run_health
from intelligence.deduplication import deduplicate, reconsider_newly_qualified
from intelligence.correlation import (build_correlation_card, correlate,
                                      filter_secondary_opinion_commentary,
                                      suppress_correlated_secondary_duplicates)
from intelligence.configuration import load_intelligence_config
from intelligence.llm.ollama import OllamaProvider
from intelligence.llm.hosted import build_provider_from_env, hosted_provider_configured
from intelligence.pipeline import enrich_clusters, select_items, restore_failed_items_for_retry
from intelligence.events import event_to_dict
from intelligence.theses import update_theses
from intelligence.forecasts import backfill_forecasts

from intelligence.buried_signals import detect_buried_signals
from intelligence.entities import detect_entities
from intelligence.relevance import score_relevance
from intelligence.participant_dig import dig_event_participants
from intelligence.source_quality import classify_source_quality
from intelligence.event_quality import has_only_generic_evidence_titles
from sources.registry import SourceRegistryError, enabled_sources
from storage.correlation_state import CorrelationStateError, JsonCorrelationState
from storage.database import JsonState, StateFileError
from storage.outbox import JsonOutboxState, OutboxError, publication_key
from storage.discovery_state import DiscoveryStateError, JsonDiscoveryState
from storage.intelligence_state import IntelligenceStateError, JsonIntelligenceState
from storage.intelligence_outbox import IntelligenceOutboxError, JsonIntelligenceOutboxState
from storage.intelligence_delivery_history import (IntelligenceDeliveryHistoryError, JsonIntelligenceDeliveryHistory, event_signature_keys)
from storage.intelligence_quarantine import IntelligenceQuarantineError, JsonIntelligenceQuarantineState
from storage.delivery_history import DeliveryHistoryError, JsonDeliveryHistory



# Only these pagination keys represent durable continuation progress. Fetch counters
# and page-count telemetry must never become a false frontier.
_PAGINATION_PROGRESS_KEYS = frozenset({
    "federal_register_terms",
    "ofac_recent_actions",
    "fincen_press_releases",
    "fdic_press_releases",
    "treasury_press_releases",
    "next_issuer_index",
    "edgar_known_filers",
    "xrpl_known_voting",
    "xrpl_amendment_alerts",
    "courtlistener_last_query",
    "frbservices_last_fetch",
    "patent_gazette",
    "fed_account_requests",
    "nydfs_releases",
    "xrpl_network",
    "xrpl_supply",
})



_TITLE_SUFFIX = re.compile(r"\s+[-\u2013\u2014|]\s+([^-\u2013\u2014|]{2,60})$")


def delivery_title_key(title: str, source: str = "") -> str:
    """Title identity for "already posted": Google News adds " - cointelegraph.com" (or the
    outlet's name) to a headline the outlet's own RSS feed gives plain, so the same story
    arrived twice with different URLs and candidate IDs and was posted twice (Dec 17)."""
    text = unicodedata.normalize("NFKC", str(title or "")).strip()
    match = _TITLE_SUFFIX.search(text)
    if match:
        suffix = match.group(1).strip().casefold()
        if "." in suffix or suffix == str(source or "").strip().casefold():
            text = text[:match.start()]
    words = re.findall(r"[a-z0-9]+", text.casefold())
    return " ".join(words)

def _has_pagination_progress(pagination: object) -> bool:
    return isinstance(pagination, dict) and bool(
        _PAGINATION_PROGRESS_KEYS.intersection(pagination)
    )

def _should_persist_discovery_progress(result: DiscoveryResult) -> bool:
    return result.status in {"success", "empty", "partial"} and (
        bool(result.candidates)
        or result.status == "empty"
        or bool(result.state_updates)
        or bool(result.observations)
        or _has_pagination_progress(result.pagination)
    )


@dataclass(slots=True)
class PipelineResult:
    collected: list = field(default_factory=list)
    fresh: list = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    reports: list = field(default_factory=list)
    discovery_results: list[DiscoveryResult] = field(default_factory=list)
    health: dict[str, dict] = field(default_factory=dict)
    buried_signals: list = field(default_factory=list)
    publishable: list | None = None
    intelligence_events: list = field(default_factory=list)
    intelligence_failures: list[str] = field(default_factory=list)
    reconsidered: list = field(default_factory=list)
    max_age_days: float | None = None  # this run's age cutoff (widened after an outage)
    healing_notes: list[str] = field(default_factory=list)
    healing_covered: dict[str, str] = field(default_factory=dict)


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _plain_text(value: str) -> str:
    parser = _PlainText()
    parser.feed(value)
    return " ".join(html.unescape(" ".join(parser.parts)).split())


def _score_observed_relevance(items, publish_score: int) -> None:
    """Score all observed candidates for diagnostics before seen/dedup filtering."""
    for item in items:
        detect_entities(item)
        classify_source_quality(item)
        score_relevance(item)

    bands = {
        "0-14": 0,
        "15-29": 0,
        "30-49": 0,
        "50-69": 0,
        "70-100": 0,
    }
    for item in items:
        score = item.relevance_score
        if score < 15:
            bands["0-14"] += 1
        elif score < 30:
            bands["15-29"] += 1
        elif score < 50:
            bands["30-49"] += 1
        elif score < 70:
            bands["50-69"] += 1
        else:
            bands["70-100"] += 1

    qualifying = sum(item.relevance_score >= publish_score for item in items)
    print(
        "Relevance audit (before seen/dedup; not a delivery count): "
        f"observed={len(items)} | score bands={bands} | "
        f"score>={publish_score}={qualifying}"
    )

    source_yield: dict[str, dict[str, int]] = {}
    for item in items:
        source_key = item.source_id or item.source or "unknown-source"
        metrics = source_yield.setdefault(source_key, {
            "observed": 0, "qualifying": 0, "best_score": 0, "primary": 0,
        })
        metrics["observed"] += 1
        metrics["qualifying"] += int(item.relevance_score >= publish_score)
        metrics["best_score"] = max(metrics["best_score"], item.relevance_score)
        metrics["primary"] += int(getattr(item, "source_quality", "") == "primary")

    print(
        "Relevance audit qualifying candidates by source "
        "(detailed observed and zero-yield counts follow):"
    )
    print(
        f"Relevance audit source yield (before seen/dedup; publish threshold={publish_score}; not a delivery count):"
    )
    for source_key, metrics in sorted(
        source_yield.items(),
        key=lambda pair: (
            -pair[1]["qualifying"], -pair[1]["best_score"],
            -pair[1]["observed"], pair[0],
        ),
    ):
        print(
            f"  {source_key}: observed={metrics['observed']} "
            f"qualifying={metrics['qualifying']} best_score={metrics['best_score']} "
            f"primary={metrics['primary']}"
        )

    top_items = sorted(
        items,
        key=lambda item: (-item.relevance_score, item.title.casefold()),
    )[:5]
    if top_items:
        print(
            "Relevance audit top observed candidates "
            f"(up to {len(top_items)}; may include previously seen/duplicate items):"
        )
        for item in top_items:
            reasons = "; ".join(item.score_reasons[:2]) or "no configured relevance signals"
            entities = ", ".join(item.detected_entities) or "none"
            published = getattr(item, "published_at", None) or getattr(item, "collected_at", None)
            published_label = published.date().isoformat() if published is not None else "date unknown"
            print(
                f"  [{item.relevance_score}] [{published_label}] {item.title} — {item.source} "
                f"| entities={entities} | {reasons}"
            )



def _discovery_host(source: dict) -> str:
    url = str(source.get("source_url") or source.get("url") or "")
    return urlsplit(url).netloc.casefold() or str(source.get("source_id", ""))


def _prefetch_discovery(discovery_sources, discovery_state_value):
    """Fetch discovery sources in parallel; return (result, elapsed_ms) in config order.

    Sources on the same host run one after another inside a single worker so we never
    hammer one site (several adapters share news.google.com). Different hosts run in
    parallel. Adapters only read state during collection; every state mutation still
    happens afterwards on the main thread, in the original configured order.
    """
    workers = max(1, int(os.environ.get("DISCOVERY_WORKERS", "8")))
    by_host: dict[str, list[int]] = {}
    for index, source in enumerate(discovery_sources):
        by_host.setdefault(_discovery_host(source), []).append(index)

    def run_group(indices):
        out = {}
        for index in indices:
            source = discovery_sources[index]
            started_at = time.monotonic()
            print(f"Discovery start: {source.get('source_id', 'unknown-source')}")
            result = collect_source(source, discovery_state_value)
            out[index] = (result, round((time.monotonic() - started_at) * 1000))
        return out

    results: dict[int, tuple] = {}
    if workers == 1 or len(by_host) <= 1:
        for indices in by_host.values():
            results.update(run_group(indices))
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(by_host))) as pool:
            futures = [pool.submit(run_group, indices) for indices in by_host.values()]
            for future in futures:
                # .result() re-raises configuration errors exactly like the sequential loop.
                results.update(future.result())
    return [results[index] for index in range(len(discovery_sources))]

def normalize_item(item):
    item.title = unicodedata.normalize("NFKC", " ".join(item.title.split()))
    if item.source:
        suffix = re.compile(r"(?:\s*[|—–-]\s*)" + re.escape(item.source) + r"\s*$", re.IGNORECASE)
        item.title = suffix.sub("", item.title).strip()
    item.url = item.url.strip()
    item.summary = unicodedata.normalize("NFKC", _plain_text(item.summary))
    return item


def run_pipeline(
    sources=None,
    state=None,
    discovery_sources=None,
    discovery_state=None,
    correlation_state=None,
    outbox_state=None,
    intelligence_state=None,
    intelligence_outbox=None,
    max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    allow_reconsideration: bool = False,
) -> PipelineResult:
    from intelligence.configuration import (read_object, validate_keyword_groups,
                                            validate_thresholds, validate_word_groups)

    configured_sources = enabled_sources() if sources is None else sources
    run_discovery = sources is None or discovery_sources is not None
    if run_discovery and discovery_sources is None:
        discovery_sources = load_discovery_sources()
    validate_word_groups(read_object("config/entities.json", "entities"),
                         ("assets", "companies", "regulators", "government", "finance"), "entities")
    validate_keyword_groups(read_object("config/keywords.json", "keywords"))
    thresholds = validate_thresholds(read_object("config/thresholds.json", "thresholds"))
    state = state or JsonState()
    seen = state.load()

    intelligence_config = load_intelligence_config()
    intelligence_store = None
    intelligence_state_value = None
    if intelligence_config.enabled:
        intelligence_store = intelligence_state or JsonIntelligenceState()
        intelligence_state_value = intelligence_store.load()
        stale_ids = JsonIntelligenceState.mark_stale_older_than(
            intelligence_state_value,
            now=datetime.now().astimezone(),
            max_age=timedelta(days=intelligence_config.stale_after_days),
        )
        if stale_ids:
            print(f"Intelligence lifecycle: marked {len(stale_ids)} event(s) stale")
        # Backfill and reconcile durable thesis records from existing event history.
        update_theses(intelligence_state_value, datetime.now().astimezone().isoformat())
        seeded = backfill_forecasts(intelligence_state_value)
        if seeded:
            print(f"Forecasts: seeded {seeded} open call(s) from existing analyses")
        # Widen the age cutoff after an outage so stories from the gap aren't dropped.
        max_age_days = effective_max_age_days(max_age_days, intelligence_state_value)

    correlation_store = correlation_state or JsonCorrelationState()
    correlation_state_value = correlation_store.load()

    discovery_store = None
    discovery_state_value = None
    discovery_results: list[DiscoveryResult] = []
    if run_discovery:
        discovery_store = discovery_state or JsonDiscoveryState()
        discovery_state_value = discovery_store.load()

    collected = []
    failures = []
    reports = []
    # Build collectors first (configuration errors still abort immediately), then fetch
    # the feeds in parallel and process the outcomes in configured order.
    collectors = []
    for source in configured_sources:
        collection_type = source.get("collection_type", "rss")
        collector_factory = {"rss": RSSCollector}.get(collection_type)
        if collector_factory is None:
            raise ValueError(
                f"Unsupported collection_type {collection_type!r} for "
                f"{source.get('source_id', 'unknown source')}"
            )
        collectors.append((source, collector_factory(source)))

    def _collect(pair):
        try:
            return pair[1].collect(), None
        except Exception as exc:  # re-raised/handled below on the main thread
            return None, exc

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(collectors) or 1))) as pool:
        outcomes = list(pool.map(_collect, collectors))

    for (source, collector), (items, error) in zip(collectors, outcomes):
        try:
            if error is not None:
                raise error
            collected.extend(items)
            reports.append(collector.last_report)
        except FeedCollectionError as exc:
            failures.append(str(exc))
            reports.append(collector.last_report if collector is not None else None)
        except ValueError:
            # Configuration errors (for example an unsupported collection type)
            # must still abort the pipeline rather than being mislabeled as a
            # source outage.
            raise
        except Exception as exc:
            source_id = source.get("source_id", "unknown source")
            failures.append(f"{source_id}: unexpected collection error: {exc}")
            reports.append(collector.last_report if collector is not None else None)

    healing = None
    if run_discovery:
        # Back off from official sites that block the runner, cover them with a
        # same-site Google News search, and let them recover on their own.
        healing = plan_healing(discovery_sources, discovery_state_value)
        for note in healing.notes:
            print(note)
        prefetched = _prefetch_discovery(healing.sources, discovery_state_value)
        for source, (result, elapsed_ms) in zip(healing.sources, prefetched):
            source_id = source.get("source_id", "unknown-source")
            print(
                f"Discovery complete: {source_id} status={result.status} "
                f"candidates={len(result.candidates)} elapsed_ms={elapsed_ms}"
            )
            discovery_results.append(result)
            collected.extend(result.candidates)
            JsonDiscoveryState.record_health(
                discovery_state_value,
                result.source_id,
                result.fetched_at,
                result.status,
                len(result.candidates),
                "; ".join(result.errors),
            )
            for observation in result.observations:
                change = JsonDiscoveryState.record_observation(
                    discovery_state_value, result.source_id, observation, result.fetched_at
                )
                if change is not None:
                    previous_title = (
                        f" previous_title={change['previous_title']!r}"
                        if change.get("previous_title") else ""
                    )
                    print(
                        f"Discovery observation: {result.source_id} {change['change']} "
                        f"undated official route title={change['title']!r}"
                        f"{previous_title} "
                        f"first_seen={change['first_seen_time']} url={change['url']}"
                    )
            if result.errors:
                failures.extend(f"{result.source_id}: {error}" for error in result.errors)

    normalized = [
        normalize_candidate(item) if isinstance(item, DiscoveryCandidate) else normalize_item(item)
        for item in collected
    ]
    # Reject implausibly future-dated candidates before deduplication. Otherwise a
    # bad source date can poison seen.json and prevent the corrected item from ever
    # being reconsidered after its publication date is fixed.
    normalized, future_dated = split_future_dated(normalized)
    if future_dated:
        print(
            f"Discovery: ignored {len(future_dated)} candidate(s) with publication dates "
            "more than 24 hours in the future before deduplication"
        )

    # Score every currently observed candidate before seen-state filtering so a
    # run with New: 0 can still tell us whether discovery is finding relevant news.
    # The audit itself is diagnostic; a separate 72-hour threshold-crossing check
    # below can safely reconsider recent seen items after scoring logic changes.
    # Regulator events (roundtables, hearings, advisory committees) often name nobody in
    # the headline. Read the official page for named Ripple people or XRP before scoring.
    if run_discovery:
        try:
            normalized.extend(dig_event_participants(normalized))
        except Exception as exc:  # never let the check stop a run
            print(f"Participant check: skipped after an unexpected error: {exc}")
    _score_observed_relevance(normalized, thresholds["publish_score"])
    fresh, seen = deduplicate(normalized, seen)
    reconsidered = (
        reconsider_newly_qualified(
            normalized,
            fresh,
            correlation_state_value["cards"],
            publish_score=thresholds["publish_score"],
            max_age_days=max_age_days,
        )
        if allow_reconsideration else []
    )
    if reconsidered:
        print(
            f"Relevance reconsideration: released {len(reconsidered)} recent previously-seen "
            f"candidate(s) that newly cleared score {thresholds['publish_score']}"
        )
        for item in reconsidered[:5]:
            print(f"  reconsidered: [{item.relevance_score}] {item.title} — {item.source}")
    processing_items = [*fresh, *reconsidered]

    # Refresh cards already in memory even when deduplication says an item is not fresh.
    # A stable candidate ID with a new content hash is an update to the same event, not
    # a second event. Existing cards are never recreated merely because they were observed.
    for item in normalized:
        candidate_id = item.candidate_id or item.fingerprint
        existing = correlation_state_value["cards"].get(candidate_id)
        if existing is None:
            continue
        if existing["content_hash"] != item.content_hash:
            detect_entities(item)
            card = build_correlation_card(item)
            JsonCorrelationState.upsert_card(
                correlation_state_value,
                candidate_id=card["candidate_id"],
                source_id=card["source_id"],
                published_at=datetime.fromisoformat(
                    card["published_at"].replace("Z", "+00:00")
                ),
                high_value_entities=card["high_value_entities"],
                title_tokens=card["title_tokens"],
                content_hash=card["content_hash"],
                last_seen=datetime.fromisoformat(
                    card["last_seen"].replace("Z", "+00:00")
                ),
                source_quality=item.source_quality,
                relevance_score=item.relevance_score,
                incident_amounts=card["incident_amounts"],
            )
        else:
            JsonCorrelationState.touch_card(
                correlation_state_value,
                candidate_id=candidate_id,
                last_seen=item.collected_at,
                source_quality=item.source_quality,
                relevance_score=item.relevance_score,
            )

    # Correlation is downstream of relevance scoring and never changes scores.
    # Delivery gates run in live and dry-run modes alike so previews reflect the
    # same stale-item, secondary-commentary, and duplicate rules as production.
    correlate(processing_items, history=list(correlation_state_value["cards"].values()))
    buried_signals = detect_buried_signals(
        processing_items, publish_score=thresholds["publish_score"]
    )
    publishable = [item for item in processing_items if item.relevance_score >= thresholds["publish_score"]]
    publishable, held_commentary = filter_secondary_opinion_commentary(publishable)
    if held_commentary:
        print(
            f"Discord: held {len(held_commentary)} secondary-source opinion/price-commentary "
            "headline(s) from normal-feed eligibility; relevance scores unchanged"
        )
        for item in held_commentary[:5]:
            print(f"  held secondary commentary: [{item.relevance_score}] {item.title} — {item.source}")

    queueable, too_old = split_stale(publishable, max_age_days)
    if too_old:
        print(f"Discord: {len(too_old)} relevant item(s) older than {max_age_days} days "
              "were not queued for delivery")
        stale_ids = {id(item) for item in too_old}
        publishable = [item for item in publishable if id(item) not in stale_ids]

    queueable, suppressed_duplicates = suppress_correlated_secondary_duplicates(
        queueable,
        publish_score=thresholds["publish_score"],
        history=list(correlation_state_value["cards"].values()),
    )
    if suppressed_duplicates:
        suppressed_ids = {id(item) for item in suppressed_duplicates}
        publishable = [item for item in publishable if id(item) not in suppressed_ids]
        print(
            f"Discord: suppressed {len(suppressed_duplicates)} correlated tier-2 "
            "duplicate(s); primary-source coverage preferred"
        )
        for item in suppressed_duplicates[:5]:
            print(f"  suppressed secondary duplicate: [{item.relevance_score}] {item.title} — {item.source}")
    if outbox_state is not None:
        outbox_state.enqueue(queueable)

    intelligence_events = []
    intelligence_failures: list[str] = []
    if intelligence_config.enabled:
        if hosted_provider_configured():
            # Hosted free-tier models (Gemini -> Groq) replace the CPU-bound local model.
            provider = build_provider_from_env(timeout=min(intelligence_config.timeout_seconds, 120.0))
        else:
            provider = OllamaProvider(
                model=intelligence_config.model,
                timeout=intelligence_config.timeout_seconds,
            )
        intelligence_events, intelligence_failures = enrich_clusters(
            processing_items,
            provider,
            intelligence_config,
            historical_events=(
                intelligence_state_value.get("events", {})
                if isinstance(intelligence_state_value, dict)
                else {}
            ),
            historical_theses=(
                intelligence_state_value.get("theses", {})
                if isinstance(intelligence_state_value, dict)
                else {}
            ),
            storylines=(
                intelligence_state_value.setdefault("storylines", {})
                if isinstance(intelligence_state_value, dict)
                else None
            ),
            forecast_state=(
                intelligence_state_value if isinstance(intelligence_state_value, dict) else None
            ),
            max_age_days=max_age_days,
        )
        retry_ids = restore_failed_items_for_retry(
            processing_items, intelligence_events, intelligence_failures, seen, intelligence_config
        )
        record_run_health(intelligence_state_value, intelligence_failures, attempted=len(processing_items))
        if retry_ids:
            print(
                f"Intelligence retry safety: released {len(retry_ids)} failed high-relevance "
                "candidate(s) from seen state so a later run can retry enrichment"
            )
        if intelligence_state_value is not None:
            now = datetime.now().astimezone().isoformat()
            for event in intelligence_events:
                for superseded_id in event.supersedes:
                    JsonIntelligenceState.mark_superseded(
                        intelligence_state_value,
                        superseded_id,
                        event.event_id,
                        now,
                    )
                JsonIntelligenceState.upsert(
                    intelligence_state_value,
                    event.event_id,
                    event_to_dict(event),
                    now,
                )
        if intelligence_outbox is not None and intelligence_events:
            intelligence_outbox.enqueue(intelligence_events)

    # Persist only the thin, bounded correlation memory after enrichment. This must
    # succeed before the shared seen set is saved, so a failed memory write leaves
    # candidates eligible for pairing on the next run.
    for item in processing_items:
        if item.source_id:
            card = build_correlation_card(item)
            JsonCorrelationState.upsert_card(
                correlation_state_value,
                candidate_id=card["candidate_id"],
                source_id=card["source_id"],
                published_at=datetime.fromisoformat(
                    card["published_at"].replace("Z", "+00:00")
                ),
                high_value_entities=card["high_value_entities"],
                title_tokens=card["title_tokens"],
                content_hash=card["content_hash"],
                last_seen=datetime.fromisoformat(
                    card["last_seen"].replace("Z", "+00:00")
                ),
                source_quality=item.source_quality,
                relevance_score=item.relevance_score,
            )
    correlation_store.save(correlation_state_value)

    if intelligence_store is not None and intelligence_state_value is not None:
        intelligence_store.save(intelligence_state_value)

    if discovery_store is not None and discovery_state_value is not None:
        for result in discovery_results:
            # A successful/partial discovery attempt can make durable progress even
            # when the adapter has no validators or pagination frontier to persist.
            # Persisting only ETags/frontiers otherwise leaves last_successful_fetch
            # stale for candidate-only and empty successful sources.
            if _should_persist_discovery_progress(result):
                source_update_time = result.fetched_at
                watermarks = {}
                for candidate in result.candidates:
                    metadata = candidate.source_native_metadata
                    cik = metadata.get("cik", "")
                    filing_date = metadata.get("filing_date", "")
                    accession = metadata.get("accession_number", "")
                    marker = f"{filing_date}:{accession}"
                    if cik and filing_date:
                        if cik not in watermarks or marker > watermarks[cik]:
                            watermarks[cik] = marker
                JsonDiscoveryState.record_success(
                    discovery_state_value, result.source_id, source_update_time,
                    result.state_updates,
                    watermark=watermarks,
                    pagination=result.pagination,
                )
            for candidate in result.candidates:
                JsonDiscoveryState.observe_candidate(
                    discovery_state_value, candidate.candidate_id,
                    candidate.content_hash, result.fetched_at,
                )
        # Observation tracking is opt-in per source. Clear transient records from any
        # source that is not explicitly opted in, including records from pre-opt-in runs.
        for configured_source in discovery_sources:
            if configured_source.get("track_undated_observations") is True:
                continue
            source_state = discovery_state_value["sources"].get(configured_source.get("source_id", ""))
            if isinstance(source_state, dict):
                source_state.pop("observations", None)
        discovery_store.save(discovery_state_value)

    # Discovery validators/candidate state and correlation memory must persist before
    # discovery items enter the shared seen set. If either save fails, a later run
    # can rediscover them.
    state.save(seen)
    health = {
        result.source_id: discovery_state_value["sources"].get(result.source_id, {}).get("health", {})
        for result in discovery_results
        if discovery_state_value is not None
    }
    healing_notes = []
    if healing is not None:
        healing_notes = list(healing.skipped.values())
        for note in recovery_notes(healing, discovery_results):
            print(note)
            healing_notes.append(note)
    pipeline_result = PipelineResult(
        collected,
        fresh,
        failures,
        reports,
        discovery_results,
        health,
        buried_signals,
        publishable,
        intelligence_events,
        intelligence_failures,
        reconsidered,
        max_age_days,
    )
    if healing is not None:
        pipeline_result.healing_notes = healing_notes
        pipeline_result.healing_covered = dict(healing.covered)
    return pipeline_result


class _NoSaveState:
    """Wraps a state store so a dry run reads state but never writes it."""

    def __init__(self, inner):
        self._inner = inner

    def load(self):
        return self._inner.load()

    def save(self, *args, **kwargs):
        return None


def collect_feed(discord_settings):
    """Run collection/state processing with the same dry-run semantics as main()."""
    try:
        if discord_settings.dry_run:
            return (
                run_pipeline(
                    state=_NoSaveState(JsonState()),
                    discovery_state=_NoSaveState(JsonDiscoveryState()),
                    correlation_state=_NoSaveState(JsonCorrelationState()),
                    intelligence_state=_NoSaveState(JsonIntelligenceState()),
                    allow_reconsideration=False,
                ),
                None,
                None,
            )
        outbox_store = JsonOutboxState() if getattr(discord_settings, "webhook_url", "") else None
        intelligence_outbox_store = (
            JsonIntelligenceOutboxState()
            if getattr(discord_settings, "webhook_url", "")
            else None
        )
        result = run_pipeline(
            outbox_state=outbox_store,
            intelligence_outbox=intelligence_outbox_store,
            max_age_days=getattr(discord_settings, "max_age_days", DEFAULT_MAX_AGE_DAYS),
            allow_reconsideration=True,
        ) if outbox_store is not None else run_pipeline(allow_reconsideration=True)
        return result, outbox_store, intelligence_outbox_store
    except (
        StateFileError,
        DiscoveryStateError,
        CorrelationStateError,
        IntelligenceStateError,
        OutboxError,
        IntelligenceOutboxError,
    ) as exc:
        raise SystemExit(f"State error: {exc}") from exc
    except SourceRegistryError as exc:
        raise SystemExit(f"Source configuration error: {exc}") from exc
    except (DiscoveryRegistryError, DiscoveryDispatchError) as exc:
        raise SystemExit(f"Discovery configuration error: {exc}") from exc
    except ValueError as exc:
        raise SystemExit(f"Pipeline configuration error: {exc}") from exc


def print_source_health_warnings(result: PipelineResult, *, now: datetime | None = None) -> None:
    current = now or datetime.now().astimezone()
    cutoff_seconds = 24 * 60 * 60
    # "Empty" is not "broken": keyword searches on niche topics (a Thai stablecoin
    # hearing, Senate CLARITY Act pages) can be quiet for days. Warn after a week.
    empty_cutoff_seconds = 7 * 24 * 60 * 60
    for discovery_result in result.discovery_results:
        health = result.health.get(discovery_result.source_id, {})
        status = health.get("last_status")
        started_raw = health.get("status_started_at")
        if status not in {"failed", "empty", "partial"} or not started_raw:
            continue
        try:
            started = datetime.fromisoformat(started_raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        if started.tzinfo is None:
            started = started.replace(tzinfo=current.tzinfo)
        age = (current.astimezone() - started.astimezone()).total_seconds()
        if age < (empty_cutoff_seconds if status == "empty" else cutoff_seconds):
            continue
        hours = age / 3600
        label = {"failed": "failing", "empty": "empty", "partial": "partially failing"}[status]
        cover = (getattr(result, "healing_covered", None) or {}).get(discovery_result.source_id)
        if status == "failed" and cover:
            # Covered by a same-site fallback: a note, not a repeating warning.
            print(f"Source healing: {discovery_result.source_id} still failing for {hours:.1f}h "
                  f"({health.get('last_error', '')[:80]}); covered by {cover}")
            continue
        print(
            f"::warning::Source health — {discovery_result.source_id} is {label} "
            f"for {hours:.1f}h (last attempt {health.get('last_attempt', 'unknown')})"
        )
        error = health.get("last_error", "")
        if error:
            print(f"  Last error: {error}")


def print_intelligence_queue_health(
    pending: list,
    *,
    now: datetime | None = None,
    warning_after: timedelta = timedelta(hours=24),
    out=print,
) -> None:
    """Report durable outbox age without changing, expiring, or quarantining entries."""
    if not pending:
        out("Intelligence outbox health: pending=0")
        return

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)

    queued_at_values = []
    for item in pending:
        queued_at = getattr(item, "queued_at", None)
        if not isinstance(queued_at, datetime):
            continue
        if queued_at.tzinfo is None:
            queued_at = queued_at.replace(tzinfo=timezone.utc)
        queued_at_values.append(queued_at.astimezone(timezone.utc))

    if not queued_at_values:
        out(
            f"::warning::Intelligence outbox has {len(pending)} pending event(s) "
            "but no valid queued_at timestamps"
        )
        return

    oldest_age = max(0.0, (current - min(queued_at_values)).total_seconds())
    newest_age = max(0.0, (current - max(queued_at_values)).total_seconds())
    out(
        f"Intelligence outbox health: pending={len(pending)} "
        f"oldest_age_hours={oldest_age / 3600:.1f} "
        f"newest_age_hours={newest_age / 3600:.1f}"
    )
    if oldest_age >= warning_after.total_seconds():
        out(
            f"::warning::Intelligence outbox backlog: oldest pending event has been queued "
            f"for {oldest_age / 3600:.1f}h; check delivery status and allow freshness safeguards to run"
        )


def _print_source_failures(failures: list[str], partial_source_ids: set[str]) -> None:
    """Distinguish recoverable partial-source warnings from complete source failures."""
    for failure in failures:
        source_id = failure.partition(":")[0].strip()
        if source_id in partial_source_ids:
            print(f"Source warning (partial): {failure}")
        else:
            print(f"Source failed: {failure}")


def score_feed(result: PipelineResult) -> list:
    """Select and report publishable scored items without changing scoring behavior."""
    from intelligence.configuration import read_object, validate_thresholds

    publish_score = validate_thresholds(
        read_object("config/thresholds.json", "thresholds")
    )["publish_score"]
    relevant = result.publishable if result.publishable is not None else [
        item for item in [*result.fresh, *result.reconsidered]
        if item.relevance_score >= publish_score
    ]

    collected, fresh = result.collected, result.fresh
    reconsidered = result.reconsidered
    processing_items = [*fresh, *reconsidered]
    buried_signals = result.buried_signals
    print(
        f"Collected: {len(collected)} | New: {len(fresh)} | Reconsidered: {len(reconsidered)} "
        f"| Relevant: {len(relevant)} | Buried signals: {len(buried_signals)} "
        f"| Intelligence events: {len(result.intelligence_events)}"
    )
    intelligence_config = load_intelligence_config()
    if intelligence_config.enabled:
        eligible_count = sum(
            item.relevance_score >= intelligence_config.min_relevance_score
            for item in processing_items
        )
        selected_count = len(select_items(processing_items, intelligence_config))
        eligibility_label = f"{len(fresh)} fresh candidates"
        if reconsidered:
            eligibility_label += f" + {len(reconsidered)} reconsidered candidates"
        print(
            f"Intelligence eligibility: {eligibility_label}; "
            f"{eligible_count} meet minimum relevance "
            f"score {intelligence_config.min_relevance_score}; "
            f"{selected_count} selected (limit {intelligence_config.max_items_per_run})"
        )
        if not processing_items:
            print("Intelligence note: no fresh candidates were available for enrichment this run.")
        elif not eligible_count:
            if reconsidered:
                print("Intelligence note: new or reconsidered candidates existed, but none met the configured minimum relevance score.")
            else:
                print("Intelligence note: fresh candidates existed, but none met the configured minimum relevance score.")

        below_minimum = sorted(
            (
                item for item in processing_items
                if item.relevance_score < intelligence_config.min_relevance_score
            ),
            key=lambda item: (-item.relevance_score, item.title.casefold()),
        )
        if below_minimum:
            shown = below_minimum[:5]
            print(
                "Intelligence below-minimum candidates "
                f"(showing {len(shown)} of {len(below_minimum)}; capped at 5):"
            )
            for item in shown:
                print(f"  [{item.relevance_score}] {item.title} — {item.source}")
                for reason in item.score_reasons[:3]:
                    print(f"    - {reason}")
    # Push-triggered source diagnostics intentionally skip LLM enrichment. Still
    # expose the strongest fresh near-misses so scoring can be improved from evidence
    # rather than by blindly lowering the publication threshold.
    if not intelligence_config.enabled:
        below_publish = sorted(
            (item for item in processing_items if item.relevance_score < publish_score),
            key=lambda item: (-item.relevance_score, item.title.casefold()),
        )
        if below_publish:
            shown = below_publish[:5]
            print(
                "Relevance below-publish candidates "
                f"(showing {len(shown)} of {len(below_publish)}; capped at 5; "
                f"publish threshold {publish_score}):"
            )
            for item in shown:
                print(f"  [{item.relevance_score}] {item.title} — {item.source}")
                for reason in item.score_reasons[:3]:
                    print(f"    - {reason}")
    for item in relevant:
        print(
            f"[{item.relevance_score}] {item.title} — {item.source} "
            f"| entities: {', '.join(item.detected_entities) or 'none'} "
            f"| quality: {item.source_quality}"
        )
        for reason in item.score_reasons:
            print(f"  - {reason}")
    for event in result.intelligence_events:
        print("[intelligence preview]")
        print(format_intelligence_event(event))
        print()
    for item in buried_signals:
        print(
            f"[buried {item.buried_signal_score}] {item.title} — {item.source} "
            f"| correlation: {item.correlation_score} "
            f"| entities: {', '.join(item.detected_entities) or 'none'}"
        )
        for reason in item.buried_signal_reasons:
            print(f"  - {reason}")
    for failure in result.intelligence_failures:
        print(f"Intelligence failed: {failure}")
    partial_source_ids = {
        item.source_id for item in result.discovery_results
        if getattr(item, "status", "") == "partial"
    }
    _print_source_failures(result.failures, partial_source_ids)
    for report in result.reports:
        if report is not None:
            print(
                f"Source {report.source_name}: {report.status} ({report.item_count} items)"
                + (f"; HTTP {report.http_status}" if report.http_status else "")
                + (f"; {report.error}" if report.error else "")
            )
    for discovery_result in result.discovery_results:
        print(
            f"Discovery source {discovery_result.source_id}: "
            f"{discovery_result.status} ({len(discovery_result.candidates)} candidates)"
        )
        if discovery_result.source_id == "fdic-press-releases":
            pagination = discovery_result.pagination
            frontier = pagination.get("fdic_press_releases", {})
            print(
                "  FDIC frontier: "
                f"pages={pagination.get('fdic_pages_probed', [])} "
                f"boundary={frontier.get('boundary_id', 'unavailable')} "
                f"hint={frontier.get('deep_page_hint', 'unavailable')} "
                f"state={frontier.get('frontier_status', 'unavailable')}"
            )
        elif discovery_result.source_id == "citi-press-releases":
            unchanged = discovery_result.pagination.get("citi_sitemap_unchanged")
            digest_status = (
                "unchanged" if unchanged is True
                else "changed-or-first-seen" if unchanged is False
                else "unavailable"
            )
            print(f"  Citi sitemap digest: {digest_status}")
        health = result.health.get(discovery_result.source_id, {})
        if health:
            print(
                f"  Health: failures={health.get('consecutive_failures', 0)} "
                f"incomplete/empty={health.get('consecutive_empty', 0)}"
            )
    print_source_health_warnings(result)
    for note in result.healing_notes:
        print(f"Source healing: {note}" if not note.startswith("Source healing") else note)
    return relevant


def _short(text: object, limit: int = 90) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def _story_summary(event: object) -> str:
    return event.get("summary", "") if isinstance(event, dict) else getattr(event, "summary", "")


def _is_routine_without_xrp(event: object) -> bool:
    significance = getattr(event, "significance", "")
    if isinstance(significance, list):
        significance = " ".join(str(part) for part in significance)
    if not str(significance or "").lstrip().casefold().startswith("routine"):
        return False
    angle = " ".join(str(getattr(event, "xrp_angle", "") or "").split()).casefold()
    return not angle or angle.startswith("no direct")


def _build_story_matcher(history, story_events: dict | None, out):
    """Same-story matcher seeded with events posted in the last 48h; None if unavailable."""
    from intelligence.story_similarity import SAME_STORY_WINDOW, StoryMatcher
    try:
        if story_events is None:
            story_events = (JsonIntelligenceState().load() or {}).get("events", {})
        events = story_events.values() if isinstance(story_events, dict) else list(story_events or [])
        events = [event for event in events if isinstance(event, dict)]
        recent_ids = history.recent_event_ids(hours=SAME_STORY_WINDOW.total_seconds() / 3600)
    except Exception as exc:  # posting a repeat beats failing the whole publish
        out(f"::warning::Intelligence same-story check unavailable: {exc}")
        return None
    matcher = StoryMatcher(events)
    for event in events:
        if event.get("event_id") in recent_ids:
            matcher.add_posted(event)
    return matcher


def publish_intelligence_events(
    events: list,
    discord_settings,
    *,
    publish_enabled: bool,
    out=print,
    outbox_store=None,
    stale_after_days: int = 30,
    allowed_event_ids: set[str] | None = None,
    quarantine_store=None,
    story_events: dict | None = None,
) -> int:
    if not events and outbox_store is None:
        return 0
    if not publish_enabled:
        return 0
    if discord_settings.dry_run:
        out("Intelligence publish: dry run; nothing posted")
        return 0
    if not discord_settings.webhook_url:
        raise SystemExit("Intelligence publish refused: DISCORD_WEBHOOK_URL is not set")

    queue = outbox_store or JsonIntelligenceOutboxState()
    history = JsonIntelligenceDeliveryHistory()
    try:
        delivered_event_ids = history.load()
        queued_before = queue.load()
        if allowed_event_ids is not None:
            queued_before = [
                item for item in queued_before
                if item.event.event_id in allowed_event_ids
            ]
    except (IntelligenceDeliveryHistoryError, IntelligenceOutboxError) as exc:
        raise SystemExit(f"Intelligence publish refused: delivery state is unreadable: {exc}") from exc

    # A prior send can succeed even if removing the outbox entry fails. Reconcile
    # the durable delivery ledger before enqueueing newly generated events so a
    # replayed candidate cannot repost an already-delivered intelligence event.
    already_delivered_keys = {
        item.key for item in queued_before if item.event.event_id in delivered_event_ids
    }
    if already_delivered_keys:
        queue.remove(already_delivered_keys)
        out(f"Intelligence: removed {len(already_delivered_keys)} already-delivered event(s) from outbox")

    new_events = [
        event for event in events
        if event.event_id not in delivered_event_ids
        and (allowed_event_ids is None or event.event_id in allowed_event_ids)
    ]
    if new_events:
        queue.enqueue(new_events)
    pending = queue.load()
    if allowed_event_ids is not None:
        pending = [
            item for item in pending
            if item.event.event_id in allowed_event_ids
        ]
    if not pending:
        return 0

    # Suppress the same publisher headline even when discovery generated a new
    # event ID. Exact normalized-title fingerprints are deliberately conservative:
    # changed headlines remain eligible as legitimate follow-up developments.
    seen_signatures: set[str] = set()
    duplicate_keys: set[str] = set()
    unique_pending = []

    def _has_primary(queued) -> bool:
        return any(
            str(getattr(evidence, "source_quality", "")).casefold() == "primary"
            for evidence in getattr(queued.event, "evidence", []) or []
        )

    # Rewrites of one development by several outlets (e.g. five reports of one SEC
    # proposal) defeat exact fingerprints; compare against what posted in the last 48h.
    story_matcher = _build_story_matcher(history, story_events, out)
    same_story = 0

    # When two queued events are the same story, keep the official-source one.
    for item in sorted(pending, key=lambda queued: not _has_primary(queued)):
        signatures = event_signature_keys(item.event)
        if signatures and (
            history.has_duplicate_event(item.event)
            or bool(signatures & seen_signatures)
        ):
            duplicate_keys.add(item.key)
            continue
        if story_matcher is not None:
            hit = story_matcher.match(item.event)
            if hit is not None:
                duplicate_keys.add(item.key)
                same_story += 1
                out(f"Intelligence: same story as already-posted \"{_short(_story_summary(hit[0]))}\" "
                    f"(score {hit[1]:.2f}); not reposting \"{_short(item.event.summary)}\"")
                continue
            story_matcher.add_posted(item.event)
        unique_pending.append(item)
        seen_signatures.update(signatures)
    if duplicate_keys:
        queue.remove(duplicate_keys)
        out(
            f"Intelligence: suppressed {len(duplicate_keys)} duplicate event(s) "
            "by title/summary/story fingerprint within the 72-hour window"
        )
    pending = [item for item in pending if item.key not in duplicate_keys]

    # A "Routine" read with no XRP/Ripple angle is noise in the channel; drop it.
    routine_keys = {item.key for item in pending if _is_routine_without_xrp(item.event)}
    if routine_keys:
        queue.remove(routine_keys)
        out(f"Intelligence: skipped {len(routine_keys)} routine event(s) with no XRP/Ripple angle")
        pending = [item for item in pending if item.key not in routine_keys]
    if not pending:
        return 0

    print_intelligence_queue_health(pending, out=out)

    # The outbox may contain events generated during a long shadow-mode period.
    # When publication is explicitly enabled, discard only events whose newest
    # evidence is outside the configured freshness window. Unknown dates are held.
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=stale_after_days)
    stale_keys: set[str] = set()
    undated_keys: set[str] = set()
    future_dated_keys: set[str] = set()
    future_cutoff = now + timedelta(days=1)
    for item in pending:
        if not item.event.evidence:
            continue  # Existing evidence-URL validation below handles this case.
        evidence_dates = []
        for evidence in item.event.evidence:
            stamp = evidence.published_at
            if not isinstance(stamp, str) or not stamp.strip():
                continue
            try:
                parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                evidence_dates.append(parsed.astimezone(timezone.utc))
            except ValueError:
                continue
        if not evidence_dates:
            undated_keys.add(item.key)
        elif any(stamp > future_cutoff for stamp in evidence_dates):
            # A single implausibly future-dated citation makes the event unsafe to
            # publish, even if another citation has a plausible timestamp.
            future_dated_keys.add(item.key)
        elif max(evidence_dates) < cutoff:
            stale_keys.add(item.key)

    if stale_keys:
        stale_items = [item for item in pending if item.key in stale_keys]
        quarantine = quarantine_store or JsonIntelligenceQuarantineState()
        try:
            # Persist the full event and evidence before removing it from the active queue.
            # If quarantine storage fails, leave the outbox untouched and fail closed.
            quarantine.quarantine(
                stale_items,
                reason=f"latest evidence older than {stale_after_days} days",
                quarantined_at=now,
            )
        except IntelligenceQuarantineError as exc:
            raise SystemExit(
                "Intelligence publish refused: stale events could not be safely quarantined; "
                "active outbox was not changed"
            ) from exc
        queue.remove(stale_keys)
        out(
            f"Intelligence: quarantined {len(stale_keys)} stale event(s) with latest evidence "
            f"older than {stale_after_days} days; full records preserved for review"
        )
    if undated_keys:
        out(
            f"::warning::Intelligence: held {len(undated_keys)} queued event(s) "
            "because evidence timestamps are missing or invalid"
        )
    if future_dated_keys:
        out(
            f"::warning::Intelligence: held {len(future_dated_keys)} queued event(s) "
            "because at least one evidence timestamp is more than 24 hours in the future"
        )
    pending = [
        item for item in pending
        if item.key not in stale_keys | undated_keys | future_dated_keys
    ]
    if not pending:
        return 0

    invalid_pending = [
        item for item in pending
        if not any(evidence.url.strip() for evidence in item.event.evidence)
    ]
    generic_title_pending = [
        item for item in pending
        if has_only_generic_evidence_titles(item.event)
    ]
    if generic_title_pending:
        generic_keys = {item.key for item in generic_title_pending}
        quarantine = quarantine_store or JsonIntelligenceQuarantineState()
        try:
            # Preserve the complete malformed event for audit before removing it
            # from the active queue. If quarantine persistence fails, fail closed.
            quarantine.quarantine(
                generic_title_pending,
                reason="all evidence titles are empty or generic navigation text",
                quarantined_at=now,
            )
        except IntelligenceQuarantineError as exc:
            raise SystemExit(
                "Intelligence publish refused: generic-title events could not be safely "
                "quarantined; active outbox was not changed"
            ) from exc
        queue.remove(generic_keys)
        pending = [item for item in pending if item.key not in generic_keys]
        out(
            f"Intelligence: quarantined {len(generic_keys)} malformed event(s) with "
            "only empty or generic navigation titles; full records preserved for review"
        )
    url_valid_pending = [item for item in pending if item not in invalid_pending]
    publishable_pending = url_valid_pending
    if invalid_pending:
        for item in invalid_pending:
            out(
                f"::warning::Intelligence event held from publication for missing evidence URL: "
                f"{item.event.event_id}"
            )
        if not url_valid_pending:
            raise SystemExit(
                "Intelligence publish refused: every pending event lacks an evidence URL"
            )

    limit = max(1, int(getattr(discord_settings, "max_posts", 5)))
    # A malformed event must never be published, but it also must not poison the
    # entire queue and prevent independently valid events behind it from delivery.
    selected = publishable_pending[:limit]
    hook = DiscordWebhook(discord_settings.webhook_url)
    posted_keys: set[str] = set()
    posted_event_ids: set[str] = set()
    posted_events: list = []
    for item in selected:
        try:
            text = format_intelligence_event(item.event)
            if hasattr(hook, "send_embed"):
                topic = topic_for_event(item.event)
                hook.send_embed(f"**{topic.label}**\n{text}", topic.color)
            else:
                hook.send(text)
        except DiscordError as exc:
            out(f"::warning::Intelligence post failed for {item.event.event_id}: {exc}")
            continue
        posted_keys.add(item.key)
        posted_event_ids.add(item.event.event_id)
        posted_events.append(item.event)

    if posted_event_ids:
        # Record success before removing the outbox entry. If the outbox write
        # fails after this point, the next run can reconcile against this ledger.
        try:
            history.record_events(posted_events)
        except IntelligenceDeliveryHistoryError as exc:
            out(f"::error::Intelligence delivery history could not be saved: {exc}")
            raise SystemExit(
                "Intelligence publish stopped after Discord accepted a post but "
                "delivery history could not be persisted; outbox entries were retained"
            ) from exc
        queue.remove(posted_keys)
    out(f"Intelligence: posted {len(posted_event_ids)} of {len(selected)} queued events")
    return len(posted_event_ids)


def publish_one_intelligence_test_event(
    event_id: str,
    discord_settings,
    *,
    out=print,
    outbox_store=None,
    history_store=None,
) -> int:
    """Publish one explicitly selected queued intelligence event; never publish the normal feed."""
    if not discord_settings.dry_run:
        raise SystemExit(
            "Intelligence test refused: DISCORD_DRY_RUN must remain true for the normal feed"
        )
    if not isinstance(event_id, str) or not event_id.strip():
        raise SystemExit("Intelligence test refused: an exact queued event ID is required")
    if not discord_settings.webhook_url:
        raise SystemExit("Intelligence test refused: DISCORD_WEBHOOK_URL is not set")

    queue = outbox_store or JsonIntelligenceOutboxState()
    history = history_store or JsonIntelligenceDeliveryHistory()
    try:
        delivered_ids = history.load()
        queued = queue.load()
    except (IntelligenceDeliveryHistoryError, IntelligenceOutboxError) as exc:
        raise SystemExit(
            f"Intelligence test refused: delivery state is unreadable: {exc}"
        ) from exc

    matches = [item for item in queued if item.event.event_id == event_id]
    if len(matches) != 1:
        raise SystemExit(
            "Intelligence test refused: the exact event ID must match one queued event; "
            f"matches={len(matches)}"
        )
    if event_id in delivered_ids:
        raise SystemExit(
            "Intelligence test refused: this event is already in delivery history"
        )

    # Require at least one real HTTP(S) evidence URL with a valid, recent timestamp.
    # Unknown, stale, malformed, or future-dated evidence must not be used for a test post.
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=30)
    future_cutoff = now + timedelta(days=1)
    valid_evidence = []
    for evidence in matches[0].event.evidence:
        try:
            parsed_url = urlsplit(str(evidence.url or "").strip())
            if parsed_url.scheme not in {"http", "https"} or not parsed_url.hostname:
                continue
            stamp = evidence.published_at
            if not isinstance(stamp, str) or not stamp.strip():
                continue
            published_at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if published_at.tzinfo is None:
                published_at = published_at.replace(tzinfo=timezone.utc)
            published_at = published_at.astimezone(timezone.utc)
        except (TypeError, ValueError):
            continue
        if cutoff <= published_at <= future_cutoff:
            valid_evidence.append(evidence)
    if not valid_evidence:
        raise SystemExit(
            "Intelligence test refused: target needs at least one valid HTTP(S) evidence URL "
            "with a valid timestamp inside the 30-day freshness window"
        )

    # The overall feed settings stay dry-run. Only this explicitly selected
    # intelligence event receives a one-post, non-dry-run settings copy.
    test_settings = replace(discord_settings, dry_run=False, max_posts=1)
    posted = publish_intelligence_events(
        [],
        test_settings,
        publish_enabled=True,
        out=out,
        outbox_store=queue,
        stale_after_days=30,
        allowed_event_ids={event_id},
    )
    if posted != 1:
        raise SystemExit(
            "Intelligence test did not deliver exactly one event; inspect the run log. "
            "No other queued event was eligible for this test."
        )
    out(f"Intelligence one-event test completed: delivered_event_id={event_id}")
    return posted


def publish_feed(
    relevant,
    intelligence_events,
    discord_settings,
    outbox_store,
    intelligence_outbox_store=None,
) -> None:
    """Publish normal and intelligence items through durable delivery paths."""
    max_age_days = getattr(discord_settings, "max_age_days", DEFAULT_MAX_AGE_DAYS)
    if discord_settings.dry_run:
        relevant, future_relevant = split_future_dated(relevant)
        if future_relevant:
            print(
                f"Discord: {len(future_relevant)} relevant item(s) with publication dates "
                "more than 24 hours in the future would be skipped"
            )
        relevant, too_old = split_stale(relevant, max_age_days)
        if too_old:
            print(f"Discord: {len(too_old)} relevant item(s) older than {max_age_days} days "
                  "would be skipped")
        publish(relevant, discord_settings)
        return

    pending = outbox_store.load() if outbox_store is not None else relevant
    pending, future_pending = split_future_dated(pending)
    future_pending_keys = {
        item.key if hasattr(item, "key") else publication_key(item)
        for item in future_pending
    }
    if future_pending:
        if outbox_store is not None:
            outbox_store.remove(future_pending_keys)
            print(
                f"Discord: dropped {len(future_pending)} queued item(s) with publication dates "
                "more than 24 hours in the future"
            )
        else:
            print(
                f"Discord: skipped {len(future_pending)} item(s) with publication dates "
                "more than 24 hours in the future"
            )
    pending, stale_pending = split_stale(pending, max_age_days)
    queue_count_after_stale_filter = len(pending)
    already_delivered_count = 0
    delivery_history_count = 0
    if stale_pending:
        # Too old to be news. Drop them from the queue permanently instead of letting them
        # block or crowd out fresh items.
        if outbox_store is not None:
            outbox_store.remove({item.key if hasattr(item, "key") else publication_key(item)
                                 for item in stale_pending})
        print(f"Discord: dropped {len(stale_pending)} queued item(s) older than "
              f"{max_age_days} days")
    delivered_keys: set[str] = set()
    if outbox_store is not None:
        # A prior run may have successfully posted an item but failed to persist
        # the normal seen/outbox state afterward. Delivery history is the durable
        # evidence that prevents that recovery path from posting the same item again.
        delivery_history = JsonDeliveryHistory()
        delivered_items = delivery_history.load()
        delivery_history_count = len(delivered_items)
        delivered_keys = {item.key for item in delivered_items}
        delivered_urls = {
            item.url.strip().rstrip("/")
            for item in delivered_items
            if item.url.strip()
        }
        # Same headline posted in the last week (repeating official titles such as
        # "Notice of OFAC Sanctions Action" are separate documents over longer spans).
        title_window_start = datetime.now(timezone.utc) - timedelta(days=7)
        delivered_titles = {
            delivery_title_key(item.title, item.source)
            for item in delivered_items
            if delivery_title_key(item.title, item.source)
            and getattr(item, "posted_at", None) is not None
            and item.posted_at >= title_window_start
        }
        posted_keys = delivered_keys
        if posted_keys or delivered_urls:
            already_delivered = {
                item.key for item in pending
                if item.key in posted_keys
                or (getattr(item, "url", "").strip().rstrip("/") in delivered_urls)
                or delivery_title_key(getattr(item, "title", ""), getattr(item, "source", ""))
                in delivered_titles
            }
            if already_delivered:
                already_delivered_count = len(already_delivered)
                outbox_store.remove(already_delivered)
                pending = [item for item in pending if item.key not in already_delivered]
                print(
                    f"Discord: removed {len(already_delivered)} already-delivered "
                    "item(s) from the recovery outbox"
                )
        if not pending:
            # Do not reintroduce a just-reconciled item from this run's fresh
            # candidate list when the seen-state cache was the part that failed.
            fallback_candidates = [
                item for item in relevant
                if publication_key(item) not in delivered_keys
                and getattr(item, "url", "").strip().rstrip("/") not in delivered_urls
                and delivery_title_key(getattr(item, "title", ""), getattr(item, "source", ""))
                not in delivered_titles
            ]
            fallback_candidates, future_fallback = split_future_dated(fallback_candidates)
            unreported_future = [
                item for item in future_fallback
                if (item.key if hasattr(item, "key") else publication_key(item))
                not in future_pending_keys
            ]
            if unreported_future:
                print(
                    f"Discord: skipped {len(unreported_future)} future-dated fresh item(s) "
                    "instead of reintroducing them from the current run"
                )
            pending, _ = split_stale(fallback_candidates, max_age_days)
    if outbox_store is not None:
        print(
            "Discord delivery state: "
            f"queued_after_stale_filter={queue_count_after_stale_filter} "
            f"history_entries={delivery_history_count} "
            f"already_delivered_removed={already_delivered_count} "
            f"pending_after_reconciliation={len(pending)}"
        )
    report = publish(pending, discord_settings)
    if report is not None and report.posted_keys:
        try:
            JsonDeliveryHistory().record(
                pending,
                set(report.posted_keys),
            )
        except DeliveryHistoryError as exc:
            print(f"::error::Discord delivery history could not be saved: {exc}")
            raise SystemExit(
                "Discord delivery stopped after a successful post but delivery history "
                "could not be persisted; recovery outbox entries were retained"
            ) from exc
    if outbox_store is not None and report is not None and report.posted_keys:
        outbox_store.remove(set(report.posted_keys))
    if outbox_store is not None:
        remaining_count = len(outbox_store.load())
        posted_count = len(report.posted_keys) if report is not None else 0
        print(
            "Discord delivery result: "
            f"posted_this_run={posted_count} queue_remaining={remaining_count}"
        )

    intelligence_config = load_intelligence_config()
    publish_intelligence_events(
        intelligence_events,
        discord_settings,
        publish_enabled=intelligence_config.enabled and intelligence_config.publish_enabled,
        outbox_store=intelligence_outbox_store,
        # Same freshness rule as the news feed: an analysis of a story too old to post
        # as news is not posted as fresh intelligence either.
        stale_after_days=(min(getattr(intelligence_config, "stale_after_days", 30), max_age_days)
                          if max_age_days > 0 else getattr(intelligence_config, "stale_after_days", 30)),
    )


def widen_for_catch_up(settings, run_max_age_days):
    """Return settings whose age cutoff covers this run's catch-up window.

    DiscordSettings is frozen, so this returns a copy instead of assigning. Queued
    posts from an outage window must not be dropped as too old either.
    """
    current = getattr(settings, "max_age_days", DEFAULT_MAX_AGE_DAYS)
    if run_max_age_days and run_max_age_days > current:
        return replace(settings, max_age_days=run_max_age_days)
    return settings


def main() -> None:
    try:
        discord_settings = settings_from_env()
    except ValueError as exc:
        raise SystemExit(f"Discord configuration error: {exc}") from exc

    # Keep the top-level orchestration deliberately boring:
    # collect -> score/report -> publish. Each stage can now be tested/replaced independently.
    result, outbox_store, intelligence_outbox_store = collect_feed(discord_settings)
    relevant = score_feed(result)

    test_only = os.environ.get("INTELLIGENCE_TEST_ONLY", "").strip().lower() in {
        "1", "true", "yes", "on",
    }
    if test_only:
        if not discord_settings.dry_run:
            raise SystemExit(
                "Intelligence test refused: set dry_run=true so normal feed publishing stays disabled"
            )
        target_event_id = os.environ.get("INTELLIGENCE_TEST_EVENT_ID", "").strip()
        publish_one_intelligence_test_event(target_event_id, discord_settings)
        return

    discord_settings = widen_for_catch_up(discord_settings, getattr(result, "max_age_days", None))
    publish_feed(
        relevant,
        result.intelligence_events,
        discord_settings,
        outbox_store,
        intelligence_outbox_store,
    )


if __name__ == "__main__":
    main()
