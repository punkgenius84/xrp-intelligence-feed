from datetime import datetime, timezone
from email.utils import format_datetime
import json
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

import main
from discovery.dispatch import create_strategy, validate_discovery_sources
from discovery.google_news_fund_access import FundAccessDiscovery, validate_fund_access_source
from discovery.healing import auto_fallback_source
from discovery.http import DiscoveryHttpError
from discovery.normalization import normalize_candidate
from intelligence.fund_access import names_fund_access
from models import NewsItem
from sources.registry import load_registry

NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
CONFIG = json.loads((Path(__file__).parents[1] / "config/discovery_sources.json").read_text(encoding="utf-8"))
BY_ID = {s["source_id"]: s for s in CONFIG["sources"]}
SOURCE = BY_ID["xrp-fund-access-search"]


class Response:
    status_code = 200

    def __init__(self, content):
        self.content = content


class Http:
    def __init__(self, rows=(), error=None):
        self.rows, self.error = rows, error

    def get(self, url, **_):
        if self.error:
            raise self.error
        items = "".join(
            f"<item><title>{escape(title)}</title><link>https://news.google.com/rss/articles/{n}?oc=5</link>"
            f"<pubDate>{format_datetime(day)}</pubDate><source url=\"https://{host}\">x</source></item>"
            for n, (title, host, day) in enumerate(self.rows))
        return Response(f'<rss version="2.0"><channel><title>t</title>{items}</channel></rss>'.encode())


def collect(*rows, **kwargs):
    return FundAccessDiscovery(SOURCE, http=Http(rows, **kwargs), now=lambda: NOW).collect({})


@pytest.mark.parametrize("title", [
    "Canary XRP ETF Now Available Through Fidelity",
    "XRPC Now Available on Fidelity",
    "Vanguard to Allow Bitcoin, Ethereum and XRP ETF Trading in Major Crypto Pivot",
    "Vanguard Opens XRP ETF Access to 50 Million Clients",
    "Vanguard clients can trade funds holding crypto like Bitcoin, XRP and Solana starting this week: Bloomberg",
    "Merrill advisers can now recommend spot XRP ETFs",
    "Schwab removes XRP funds from its brokerage platform",
])
def test_headlines_about_access(title):
    assert names_fund_access(title)


@pytest.mark.parametrize("title", [
    "Charles Schwab Reveals $4.8M XRP ETF Exposure, Yet Price Drops 5%",
    "Wells Fargo Discloses $9.18 Million Stake in Bitwise XRP ETF",
    "Bitcoin ETFs draw $281.7m on Christmas Eve as Fidelity leads inflows",
    "XRP Price Prediction Eyes $2.10 Breakout as Schwab ETF Launch Hits",
    "How to Buy XRP ETFs on Vanguard and Fidelity",
    "Fidelity opens Bitcoin ETF to retirement clients",
    "Robinhood adds XRP to its wallet",
    "Schwab clients and XRP ETFs in 2026 - The Block",
])
def test_other_headlines_are_left_out(title):
    assert not names_fund_access(title, "The Block")


def test_vanguards_opening_would_have_posted():
    # Real headline of Dec 2, 2025. It scored 27 before fund access counted as news.
    title = "Vanguard’s ETF pivot: Will give clients access to XRP and other crypto funds - DL News"
    item = NewsItem(title=title, url="https://example.com/v", source="DL News", source_id="dlnews-rss",
                    authority_tier=2, published_at=NOW)
    main._score_observed_relevance([item], 30)
    assert item.relevance_score >= 30, item.score_reasons


def test_only_listed_publishers_and_recent_items_are_kept():
    title = "Canary XRP ETF Now Available Through Fidelity"
    old = datetime(2026, 12, 1, tzinfo=timezone.utc)
    result = collect((f"{title} - Business Wire", "www.businesswire.com", NOW),
                     (f"{title} - Random Blog", "randomblog.example", NOW),
                     (f"{title} - Fake", "notbusinesswire.com", NOW),
                     (f"{title} - CoinDesk", "www.coindesk.com", old))
    assert result.status == "success"
    assert [c.source for c in result.candidates] == ["Business Wire"]
    item = normalize_candidate(result.candidates[0])
    main._score_observed_relevance([item], 30)
    assert item.relevance_score >= 30, item.score_reasons


