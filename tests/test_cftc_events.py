from datetime import datetime, timezone
from pathlib import Path

import pytest

from discovery.cftc_events import (CFTC_EVENTS_SOURCE_ID, CFTCEventsDiscovery,
                                   parse_cftc_events, validate_cftc_events_source)
from discovery.dispatch import create_strategy, load_discovery_sources
from discovery.http import DiscoveryHttpError, HttpResponse

FIXTURE = (Path(__file__).parent / "fixtures" / "cftc_events.html").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 14, 18, tzinfo=timezone.utc)


def source(**overrides):
    value = {
        "source_id": CFTC_EVENTS_SOURCE_ID,
        "name": "U.S. Commodity Futures Trading Commission",
        "authority_tier": 1,
        "category": "regulatory",
        "discovery_method": "cftc_events_html",
        "source_url": "https://www.cftc.gov/PressRoom/Events",
        "enabled": True,
        "lookback_days": 30,
        "max_items": 20,
    }
    value.update(overrides)
    return value


class FakeHttp:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def page(body=FIXTURE):
    return HttpResponse(200, {"content-type": "text/html; charset=utf-8"},
                        body.encode("utf-8"), "https://www.cftc.gov/PressRoom/Events")


def test_events_page_is_configured_and_dispatched():
    configured = next(s for s in load_discovery_sources() if s["source_id"] == CFTC_EVENTS_SOURCE_ID)
    assert configured["enabled"] is True
    assert isinstance(create_strategy(configured), CFTCEventsDiscovery)


def test_validator_is_strict():
    with pytest.raises(ValueError):
        validate_cftc_events_source(source(source_url="https://www.cftc.gov/Other"))
    with pytest.raises(ValueError):
        validate_cftc_events_source({**source(), "extra": 1})


def test_parser_reads_rows_official_links_only_and_dates():
    events = parse_cftc_events(FIXTURE)
    slugs = [event["slug"] for event in events]
    assert slugs == ["opaeventroundtable121526", "opaeventiac102826",
                     "opaeventcftcksu10222326", "opaeventiac082026"]
    first = events[0]
    assert first["title"] == "CFTC to Host a Roundtable on 24/7 Trading"
    assert first["url"] == "https://www.cftc.gov/PressRoom/Events/opaeventroundtable121526"
    assert first["event_date"] == datetime(2026, 12, 15, tzinfo=timezone.utc)
    assert "tokenization" in first["description"]
    assert events[1]["title"].startswith("CFTC's Innovation Task Force")


def test_parser_falls_back_to_anchor_order_without_a_table():
    body = ("<div>12/15/2026</div><div><a href='/PressRoom/Events/opaeventroundtable121526'>"
            "CFTC to Host a Roundtable on 24/7 Trading</a></div>"
            "<div>10/28/2026</div><a href='/PressRoom/Events/opaeventiac102826'>Frontier Forum</a>")
    events = parse_cftc_events(body)
    assert [e["event_date"].day for e in events] == [15, 28]


def test_upcoming_event_is_dated_when_seen_and_old_events_drop():
    result = CFTCEventsDiscovery(source(), http=FakeHttp(page()), now=lambda: NOW).collect()
    assert result.status == "success"
    by_slug = {c.source_native_id: c for c in result.candidates}
    upcoming = by_slug["opaeventroundtable121526"]
    assert upcoming.published_at == NOW
    assert upcoming.summary.startswith("CFTC event on December 15, 2026.")
    assert upcoming.source_native_metadata["event_date"] == "2026-12-15"
    assert upcoming.candidate_id == "cftc-events:opaeventroundtable121526"
    # Older than the 30-day lookback.
    assert "opaeventiac082026" not in by_slug
    assert "opaeventiac102826" not in by_slug


def test_http_failure_is_reported_not_raised():
    error = DiscoveryHttpError("blocked", kind="http_error", status_code=403)
    result = CFTCEventsDiscovery(source(), http=FakeHttp(error), now=lambda: NOW).collect()
    assert result.status == "failed"
    assert result.errors == ["CFTC events: http_error (HTTP 403)"]


def test_page_with_no_events_is_empty():
    result = CFTCEventsDiscovery(source(), http=FakeHttp(page("<html></html>")),
                                 now=lambda: NOW).collect()
    assert result.status == "empty"
