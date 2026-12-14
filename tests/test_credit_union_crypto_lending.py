"""Credit union crypto-backed lending (CUTX UNLOC, Dec 2026) must clear the relevance gate when a covered outlet reports it; generic credit-union news must not.

A CUInsight/FF News/Disruption Banking Google News trial (dry runs 2026-12-14) did not surface the CUTX release and mostly
returned duplicates of primary-source stories, so no source was added."""
from datetime import datetime, timezone

from intelligence.entities import detect_entities
from intelligence.relevance import score_relevance
from intelligence.source_quality import classify_source_quality
from models import NewsItem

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

