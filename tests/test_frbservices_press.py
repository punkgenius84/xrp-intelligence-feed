from datetime import datetime, timezone

import pytest

from discovery.dispatch import load_discovery_sources
from discovery.frbservices_press import (FRBServicesPressDiscovery, LAST_FETCH_KEY,
                                         parse_frbservices_listing)

# Shape of https://www.frbservices.org/news/press-releases/ as served on 2026-12-09.
LISTING = """
<h1 class="wp-block-post-title">Press Releases</h1>
<details id="2026" class="wp-block-details"><summary>2026</summary>
<p class="wp-block-paragraph"><a href="https://www.frbservices.org/news/press-releases/fednow-enables-cross-border-capabilities/">FedNow<sup>&reg;</sup> Service enables cross border transaction capabilities</a></p>
<p class="wp-block-paragraph"><small>December </small>4</p>
<p class="wp-block-paragraph"><a href="https://www.federalreserve.gov/newsevents/pressreleases/other20261112a.htm">Federal Reserve Board announces pricing</a></p>
<p class="wp-block-paragraph"><small>November </small>12</p>
<p class="wp-block-paragraph"><a href="https://www.frbservices.org/news/press-releases/fednow-1-million-limit/">FedNow&reg; Service launches new risk mitigation features and $1 million transaction limit</a></p>
<p class="wp-block-paragraph"><small>October </small>1</p>
</details>
<details id="2025" class="wp-block-details"><summary>2025</summary>
<p class="wp-block-paragraph"><a href="https://www.frbservices.org/news/press-releases/old-one/">Old release</a></p>
<p class="wp-block-paragraph"><small>December </small>8</p>
</details>
"""


def _source():
    return {row["source_id"]: row for row in load_discovery_sources()}["frbservices-press-releases"]


def test_parses_frbservices_releases_only_within_lookback():
    rows = parse_frbservices_listing(LISTING, cutoff=datetime(2026, 11, 25, tzinfo=timezone.utc))
    assert [(r["title"], r["published"].date().isoformat()) for r in rows] == [
        ("FedNow® Service enables cross border transaction capabilities", "2026-12-04")]
    assert rows[0]["url"] == "https://www.frbservices.org/news/press-releases/fednow-enables-cross-border-capabilities/"
    wider = parse_frbservices_listing(LISTING, cutoff=datetime(2026, 9, 1, tzinfo=timezone.utc))
    assert [r["slug"] for r in wider] == ["fednow-enables-cross-border-capabilities", "fednow-1-million-limit"]


def test_layout_change_is_reported_not_silently_empty():
    with pytest.raises(ValueError):
        parse_frbservices_listing("<html><body>redesigned</body></html>",
                                  cutoff=datetime(2026, 11, 1, tzinfo=timezone.utc))


class _Response:
    status_code = 200
    encoding = "utf-8"

    def __init__(self, body):
        self.body = body.encode()

    def iter_content(self, size):
        yield self.body


class _Session:
    def __init__(self):
        self.calls = 0

    def get(self, url, **kwargs):
        self.calls += 1
        return _Response(LISTING)


def test_collect_emits_candidates_and_throttles_to_hourly():
    now = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
    session = _Session()
    adapter = FRBServicesPressDiscovery(_source(), session=session, now=lambda: now)
    result = adapter.collect({})
    assert result.status == "success"
    (candidate,) = result.candidates
    assert candidate.published_at == datetime(2026, 12, 4, tzinfo=timezone.utc)
    assert candidate.authority_tier == 1 and "FedNow" in candidate.title
    assert result.pagination == {LAST_FETCH_KEY: now.isoformat()}

    state = {"sources": {"frbservices-press-releases": {"pagination": result.pagination}}}
    again = FRBServicesPressDiscovery(_source(), session=session,
                                      now=lambda: datetime(2026, 12, 9, 15, 30, tzinfo=timezone.utc)).collect(state)
    assert again.status == "not_modified" and session.calls == 1
