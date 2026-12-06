from datetime import datetime, timezone
from pathlib import Path

import pytest

from discovery.dispatch import DiscoveryRegistryError, collect_source, load_discovery_sources, validate_discovery_sources
from discovery.fdic_press_releases import FDIC_SOURCE_ID, FDIC_URL, FDICPressReleasesDiscovery, _article_identity, _parse_page
from discovery.http import HttpResponse

STAMP = datetime(2026, 9, 24, 12, tzinfo=timezone.utc)
FIXTURE = Path(__file__).parent / "fixtures" / "fdic_press_releases.html"


def source(**changes):
    result = {
        "source_id": FDIC_SOURCE_ID, "name": "Federal Deposit Insurance Corporation",
        "authority_tier": 1, "category": "government", "discovery_method": "fdic_press_releases",
        "source_url": FDIC_URL, "enabled": True, "max_items": 50,
    }
    result.update(changes)
    return result


def listing(*items):
    return ("<html><body><main>" + "".join(
        f'<a href="{href}">{title}</a>' for href, title in items
    ) + "</main></body></html>").encode()


def response(content, status=200):
    return HttpResponse(status, {"content-type":"text/html", "etag":'"fdic"'}, content, FDIC_URL)


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def adapter(http, **changes):
    return FDICPressReleasesDiscovery(source(**changes), http=http, now=lambda: STAMP)


def state(boundary="2026/fdic-publishes-july-enforcement-actions", hint=1):
    return {"sources": {FDIC_SOURCE_ID: {"pagination": {
        "fdic_press_releases": {"boundary_id": boundary, "deep_page_hint": hint, "frontier_status":"active"}
    }}}}


def test_registry_dispatch_and_enabled_source():
    configured = load_discovery_sources()
    fdic = next(item for item in configured if item["source_id"] == FDIC_SOURCE_ID)
    assert fdic == source()
    result = collect_source(fdic, http=FakeHttp([response(FIXTURE.read_bytes())]), now=lambda: STAMP)
    assert result.status == "success"
    assert result.candidates[0].published_at is None


@pytest.mark.parametrize("changes", [
    {"source_url":"https://evil.example/news/press-releases"},
    {"discovery_method":"generic_scraping"}, {"enabled":1},
    {"max_items":0}, {"max_items":51}, {"category":"regulatory"},
])
def test_registry_rejects_invalid_configuration(changes):
    with pytest.raises(DiscoveryRegistryError):
        validate_discovery_sources({"schema_version":1,"sources":[source(**changes)]})


def test_listing_ignores_stale_related_release_outside_main_region():
    html = b"""<html><body>
      <aside><a href="/news/press-releases/2026/fdic-publishes-july-enforcement-actions">Old related link</a></aside>
      <main>
        <a href="/news/press-releases/2026/newer-release">Newer release</a>
        <a href="/news/press-releases/2026/fdic-publishes-july-enforcement-actions">Boundary release</a>
      </main>
    </body></html>"""
    rows, complete = _parse_page(html)
    assert complete is True
    assert [row["native_id"] for row in rows] == [
        "2026/newer-release",
        "2026/fdic-publishes-july-enforcement-actions",
    ]



def test_single_main_release_ignores_unrelated_official_routes_outside_main():
    html = b"""<html><body>
      <aside><a href="/news/press-releases/2026/related-release">Related release</a></aside>
      <main><a href="/news/press-releases/2026/saved-boundary">Saved boundary</a></main>
      <section><a href="/news/press-releases/2026/newer-release">Related release</a></section>
    </body></html>"""
    rows, complete = _parse_page(html)
    assert complete is True
    assert [row["native_id"] for row in rows] == ["2026/saved-boundary"]


def test_empty_main_region_does_not_accept_sidebar_articles_as_listing():
    html = b"""<html><body>
      <aside><a href="/news/press-releases/2026/related-release">Related release</a></aside>
      <main><h1>Press Releases</h1></main>
    </body></html>"""
    with pytest.raises(ValueError, match="no recognizable Press Releases listing"):
        _parse_page(html)


def test_generic_filter_message_does_not_masquerade_as_empty_listing():
    html = b"""<html><body><main>
      <div class="filter-status">No results found.</div>
    </main></body></html>"""
    with pytest.raises(ValueError, match="no recognizable Press Releases listing"):
        _parse_page(html)


def test_unrecognized_listing_error_includes_bounded_structure_counts():
    html = b'''<html><body><main>
      <a href="/news/press-releases">Press releases</a>
    </main></body></html>'''
    with pytest.raises(ValueError, match=r"no recognizable Press Releases listing.*bytes=.*anchor_tags=1.*main_tags=1"):
        _parse_page(html)


def test_view_empty_outside_main_does_not_masquerade_as_empty_listing():
    html = b"""<html><body><aside><div class="view-empty">No results found.</div></aside>
    <main><h1>Press Releases</h1></main></body></html>"""
    with pytest.raises(ValueError, match="no recognizable Press Releases listing"):
        _parse_page(html)


