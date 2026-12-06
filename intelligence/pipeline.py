from __future__ import annotations

import os

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re
import time

from models import NewsItem

from .configuration import IntelligenceRuntimeConfig
from .evidence import build_evidence_bundle, evidence_from_item
from .event_clustering import EventCluster, cluster_related_items
from .events import IntelligenceEvent, event_from_analysis
from .llm.base import LLMError, LLMProvider
from .llm.enrichment import analyze_cluster, analyze_item
from .article_text import attach_article_text
from .historical_context import _context_alias_weight, load_historical_context
from .storylines import record_storyline_event, storyline_fits
from .forecasts import (EXPIRY_DAYS, apply_resolutions, expire_forecasts, open_forecast_context,
                        record_forecasts, resolution_lines)


def event_id_for(item: NewsItem) -> str:
    identity = item.candidate_id or item.fingerprint
    return "evt-" + sha256(identity.encode("utf-8")).hexdigest()[:24]


def _selection_specificity(item: NewsItem) -> int:
    """Use subject specificity only to break equal-score selection ties."""
    categories = set(getattr(item, "relevance_categories", []) or [])
    if categories & {
        "direct_xrp_xrpl", "direct_ripple", "rlusd_stablecoin",
        "ripple_payments_network", "direct_ripple_institutional_action",
    }:
        return 0
    if categories & {
        "xrp_protocol_development", "xrp_ledger_tokenization_development",
        "institutional_digital_asset_payment", "institutional_tokenization_action",
        "regulatory_tokenization_action", "government_tokenization_action",
        "government_digital_asset_action", "legislative_digital_asset_action",
    }:
        return 1
    return 2


def _published_timestamp(item: NewsItem) -> float:
    value = item.published_at or item.collected_at
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _item_time(item: NewsItem) -> datetime | None:
    value = getattr(item, "published_at", None) or getattr(item, "collected_at", None)
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def history_tie(item: NewsItem, forecast_state: dict | None = None) -> str:
    """Why an old item still deserves analysis, or "" if it has no tie to stored history.

    Ties: it could settle an open forecast call, or it names a specific subject from the
    curated historical record (generic aliases such as "XRP" or "Ripple" do not count).
    """
    text = f"{getattr(item, 'title', '')}\n{getattr(item, 'summary', '')[:2000]}"
    if forecast_state is not None and open_forecast_context(forecast_state, text)[1]:
        return "open forecast"
    for record in load_historical_context():
        for alias in record.get("aliases", []):
            if _context_alias_weight(alias) >= 2 and re.search(
                r"(?<!\w)" + re.escape(alias.strip()) + r"(?!\w)", text, flags=re.IGNORECASE
            ):
                return f"history: {alias}"
    return ""


def skip_stale_without_history(
    items: list[NewsItem], max_age_days: int, forecast_state: dict | None = None,
    *, now: datetime | None = None,
) -> tuple[list[NewsItem], list[NewsItem]]:
    """Drop items too old to post unless they tie into stored history (max_age_days=0 disables)."""
    if max_age_days <= 0:
        return list(items), []
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=max_age_days)
    kept: list[NewsItem] = []
    skipped: list[NewsItem] = []
    for item in items:
        stamp = _item_time(item)
        if stamp is None or stamp >= cutoff:
            kept.append(item)
            continue
        tie = history_tie(item, forecast_state)
        if tie:
            print(f"Intelligence: keeping {max_age_days}+ day-old item for history ({tie}): {item.title[:120]}")
            kept.append(item)
        else:
            skipped.append(item)
    return kept, skipped


def select_items(
    items: list[NewsItem],
    config: IntelligenceRuntimeConfig,
) -> list[NewsItem]:
    eligible = [
        item
        for item in items
        if item.relevance_score >= config.min_relevance_score
    ]
    eligible.sort(
        key=lambda item: (
            -item.relevance_score,
            _selection_specificity(item),
            -_published_timestamp(item),
            getattr(item, "title", "").casefold(),
        )
    )
    return eligible[:config.max_items_per_run]


