"""Automatic source healing for official discovery sources that keep failing.

Some official sites refuse GitHub's runners outright (FDIC, BNY and Bank Negara
Malaysia answer HTTP 403 to every request from them). The bot does not disguise
itself to get past a site that blocks it. Instead, for each source failing a day or
longer, this module:

1. Covers it: finds a configured Google News search restricted to the same official
   site ("covered by fdic-google-news-fallback"). When none exists, it adds one for
   this run automatically (``<source_id>-auto-fallback``), so the site's crypto,
   stablecoin and Ripple news still arrives while the official page is down.
2. Backs off: a source blocked with HTTP 401/403 that is covered is retried every
   ``RECHECK_HOURS`` instead of every run, so a blocked site isn't hit 48 times a day.
3. Recovers by itself: the periodic retry goes through the normal adapter, and the
   first success puts the source back on every run (its health resets) and is
   reported once as recovered.
4. Reports: one "Source healing" line per source in the run log instead of a
   repeating ::warning::. A failing source with no possible cover still warns.

Nothing here writes new state files; it reads the existing per-source health record.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlsplit

FAILING_AFTER = timedelta(hours=24)
RECHECK_HOURS = 6
GOOGLE_METHOD = "google_news_official_rss"
# Readings of a ledger or a software repository, and a search that has no site of its own:
# no news search can stand in for them.
NO_NEWS_FALLBACK = frozenset({"xrpl_network_rpc", "xrpl_supply_rpc", "xrpl_releases_atom",
                              "google_news_fund_access"})
_BLOCK_MARKERS = ("HTTP 403", "HTTP 401")
_AUTO_TERMS = ('crypto OR cryptocurrency OR "digital asset" OR "digital assets" OR stablecoin '
               'OR stablecoins OR tokenization OR tokenisation OR blockchain OR Ripple OR XRP')


@dataclass(slots=True)
class HealingPlan:
    sources: list[dict[str, Any]] = field(default_factory=list)  # what to run this run
    skipped: dict[str, str] = field(default_factory=dict)        # source_id -> note
    covered: dict[str, str] = field(default_factory=dict)        # source_id -> cover id
    auto_fallbacks: dict[str, str] = field(default_factory=dict)  # source_id -> auto id
    failing_before: dict[str, float] = field(default_factory=dict)  # source_id -> hours failing
    notes: list[str] = field(default_factory=list)


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def site_host(source: dict[str, Any]) -> str:
    host = (urlsplit(str(source.get("source_url") or source.get("url") or "")).hostname or "")
    return host.casefold().removeprefix("www.")


def _health(state: dict[str, Any] | None, source_id: str) -> dict[str, Any]:
    if not isinstance(state, dict):
        return {}
    record = state.get("sources", {}).get(source_id, {})
    health = record.get("health", {}) if isinstance(record, dict) else {}
    return health if isinstance(health, dict) else {}


def auto_fallback_source(source: dict[str, Any]) -> dict[str, Any] | None:
    host = site_host(source)
    if (not host or "." not in host or source.get("discovery_method") == GOOGLE_METHOD
            or source.get("discovery_method") in NO_NEWS_FALLBACK):
        return None
    query = f"site:{host} ({_AUTO_TERMS}) when:30d"
    url = ("https://news.google.com/rss/search?q=" + quote(query, safe="")
           + "&hl=en-US&gl=US&ceid=US%3Aen")
    tier = source.get("authority_tier")
    return {
        "source_id": f"{source['source_id']}-auto-fallback",
        "name": f"{source.get('name', host)} (automatic Google News fallback while {host} is failing)",
        "authority_tier": tier if tier in (1, 2) else 2,
        "category": source.get("category", "discovery"),
        "discovery_method": GOOGLE_METHOD,
        "source_url": url,
        "enabled": True,
        "lookback_days": 30,
        "max_items": 50,
        "publisher_host": host,
        "publisher_name": str(source.get("name") or host),
    }


def plan_healing(sources: list[dict[str, Any]], state: dict[str, Any] | None,
                 *, now: datetime | None = None) -> HealingPlan:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    plan = HealingPlan()
    covers: dict[str, list[str]] = {}
    for source in sources:
        if source.get("discovery_method") == GOOGLE_METHOD and source.get("enabled", True):
            host = str(source.get("publisher_host", "")).casefold().removeprefix("www.")
            covers.setdefault(host, []).append(source["source_id"])

    run: list[dict[str, Any]] = []
    extra: list[dict[str, Any]] = []
    for source in sources:
        source_id = source.get("source_id", "")
        health = _health(state, source_id)
        started = _parse(health.get("status_started_at"))
        failing = (
            source.get("discovery_method") != GOOGLE_METHOD
            and source.get("enabled", True)
            and health.get("last_status") == "failed"
            and started is not None
            and current - started >= FAILING_AFTER
        )
        if not failing:
            run.append(source)
            continue
        hours = (current - started).total_seconds() / 3600
        plan.failing_before[source_id] = hours
        host = site_host(source)
        cover_ids = covers.get(host, [])
        if cover_ids:
            cover = cover_ids[0]
        else:
            auto = auto_fallback_source(source)
            cover = auto["source_id"] if auto else ""
            if auto:
                extra.append(auto)
                plan.auto_fallbacks[source_id] = cover
        if cover:
            plan.covered[source_id] = cover
        error = str(health.get("last_error", ""))
        blocked = any(marker in error for marker in _BLOCK_MARKERS)
        last_attempt = _parse(health.get("last_attempt"))
        if (blocked and cover and last_attempt is not None
                and current - last_attempt < timedelta(hours=RECHECK_HOURS)):
            next_check = last_attempt + timedelta(hours=RECHECK_HOURS)
            note = (f"{source_id} this run: blocked by {host} ({error[:80]}) for {hours:.0f}h; "
                    f"covered by {cover}; official page rechecked after "
                    f"{next_check.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC")
            plan.skipped[source_id] = note
            plan.notes.append(f"Source healing: skipping {note}")
            note = note.replace(" this run: ", ": ", 1)
            continue
        run.append(source)
        if cover:
            plan.notes.append(f"Source healing: rechecking {source_id} (failing {hours:.0f}h); "
                              f"covered by {cover}")
    plan.sources = run + extra
    return plan


def recovery_notes(plan: HealingPlan, results: list) -> list[str]:
    """Report sources that were failing before this run and succeeded in it."""
    notes = []
    for result in results:
        hours = plan.failing_before.get(result.source_id)
        if hours is not None and result.status in {"success", "not_modified", "empty"}:
            notes.append(f"Source healing: {result.source_id} recovered after {hours:.0f}h "
                         f"(status={result.status}); back on every run")
    return notes
