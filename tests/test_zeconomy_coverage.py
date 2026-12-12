"""Zeconomy (XRPL tokenization firm: Guggenheim DCP, RAPS XRP-collateral pilot) must be in scope."""
import json
from datetime import datetime, timezone

from intelligence.entities import detect_entities
from intelligence.relevance import score_relevance
from intelligence.source_quality import classify_source_quality
from models import NewsItem

STAMP = datetime(2026, 12, 9, 16, 0, tzinfo=timezone.utc)


def _scored(title, summary=""):
    item = NewsItem(title=title, summary=summary, url="https://www.coindesk.com/business/2026/12/09/x",
                    source="CoinDesk", source_id="coindesk-institutional-radar", authority_tier=2, published_at=STAMP)
    detect_entities(item)
    classify_source_quality(item)
    return score_relevance(item)


def test_zeconomy_headline_scores_high_enough_to_post():
    score, reasons = _scored(
        "Zeconomy completes first XRP-backed business financing pilot on Canton Network")
    assert score >= 30, reasons


def test_zeconomy_without_xrp_in_headline_still_scores():
    score, reasons = _scored(
        "Zeconomy expands digital commercial paper program with new institutional buyers",
        "The tokenization firm behind Guggenheim's DCP said issuance grew.")
    assert score >= 30, reasons


def test_zeconomy_in_radars_keywords_and_history():
    keywords = json.load(open("config/keywords.json"))
    assert "Zeconomy" in keywords["high"]
    sources = json.load(open("config/discovery_sources.json"))
    rows = sources if isinstance(sources, list) else sources.get("sources", sources)
    radars = [r for r in rows if r["source_id"].endswith("institutional-radar") and r.get("enabled", True)]
    assert radars and all("Zeconomy" in r["source_url"] for r in radars)
    history = json.load(open("config/historical_context.json"))["records"]
    assert {"zeconomy-guggenheim-dcp-xrpl-2025", "zeconomy-raps-xrp-collateral-canton-2026"} <= {r["id"] for r in history}
