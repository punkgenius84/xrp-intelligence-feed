from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from discovery.cftc_product_filings import (
    CFTC_PRODUCTS_URL, CFTCProductFilingsDiscovery, filing_title, names_xrp,
    organization_url, parse_cftc_product_filings, validate_cftc_products_source,
)
from discovery.dispatch import create_strategy
from discovery.http import DiscoveryHttpError

FIXTURE = (Path(__file__).parent / "fixtures" / "cftc_product_filings_fex.html").read_text()
NOW = datetime(2026, 12, 24, 20, tzinfo=timezone.utc)


def _source(**overrides):
    payload = json.loads((Path(__file__).parents[1] / "config" / "discovery_sources.json").read_text())
    source = next(s for s in payload["sources"] if s["source_id"] == "cftc-product-filings")
    return {**source, **overrides}


class FakeHttp:
    def __init__(self, pages=None, fail=()):
        self.pages = pages or {}
        self.fail = set(fail)
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        code = url.split("Organization=")[-1].replace("%20", " ")
        if code in self.fail:
            raise DiscoveryHttpError("blocked", kind="http_error", status_code=403)
        body = self.pages.get(code, "<table><tr><th>Organization</th><th>Product Name</th></tr></table>")
        return SimpleNamespace(status_code=200, headers={"etag": f'"{code}"'}, content=body.encode())


def test_parser_reads_rows_by_header_and_keeps_only_official_filing_links():
    rows = parse_cftc_product_filings(FIXTURE)
    ids = [row["filing_id"] for row in rows]
    assert ids == ["70744", "69730", "70159", "70158", "70155", "68786"]
    xrp = next(row for row in rows if row["filing_id"] == "70158")
    assert xrp["product"] == "XRP Price Forecast Contract"
    assert xrp["status"] == "Certified"
    assert xrp["subcategory"] == "Cryptocurrency"
    assert xrp["date"] == datetime(2026, 12, 14, tzinfo=timezone.utc)
    assert xrp["url"] == f"{CFTC_PRODUCTS_URL}/70158"


def test_xrp_terms_are_case_sensitive_words():
    assert names_xrp("XRP Price Forecast Contract")
    assert names_xrp("Ripple USD (RLUSD) Futures")
    assert not names_xrp("Ripple effect weather index (lowercase test xrp)".replace("Ripple", "ripple"))
    assert not names_xrp("XRPX Index Futures")


def test_forecastex_xrp_filing_becomes_one_candidate_and_withdrawn_copy_is_dropped():
    http = FakeHttp({"FEX": FIXTURE})
    result = CFTCProductFilingsDiscovery(_source(), http=http, now=lambda: NOW).collect({})
    assert result.status == "success"
    assert [c.source_native_id for c in result.candidates] == ["70158"]
    candidate = result.candidates[0]
    assert candidate.title == ("ForecastEx (Interactive Brokers) self-certified the "
                               "XRP Price Forecast Contract with the CFTC")
    assert candidate.published_at == datetime(2026, 12, 14, tzinfo=timezone.utc)
    assert candidate.primary_url == f"{CFTC_PRODUCTS_URL}/70158"
    assert candidate.authority_tier == 1
    assert "December 14, 2026" in candidate.summary
    assert candidate.source_native_metadata["status"] == "Certified"
    assert http.urls[0] == organization_url("FEX")
    assert len(http.urls) == len(_source()["organizations"])


def test_withdrawal_alone_is_kept_when_no_live_filing_remains():
    page = FIXTURE.replace(
        '<td>XRP Price Forecast Contract</td><td>Swap</td><td>Certified</td>',
        '<td>Other Contract</td><td>Swap</td><td>Certified</td>')
    result = CFTCProductFilingsDiscovery(_source(), http=FakeHttp({"FEX": page}), now=lambda: NOW).collect({})
    assert [c.source_native_id for c in result.candidates] == ["69730"]
    assert result.candidates[0].title.startswith("ForecastEx (Interactive Brokers) withdrew the XRP")


def test_old_filings_fall_outside_lookback():
    result = CFTCProductFilingsDiscovery(_source(lookback_days=5), http=FakeHttp({"FEX": FIXTURE}),
                                         now=lambda: NOW).collect({})
    assert result.candidates == []
    assert result.status == "empty"


def test_one_blocked_exchange_page_is_partial_not_failed():
    result = CFTCProductFilingsDiscovery(_source(), http=FakeHttp({"FEX": FIXTURE}, fail={"KEX"}),
                                         now=lambda: NOW).collect({})
    assert result.status == "partial"
    assert [c.source_native_id for c in result.candidates] == ["70158"]
    assert any("KEX" in error and "403" in error for error in result.errors)


def test_every_page_blocked_is_failed():
    codes = set(_source()["organizations"])
    result = CFTCProductFilingsDiscovery(_source(), http=FakeHttp(fail=codes), now=lambda: NOW).collect({})
    assert result.status == "failed"


def test_titles_for_other_statuses():
    base = {"organization": "KEX", "product": "XRP Futures", "status": "Approval Pending (45/90)"}
    assert filing_title(base) == "Kalshi asked the CFTC to approve the XRP Futures"
    assert filing_title({**base, "status": "Approved"}) == "Kalshi won CFTC approval for the XRP Futures"
    assert filing_title({**base, "organization": "ZZZ", "status": "Certified"}) == (
        "ZZZ self-certified the XRP Futures with the CFTC")


def test_validator_rejects_bad_config():
    with pytest.raises(ValueError):
        validate_cftc_products_source(_source(organizations=[]))
    with pytest.raises(ValueError):
        validate_cftc_products_source(_source(organizations=["FEX", "FEX"]))
    with pytest.raises(ValueError):
        validate_cftc_products_source(_source(source_url="https://example.com"))
    with pytest.raises(ValueError):
        validate_cftc_products_source({**_source(), "extra": 1})


def test_dispatch_builds_the_strategy():
    strategy = create_strategy(_source(), http=FakeHttp({"FEX": FIXTURE}), now=lambda: NOW)
    assert isinstance(strategy, CFTCProductFilingsDiscovery)


def test_candidate_scores_above_publish_threshold():
    from main import _score_observed_relevance
    result = CFTCProductFilingsDiscovery(_source(), http=FakeHttp({"FEX": FIXTURE}), now=lambda: NOW).collect({})
    items = list(result.candidates)
    _score_observed_relevance(items, 30)
    assert items[0].relevance_score >= 30