def restore_failed_items_for_retry(
    items: list[NewsItem],
    events: list[IntelligenceEvent],
    failures: list[str],
    seen: set[str],
    config: IntelligenceRuntimeConfig,
) -> list[str]:
    """Keep failed high-relevance enrichment candidates eligible for a later run.

    Deduplication adds candidates to the in-memory seen set before enrichment. If
    enrichment fails and that set is persisted unchanged, a transient model timeout
    permanently hides the candidate from future enrichment. Successful event member
    IDs remain seen; selected candidates with no successful event are released.
    """
    if not failures:
        return []

    successful_member_ids = {
        member_id
        for event in events
        for member_id in getattr(event, "member_ids", [])
    }
    # Single-item events may not populate member_ids; their stable event ID is based
    # on the same candidate identity, so account for that representation too.
    successful_member_ids.update(
        item.candidate_id or item.fingerprint
        for item in items
        if any(event.event_id == event_id_for(item) for event in events)
    )

    retry_ids: list[str] = []
    for item in select_items(items, config):
        identity = item.candidate_id or item.fingerprint
        if identity in successful_member_ids:
            continue
        seen.discard(item.fingerprint)
        seen.discard(item.event_fingerprint)
        retry_ids.append(identity)
    return retry_ids


def enrich_items(
    items: list[NewsItem],
    provider: LLMProvider,
    config: IntelligenceRuntimeConfig,
    historical_events: dict | None = None,
    historical_theses: dict | None = None,
) -> tuple[list[IntelligenceEvent], list[str]]:
    events: list[IntelligenceEvent] = []
    failures: list[str] = []
    for item in select_items(items, config):
        try:
            analysis = analyze_item(item, provider, historical_events, historical_theses)
            events.append(
                event_from_analysis(
                    event_id_for(item),
                    analysis,
                    [evidence_from_item(item)],
                )
            )
        except LLMError as exc:
            failures.append(f"{item.candidate_id or item.fingerprint}: {exc}")
    return events, failures


def cluster_event_id(cluster: EventCluster) -> str:
    if len(cluster.members) == 1:
        return event_id_for(cluster.members[0])
    identities = sorted(
        item.candidate_id or item.fingerprint
        for item in cluster.members
    )
    raw = "|".join(identities)
    return "evt-cluster-" + sha256(raw.encode("utf-8")).hexdigest()[:24]


