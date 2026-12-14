"""Credit union crypto-backed lending (CUTX UNLOC, Dec 2026) must reach the feed; generic credit-union news must not."""
import json
from datetime import datetime, timezone
from pathlib import Path

from discovery.google_news_official_rss import validate_google_news_source
from intelligence.entities import detect_entities
from intelligence.relevance import score_relevance
from intelligence.source_quality import classify_source_quality
from models import NewsItem

ROOT = Path(__file__).resolve().parents[1]
GATE = 50


def _score(title: str, summary: str) -> NewsItem:
    item = NewsItem(
        title=title,
        summary=summary,
        url="https://www.cuinsight.com/press-release/credit-union-of-texas-launches-cutx-unloc-crypto-backed-loans-expanding-lending-options-for-members/",
        source="CUInsight",
        source_id="cuinsight-crypto-lending",
        source_quality="secondary",
        authority_tier=2,
        category="institutional",
        published_at=datetime(2026, 12, 4, tzinfo=timezone.utc),
    )
    detect_entities(item)
    classify_source_quality(item)
    item.relevance_score, item.score_reasons = score_relevance(item)
    return item


def test_cutx_crypto_backed_loan_launch_clears_the_gate():
    item = _score(
        "Credit Union of Texas launches CUTX UNLOC Crypto-Backed Loans, expanding lending options for members",
        "Credit Union of Texas (CUTX), in strategic partnership with BankSocial, today announced the launch of "
        "CUTX UNLOC Crypto-Backed Loans. Loans range from $1,000 to $2 million, with a fixed 24-month term and a "
        "maximum loan-to-value ratio of 50%. Eligible cryptocurrencies include Bitcoin (BTC), Ethereum (ETH), and "
        "Chainlink (LINK), with XRP coming soon.",
    )
    assert item.relevance_score >= GATE, item.score_reasons
    assert {"Credit Union of Texas", "BankSocial", "XRP"} <= set(item.detected_entities)


def test_xrp_collateral_follow_up_clears_the_gate():
    item = _score(
        "CUTX UNLOC now accepts XRP as loan collateral",
        "Credit Union of Texas, in partnership with BankSocial, expanded its crypto-backed loans so members can "
        "borrow against XRP.",
    )
    assert item.relevance_score >= GATE, item.score_reasons
    assert any("real-world financing" in reason for reason in item.score_reasons)


def test_generic_credit_union_news_stays_out():
    for title, summary in (
        ("Credit Union of Texas names new branch manager", "Credit Union of Texas announced a new branch manager in Dallas."),
        ("Credit union launches new auto loan rates", "A credit union announced new auto loan rates for members."),
    ):
        assert _score(title, summary).relevance_score < GATE


def test_cuinsight_source_is_publisher_restricted_and_crypto_scoped():
    payload = json.loads((ROOT / "config" / "discovery_sources.json").read_text(encoding="utf-8"))
    source = next(s for s in payload["sources"] if s["source_id"] == "cuinsight-crypto-lending")
    validate_google_news_source(source)
    assert source["publisher_host"] == "cuinsight.com" and source["authority_tier"] == 2
    query = source["source_url"].casefold()
    assert "xrp" in query and "crypto-backed" in query and "collateral" in query


def test_cuinsight_search_note_adds_no_scoring_keywords():
    # The context hint is shown to scoring as "Search context"; it must not inject XRP/crypto signals
    # into unrelated CUInsight articles (a live dry run showed it lifting a payments-rail article).
    payload = json.loads((ROOT / "config" / "discovery_sources.json").read_text(encoding="utf-8"))
    source = next(s for s in payload["sources"] if s["source_id"] == "cuinsight-crypto-lending")
    hint = source.get("context_hint", "").casefold()
    for word in ("xrp", "crypto", "digital asset", "collateral", "stablecoin", "bitcoin", "ripple"):
        assert word not in hint