def test_a_publisher_name_does_not_count_as_a_broker():
    source = {**SOURCE, "publishers": {"brokers.example": "Broker News"}}
    result = FundAccessDiscovery(source, http=Http([
        ("New XRP ETF Launches - Broker News", "brokers.example", NOW)]), now=lambda: NOW).collect({})
    assert result.candidates == []


def test_quiet_and_failed_searches():
    assert collect().status == "success"
    failed = collect(error=DiscoveryHttpError("no", kind="http_error", status_code=503))
    assert failed.status == "failed" and "503" in failed.errors[0]


@pytest.mark.parametrize("change", [
    {"authority_tier": 1}, {"publishers": {}}, {"publishers": {"https://x.com": "X"}}, {"extra": 1},
    {"source_url": "https://news.google.com/rss/search?q=ETF"},
    {"source_url": "https://example.com/rss/search?q=XRP+when:7d"},
])
def test_bad_settings_are_rejected(change):
    with pytest.raises(ValueError):
        validate_fund_access_source({**SOURCE, **change})


def test_wiring():
    validate_discovery_sources(CONFIG)
    assert isinstance(create_strategy(SOURCE), FundAccessDiscovery)
    assert auto_fallback_source(SOURCE) is None
    for sid, host in (("franklin-templeton-google-news-discovery", "franklintempleton.com"),
                      ("grayscale-google-news-discovery", "grayscale.com"),
                      ("21shares-google-news-discovery", "21shares.com")):
        assert BY_ID[sid]["enabled"] is True and BY_ID[sid]["publisher_host"] == host
    feeds = {s["source_id"]: s["url"] for s in load_registry() if s["enabled"]}
    assert feeds["canary-etfs-rss"] == "https://canaryetfs.com/feed/"
    assert feeds["canary-capital-rss"] == "https://canary.capital/feed/"
    assert feeds["rex-shares-rss"] == "https://www.rexshares.com/feed/"


def _score(title, summary="", source_id="canary-etfs-rss", source="Canary Capital"):
    item = NewsItem(title=title, summary=summary, url="https://example.com/a", source=source,
                    source_id=source_id, authority_tier=1, published_at=NOW)
    main._score_observed_relevance([item], 30)
    return item.relevance_score


@pytest.mark.parametrize("title,summary", [
    # Canary's announcement of Dec 28, 2026, which only went out on X.
    ("Canary XRP ETF Now Available Through Fidelity",
     "Canary Capital announced that its Canary XRP ETF, ticker XRPC, is now available through Fidelity."),
    ("Canary XRP ETF Now Available Through Fidelity", ""),
    ("$XRPC is now available on Fidelity", ""),
    ("Investing in digital assets doesn't have to mean opening a new account",
     "The Canary XRP ETF (Ticker: $XRPC) is now available through Fidelity."),
])
def test_the_canary_fidelity_story_would_post(title, summary):
    assert _score(title, summary) >= 30


@pytest.mark.parametrize("title,source_id", [
    ("Grayscale XRP Trust ETF (GXRP) - Grayscale", "grayscale-google-news-discovery"),
    ("TOXR | 21shares XRP ETF - 21Shares", "21shares-google-news-discovery"),
    ("What is XRP? - 21Shares", "21shares-google-news-discovery"),
    ("XRPC FAQ", "canary-etfs-rss"),
    ("XRPC Q3 2026 Fact Sheet", "canary-etfs-rss"),
    ("Franklin XRP ETF Prospectus - Franklin Templeton", "franklin-templeton-google-news-discovery"),
])
def test_fund_product_pages_and_documents_do_not_post(title, source_id):
    assert _score(title, source_id=source_id) == 0


def test_weekly_commentary_that_only_mentions_xrp_does_not_post():
    assert _score("Two More Hikes, One Big Divergence",
                  "Digital asset commentary: Bitcoin, ETH and XRP fell as crypto ETF outflows continued.",
                  "canary-capital-rss") == 0


def test_the_page_filter_leaves_other_sources_alone():
    assert _score("Grayscale XRP Trust ETF (GXRP) guide", source_id="coindesk-rss", source="CoinDesk") > 0