def enrich_clusters(
    items: list[NewsItem],
    provider: LLMProvider,
    config: IntelligenceRuntimeConfig,
    historical_events: dict | None = None,
    historical_theses: dict | None = None,
    storylines: dict | None = None,
    forecast_state: dict | None = None,
    max_age_days: int = 0,
) -> tuple[list[IntelligenceEvent], list[str]]:
    events: list[IntelligenceEvent] = []
    failures: list[str] = []
    if forecast_state is not None:
        expired = expire_forecasts(forecast_state)
        if expired:
            print(f"Forecasts: {expired} open call(s) expired unresolved after {EXPIRY_DAYS} days")
    items, skipped_stale = skip_stale_without_history(items, max_age_days, forecast_state)
    if skipped_stale:
        print(f"Intelligence: skipped {len(skipped_stale)} item(s) older than {max_age_days} days "
              "with no tie to stored history or open forecasts (too old to post; saves AI quota)")
        for item in skipped_stale[:5]:
            print(f"  skipped stale: [{item.relevance_score}] {item.title[:140]} — {item.source}")
    selected = select_items(items, config)
    near_misses = sorted(
        (item for item in items if item.relevance_score < config.min_relevance_score),
        key=lambda item: (
            -item.relevance_score,
            -_published_timestamp(item),
            getattr(item, "title", "").casefold(),
        ),
    )[:10]

    clusters = cluster_related_items(selected)
    if os.environ.get("ARTICLE_TEXT", "").strip().lower() in {"1", "true", "yes", "on"}:
        # Give the analyst the article, not just the headline (enabled in the workflow).
        attach_article_text(selected)
    print(
        "Intelligence enrichment: "
        f"selected_items={len(selected)} clusters={len(clusters)} "
        f"provider_timeout_seconds={config.timeout_seconds} candidate_items={len(items)}"
    )
    if near_misses:
        print(
            "Intelligence relevance near-misses: "
            f"threshold={config.min_relevance_score} showing={len(near_misses)} "
            f"of={sum(item.relevance_score < config.min_relevance_score for item in items)}"
        )
        for item in near_misses:
            print(
                f"  near_miss score={item.relevance_score} "
                f"source={item.source!r} source_id={item.source_id!r} "
                f"categories={','.join(item.relevance_categories) or 'none'} "
                f"title={item.title[:300]!r}"
            )
            if item.summary:
                print(f"    source_summary_excerpt={' '.join(item.summary.split())[:420]!r}")
            for reason in item.score_reasons[:4]:
                print(f"    score_reason={reason}")

    for rank, item in enumerate(selected, start=1):
        print(
            f"Intelligence selected candidate: rank={rank}/{len(selected)} "
            f"score={item.relevance_score} source={item.source!r} "
            f"source_id={item.source_id!r} "
            f"categories={','.join(item.relevance_categories) or 'none'} "
            f"title={item.title[:300]!r}"
        )
        print(f"  source_url={item.url[:500]!r}")
        if item.summary:
            print(f"  source_summary_excerpt={' '.join(item.summary.split())[:420]!r}")
        for reason in item.score_reasons[:6]:
            print(f"  score_reason={reason}")

    # Hard cap on analysis time so a run never backs up behind the 15-minute timer.
    # Unanalyzed items stay eligible and are picked up by the next run.
    budget = float(os.environ.get("INTELLIGENCE_TIME_BUDGET_SECONDS", "0") or 0)
    loop_started = time.monotonic()
    for index, cluster in enumerate(clusters, start=1):
        if budget and time.monotonic() - loop_started > budget:
            deferred = len(clusters) - index + 1
            print(f"Intelligence time budget: {budget:.0f}s used; deferring {deferred} cluster(s) to the next run")
            failures.extend(f"{c.cluster_id}: deferred by time budget" for c in clusters[index - 1:])
            break
        started = time.monotonic()
        identity = cluster.cluster_id
        member_titles = " | ".join(item.title[:180] for item in cluster.members)
        print(
            f"Intelligence cluster start: {index}/{len(clusters)} "
            f"id={identity} members={len(cluster.members)} titles={member_titles[:520]!r}"
        )
        try:
            forecast_context, offered = open_forecast_context(
                forecast_state,
                " ".join(f"{m.title} {m.summary[:2000]}" for m in cluster.members),
            )
            if len(cluster.members) == 1:
                analysis = analyze_item(
                    cluster.members[0], provider, historical_events, historical_theses,
                    storylines=storylines, extra_context=forecast_context,
                )
            else:
                analysis = analyze_cluster(
                    cluster, provider, historical_events, historical_theses, storylines=storylines,
                    extra_context=forecast_context,
                )
            member_ids = [
                item.candidate_id or item.fingerprint
                for item in cluster.members
            ]
            supersedes = (
                [event_id_for(item) for item in cluster.members]
                if len(cluster.members) > 1
                else []
            )
            event = event_from_analysis(
                cluster_event_id(cluster),
                analysis,
                build_evidence_bundle(list(cluster.members)),
            )
            event.member_ids = member_ids
            event.supersedes = supersedes
            if storylines is not None and event.storyline and not storyline_fits(
                storylines, event.storyline,
                " ".join([event.summary, event.significance, *(c.text for c in event.claims)]),
            ):
                print(f"Storyline: rejected {event.storyline!r} for {event.event_id}: no shared distinctive word")
                event.storyline = ""
            if storylines is not None and event.storyline:
                published = max(
                    (evidence.published_at for evidence in event.evidence if evidence.published_at),
                    default="",
                ) or datetime.now(timezone.utc).isoformat()
                event.storyline_recap = record_storyline_event(
                    storylines, event.storyline, event_id=event.event_id, summary=event.summary,
                    date=published, url=event.evidence[0].url if event.evidence else "",
                )
                print(f"Storyline: {event.storyline!r} {event.storyline_recap or '(new storyline)'}")
            if forecast_state is not None:
                applied = apply_resolutions(forecast_state, analysis.resolves, offered=offered,
                                            event_id=event.event_id)
                event.forecast_resolutions = resolution_lines(applied)
                for line in event.forecast_resolutions:
                    print(f"Forecasts: {line}")
                if event.next_moves:
                    record_forecasts(forecast_state, event_id=event.event_id, moves=event.next_moves,
                                     entities=event.entities)
            events.append(event)
            print(
                f"Intelligence cluster complete: {index}/{len(clusters)} "
                f"id={identity} status=success elapsed_ms={round((time.monotonic() - started) * 1000)}"
            )
            claim_audit = [
                {
                    "text": " ".join(claim.text.split())[:280],
                    "certainty": claim.certainty,
                    "evidence": list(claim.evidence),
                }
                for claim in analysis.claims[:5]
            ]
            print(
                f"Intelligence accepted analysis: id={identity} "
                f"event_type={analysis.event_type!r} "
                f"summary={analysis.event_summary[:240]!r} "
                f"claims={json.dumps(claim_audit, ensure_ascii=False)[:1600]}"
            )
        except LLMError as exc:
            failures.append(f"{identity}: {exc}")
            print(
                f"Intelligence cluster complete: {index}/{len(clusters)} "
                f"id={identity} status=rejected elapsed_ms={round((time.monotonic() - started) * 1000)} "
                f"reason={exc}"
            )
    return events, failures