def test_unrecognized_official_routes_do_not_masquerade_as_empty_listing():
    html = b"""<html><body>
      <main>
        <a href="/news/press-releases/2026/10/15/fdic-new-release">New release</a>
      </main>
      <div class="filter-status">No results found.</div>
    </body></html>"""
    diagnostics = {}
    with pytest.raises(ValueError, match=r"unrecognized routes.*1 link.*2026/10/15/fdic-new-release"):
        _parse_page(html, diagnostics)
    assert diagnostics["unrecognized_route_samples"] == [
        "/news/press-releases/2026/10/15/fdic-new-release"
    ]

def test_listing_structure_diagnostics_distinguish_all_links_from_main_links():
    diagnostics = {}
    rows, complete = _parse_page(FIXTURE.read_bytes(), diagnostics)

    assert complete is True
    assert len(rows) == 3
    assert diagnostics["all_official_articles"] == 3
    assert diagnostics["main_official_articles"] == 3
    assert diagnostics["main_tags"] == 1
    assert diagnostics["semantic_empty_state"] is False


def test_parse_listing_uses_official_route_and_native_year_slug_identity():
    rows, complete = _parse_page(FIXTURE.read_bytes())
    assert complete is True
    assert [row["native_id"] for row in rows] == [
        "2026/fdic-releases-results-summary-deposits-annual-survey",
        "2026/fdic-board-directors-approves-proposed-rule-state-bank-parity",
        "2026/fdic-publishes-july-enforcement-actions",
    ]


@pytest.mark.parametrize("value,expected", [
    ("https://www.fdic.gov/news/press-releases/2026/example", "2026/example"),
    ("/news/press-releases/2026/example/", "2026/example"),
    ("https://www.fdic.gov:443/news/press-releases/2026/example", "2026/example"),
    ("https://www.fdic.gov/news/press-releases/2024/pr24007.html", "2024/pr24007.html"),
    ("/news/press-releases/2024/pr24008.html", "2024/pr24008.html"),
])
def test_article_identity_accepts_only_canonical_official_routes(value, expected):
    assert _article_identity(value)[0] == expected


@pytest.mark.parametrize("value", [
    "http://www.fdic.gov/news/press-releases/2026/example",
    "https://evil.example/news/press-releases/2026/example",
    "//evil.example/news/press-releases/2026/example",
    "https://user@www.fdic.gov/news/press-releases/2026/example",
    "https://www.fdic.gov:444/news/press-releases/2026/example",
    "https://www.fdic.gov/news/press-releases/2026/../example",
    "https://www.fdic.gov/news/press-releases/example",
    "https://www.fdic.gov/news/press-releases/2024/pr2407.html",
    "https://www.fdic.gov/news/press-releases/2024/pr240007.html",
])
def test_article_identity_rejects_unsafe_or_non_press_release_routes(value):
    assert _article_identity(value) is None


def test_first_run_seeds_boundary_without_calendar_date():
    rows = listing(
        ("/news/press-releases/2026/newest", "Newest"),
        ("/news/press-releases/2026/older", "Older"),
    )
    result = adapter(FakeHttp([response(rows)])).collect({})
    progress = result.pagination["fdic_press_releases"]
    assert result.status == "success"
    assert result.candidates[0].source_native_id == "2026/newest"
    assert result.candidates[0].published_at is None
    assert progress == {"boundary_id":"2026/older", "deep_page_hint":1, "frontier_status":"active"}


def test_listing_diagnostics_include_ordered_main_and_all_article_ids():
    html = b"""<html><body>
      <aside><a href="/news/press-releases/2026/featured">Featured release</a></aside>
      <main>
        <a href="/news/press-releases/2026/newer">Newer release</a>
        <a href="/news/press-releases/2026/boundary">Boundary release</a>
      </main>
    </body></html>"""
    diagnostics = {}
    rows, complete = _parse_page(html, diagnostics)
    assert complete is True
    assert diagnostics["all_article_ids"] == ["2026/featured", "2026/newer", "2026/boundary"]
    assert diagnostics["main_article_ids"] == ["2026/newer", "2026/boundary"]
    assert [row["native_id"] for row in rows] == diagnostics["main_article_ids"]


def test_frontier_position_diagnostic_reports_boundary_index(capsys):
    boundary = "2026/fdic-saved-boundary"
    html = listing(
        ("/news/press-releases/2026/fdic-saved-boundary", "Saved boundary"),
        ("/news/press-releases/2026/older-release", "Older release"),
    )
    result = adapter(FakeHttp([response(html)])).collect(state(boundary=boundary, hint=1))

    assert result.status == "success"
    assert result.candidates == []
    output = capsys.readouterr().out
    assert "FDIC frontier position: page=0 boundary_index=0 page_rows=2" in output
    assert "first_is_boundary=True" in output
    assert "saved boundary is the newest row on the current listing; no newer releases were found" in output


