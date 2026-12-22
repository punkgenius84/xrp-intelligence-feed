"""Source coverage audit (2026-12-14): global/US regulators and Ripple partners that the feed now recognizes."""
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from discovery.google_news_official_rss import validate_google_news_source
from intelligence.entities import detect_entities
from intelligence.relevance import score_relevance
from intelligence.source_quality import classify_source_quality
from models import NewsItem

ROOT = Path(__file__).resolve().parents[1]
GATE = 50


def _score(title, summary, source, source_id):
    item = NewsItem(title=title, summary=summary, url="https://example.org/a", source=source, source_id=source_id,
                    source_quality="primary", authority_tier=1, category="regulatory",
                    published_at=datetime(2026, 12, 10, tzinfo=timezone.utc))
    detect_entities(item)
    classify_source_quality(item)
    item.relevance_score, item.score_reasons = score_relevance(item)
    return item


@pytest.mark.parametrize("title,summary,source,source_id", [
    ("FSB publishes note on global stablecoin arrangements: cross-border vulnerabilities and financial stability monitoring",
     "The Financial Stability Board today published a note summarising work on vulnerabilities related to global stablecoin arrangements.",
     "Financial Stability Board", "fsb-google-news-discovery"),
    ("ESMA publishes final guidelines under MiCA on crypto-asset service providers",
     "ESMA published final guidelines under the Markets in Crypto-Assets Regulation (MiCA) for crypto-asset service providers.",
     "ESMA", "esma-google-news-discovery"),
    ("HKMA announces first licensed stablecoin issuers",
     "The Hong Kong Monetary Authority today announced the grant of the first stablecoin issuer licences under the Stablecoins Ordinance.",
     "HKMA", "hkma-google-news-discovery"),
    ("NCUA issues letter to credit unions on digital asset activities",
     "The NCUA issued a letter to credit unions clarifying that federally insured credit unions may engage in certain digital asset custody and crypto-backed lending activities.",
     "NCUA", "ncua-google-news-discovery"),
    ("SBI Holdings and Ripple expand RLUSD distribution in Japan",
     "SBI Holdings announced it will expand distribution of Ripple's RLUSD stablecoin in Japan through SBI VC Trade.",
     "SBI Holdings", "sbi-google-news-discovery"),
])
def test_new_regulator_and_partner_actions_clear_the_gate(title, summary, source, source_id):
    item = _score(title, summary, source, source_id)
    assert item.relevance_score >= GATE, item.score_reasons


@pytest.mark.parametrize("title,summary,source,source_id", [
    ("NCUA board approves 2027 operating budget", "The NCUA Board approved the agency's 2027 operating budget.", "NCUA", "ncua-google-news-discovery"),
    ("Russia's FSB detains suspects in crypto fraud case", "Russia's FSB said it detained suspects in a cryptocurrency fraud case.", "Reuters", "reuters-google-news-discovery"),
])
def test_unrelated_items_stay_out(title, summary, source, source_id):
    assert _score(title, summary, source, source_id).relevance_score < GATE


def test_bare_fsb_initials_do_not_count_as_the_financial_stability_board():
    item = _score("Russia's FSB detains suspects in crypto fraud case", "Russia's FSB said it detained suspects.", "Reuters", "reuters-google-news-discovery")
    assert "Financial Stability Board" not in item.detected_entities


def _sources():
    payload = json.loads((ROOT / "config" / "discovery_sources.json").read_text(encoding="utf-8"))
    return {s["source_id"]: s for s in payload["sources"]}


def test_fca_search_is_limited_to_press_releases_not_scam_warning_pages():
    source = _sources()["fca-google-news-discovery"]
    validate_google_news_source(source)
    assert "site%3Afca.org.uk%2Fnews%2Fpress-releases" in source["source_url"]


def test_403_sources_use_google_news_fallbacks():
    discovery = _sources()
    for fallback in ("fdic-google-news-fallback", "bny-google-news-fallback", "bnm-google-news-fallback",
                     "ofac-google-news-fallback"):
        assert discovery[fallback]["enabled"] is True
        validate_google_news_source(discovery[fallback])


def test_bitwise_newsrooms_are_searched_for_xrp_news():
    discovery = _sources()
    for sid, host in (("bitwise-us-google-news-discovery", "bitwiseinvestments.com"),
                      ("bitwise-eu-google-news-discovery", "bitwiseinvestments.eu")):
        source = discovery[sid]
        assert source["enabled"] is True
        validate_google_news_source(source)
        assert source["publisher_host"] == host
        assert "XRP" in source["source_url"]