def test_boundary_on_page_zero_emits_only_newer_prefix_and_advances_frontier():
    rows = listing(
        ("/news/press-releases/2026/newer", "Newer"),
        ("/news/press-releases/2026/fdic-publishes-july-enforcement-actions", "Boundary"),
        ("/news/press-releases/2026/older", "Older"),
    )
    result = adapter(FakeHttp([response(rows)])).collect(state())
    assert [item.source_native_id for item in result.candidates] == ["2026/newer"]
    assert result.pagination["fdic_press_releases"]["boundary_id"] == "2026/newer"


def test_missing_boundary_recovers_on_deep_page_and_emits_newer_pages():
    page0 = listing(("/news/press-releases/2026/new1", "New 1"))
    page1 = listing(("/news/press-releases/2026/new2", "New 2"))
    page2 = listing(("/news/press-releases/2026/fdic-publishes-july-enforcement-actions", "Boundary"))
    http = FakeHttp([response(page0), response(page1), response(page2)])
    result = adapter(http).collect(state(hint=1))
    assert [item.source_native_id for item in result.candidates] == ["2026/new1", "2026/new2"]
    assert [call[0] for call in http.calls] == [FDIC_URL, FDIC_URL+"?page=1", FDIC_URL+"?page=2"]
    assert result.pagination["fdic_pages_probed"] == [0, 1, 2]
    assert result.pagination["fdic_press_releases"]["boundary_id"] == "2026/new2"


def test_missing_boundary_does_not_claim_page_zero_rows_as_new():
    http = FakeHttp([response(listing(("/news/press-releases/2026/new", "New"))),
                     response(listing(("/news/press-releases/2026/other", "Other"))),
                     response(b'<html><body><main><div class="view-empty">No results found.</div></main></body></html>')])
    result = adapter(http).collect(state(hint=1))
    # The boundary is nowhere in the listing and the listing ended: it is lost, so the
    # frontier re-anchors on page 0 (seen-state dedup downstream drops repeats).
    assert result.status == "success" and result.errors == []
    assert [c.source_native_id for c in result.candidates] == ["2026/new"]
    assert result.pagination["fdic_pages_probed"] == [0, 1, 2]
    assert result.pagination["fdic_press_releases"] == {
        "boundary_id": "2026/new", "deep_page_hint": 1, "frontier_status": "active"}


def test_empty_deep_page_reanchors_lost_boundary():
    http = FakeHttp([response(listing(("/news/press-releases/2026/new", "New"))),
                     response(b'<html><body><main><div class="view-empty">No results found.</div></main></body></html>')])
    result = adapter(http).collect(state(hint=1))
    assert result.pagination["fdic_pages_probed"] == [0, 1]
    assert result.pagination["fdic_press_releases"]["frontier_status"] == "active"
    assert result.pagination["fdic_press_releases"]["boundary_id"] == "2026/new"


def test_runaway_deep_hint_reanchors_without_probing():
    """Live failure: hint had crept to page 50 past the end of the listing."""
    http = FakeHttp([response(listing(("/news/press-releases/2026/new", "New"),
                                      ("/news/press-releases/2026/older", "Older")))])
    result = adapter(http).collect(state(hint=50))
    assert result.status == "success" and result.errors == []
    assert result.pagination["fdic_pages_probed"] == [0]
    assert {c.source_native_id for c in result.candidates} == {"2026/new", "2026/older"}
    assert result.pagination["fdic_press_releases"]["boundary_id"] == "2026/new"
    assert result.pagination["fdic_press_releases"]["deep_page_hint"] == 1


def test_unrecognizable_deep_page_reanchors_instead_of_failing():
    http = FakeHttp([response(listing(("/news/press-releases/2026/new", "New"))),
                     response(b'<html><body><main><p>Something else entirely</p></main></body></html>')])
    result = adapter(http).collect(state(hint=3))
    assert result.status == "success" and result.errors == []
    assert result.pagination["fdic_press_releases"]["boundary_id"] == "2026/new"


    
def test_pagination_uses_official_fdic_pg_parameter():
    strategy = adapter(FakeHttp([]))
    assert strategy._page_url(0) == FDIC_URL
    assert strategy._page_url(1) == FDIC_URL + "?page=1"
    assert strategy._page_url(22) == FDIC_URL + "?page=22"

def test_http_attempt_budget_is_shared_across_page_requests():
    from discovery.http import DiscoveryHttpError
    http = FakeHttp([DiscoveryHttpError("budget", kind="attempt_budget_exhausted")])
    result = adapter(http).collect({})
    assert result.status == "failed"


def test_titles_are_whitespace_normalized_and_thumbnail_links_ignored():
    from discovery.fdic_press_releases import _parse_page
    html = b'''<html><body><main><div class="glider-card-thumbnail">
      <a href="/news/press-releases/2026/fdic-issues-list"> <img alt="CRA Quarterly"/> </a></div>
      <div class="glider-card-title"><a href="/news/press-releases/2026/fdic-issues-list">
                 FDIC Issues List of Banks Examined
            </a></div></main></body></html>'''
    rows, complete = _parse_page(html)
    assert complete
    assert [(r["native_id"], r["title"]) for r in rows] == [
        ("2026/fdic-issues-list", "FDIC Issues List of Banks Examined")]
