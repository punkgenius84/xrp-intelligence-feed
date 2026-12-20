"""Topic labels and embed side-bar colors for intel posts."""
from types import SimpleNamespace

from discord import topics as T
from discord.publisher import DiscordSettings, format_embed, format_message, publish
from discord.webhook import DiscordWebhook

URL = "https://discord.com/api/webhooks/123/abc"


def _item(title, source_id="cryptoslate-rss", categories=(), entities=(), source="CryptoSlate"):
    from datetime import datetime, timezone
    return SimpleNamespace(title=title, source=source, source_id=source_id, summary="",
                           relevance_categories=list(categories), detected_entities=list(entities),
                           url="https://example.test/a", relevance_score=40,
                           published_at=datetime(2026, 12, 18, tzinfo=timezone.utc),
                           collected_at=datetime(2026, 12, 18, tzinfo=timezone.utc),
                           candidate_id="c1", content_hash="h1", fingerprint="f1")


def test_each_kind_of_story_gets_its_own_topic():
    cases = [
        (_item("XRP Ledger amendment fixCleanup3_5_0 reached 80% validator majority",
               "xrpl-amendments", ["xrp_protocol_development"], ["XRP"]), T.XRPL),
        (_item("Ripple released 3.6 billion XRP during one of the token's toughest years",
               entities=["XRP", "Ripple"]), T.RIPPLE),
        (_item("SEC staff grants relief for Bullish, Equiniti stock tokenization",
               "cointelegraph-rss"), T.REGULATION),
        (_item("OCC opens stablecoin licensing under Genius Act", "dlnews-rss"), T.REGULATION),
        (_item("U.S. Bank Connects Stablecoins With Traditional Investment Products",
               "pymnts-rss"), T.STABLECOINS),
        (_item("Citigroup Expects Crypto ETFs to See Zero Net Inflows in 2027", "pymnts-rss"), T.MARKETS),
        (_item("Bank of Japan lifts rates to 31-year high", "coindesk-rss"), T.MACRO),
        (_item("Why Evernorth needed 20 million more XRP just to stand still", entities=["XRP"]), T.XRPL),
        (_item("Court filing in Underwood v. Coinbase Global, Inc.: Memo Endorsement",
               "courtlistener-recap"), T.REGULATION),
        (_item("Bank of England Finalizes Stablecoin Rules Amid Competitiveness Concerns",
               "cointelegraph-google-news-discovery"), T.REGULATION),
        (_item("Base and Arbitrum Race to Quantum-Proof Your Crypto Wallet by 2027",
               "decrypt-rss"), T.GENERAL),
    ]
    for item, topic in cases:
        assert T.topic_for_item(item) == topic, (item.title, T.topic_for_item(item))


def test_colors_are_distinct_valid_rgb():
    colors = [topic.color for topic in T.TOPICS]
    assert len(set(colors)) == len(colors)
    assert all(0 <= c <= 0xFFFFFF for c in colors)


def test_embed_keeps_the_same_text_with_a_label_line():
    item = _item("Citigroup Expects Crypto ETFs to See Zero Net Inflows in 2027", "pymnts-rss")
    description, color = format_embed(item)
    assert description.startswith("**📈 ETFs & markets**\n")
    assert description.endswith(format_message(item))
    assert "Source: https://example.test/a" in description
    assert color == T.MARKETS.color


class _Session:
    def __init__(self):
        self.calls = []

    def post(self, url, json, timeout):
        self.calls.append(json)
        return SimpleNamespace(status_code=204, headers={}, json=lambda: {})


def test_webhook_sends_embed_with_color_and_no_mentions_or_suppress_flag():
    session = _Session()
    hook = DiscordWebhook(URL, session=session)
    hook.send_embed("**⚖️ Regulation & courts**\nText", T.REGULATION.color)
    payload = session.calls[0]
    assert payload["embeds"] == [{"description": "**⚖️ Regulation & courts**\nText", "color": T.REGULATION.color}]
    assert payload["allowed_mentions"] == {"parse": []}
    assert "flags" not in payload and "content" not in payload


def test_plain_send_is_unchanged():
    session = _Session()
    DiscordWebhook(URL, session=session).send("hello")
    assert session.calls[0] == {"content": "hello", "allowed_mentions": {"parse": []}, "flags": 4}


def test_publish_posts_colored_embeds_when_the_webhook_supports_them():
    sent = []
    hook = SimpleNamespace(send_embed=lambda d, c: sent.append((d, c)), send=lambda m: sent.append(m))
    report = publish([_item("SEC staff grants relief for Bullish, Equiniti stock tokenization")],
                     DiscordSettings(URL, 5, False, 0), webhook=hook, sleep=lambda _: None,
                     out=lambda _: None)
    assert report.posted == 1
    assert sent[0][1] == T.REGULATION.color and sent[0][0].startswith("**⚖️ Regulation & courts**")


def test_bare_amendment_or_validator_words_are_not_xrpl_news():
    # ChatGPT review on #570: these must not land under XRP & XRP Ledger.
    cases = [
        (_item("SEC announces amendment to ETF filing", "sec-press-releases"), T.REGULATION),
        (_item("SEC Proposes Amendments to Broker-Dealer Financial Responsibility Requirements",
               "cointelegraph-rss"), T.REGULATION),
    ]
    for item, topic in cases:
        assert T.topic_for_item(item) == topic, (item.title, T.topic_for_item(item))
    for title in ("Ethereum validators race to exit after staking change",
                  "Solana validator client ships an amendment to its fee schedule"):
        assert T.topic_for_item(_item(title, "decrypt-rss")) != T.XRPL, title


def test_xrpl_amendments_still_land_under_xrp_ledger():
    cases = [
        _item("XRP Ledger amendment fixCleanup3_5_0 reached 80% validator majority"),
        _item("Validators back fixAMMv1_1 amendment for activation"),
        _item("Amendment voting update", "xrpl-amendments"),
        _item("New amendment reaches majority", categories=["xrp_protocol_development"]),
    ]
    for item in cases:
        assert T.topic_for_item(item) == T.XRPL, (item.title, T.topic_for_item(item))


def test_regulation_and_etf_news_that_names_xrp_gets_its_subject_label():
    # Wayne: "SEC approves XRP ETF" should read as regulation/ETF news, not XRP Ledger.
    cases = [
        (_item("SEC approves XRP ETF", "cointelegraph-rss"), T.REGULATION),
        (_item("Court filing in SEC v. XRP holder case", "courtlistener-recap"), T.REGULATION),
        (_item("XRP ETFs record their worst month of outflows", "cryptoslate-rss"), T.MARKETS),
        (_item("CME launches options on XRP futures", "cme-google-news-discovery"), T.MARKETS),
        (_item("Gemini's thin XRP order book raises concerns", "cryptoslate-rss"), T.MARKETS),
    ]
    for item, topic in cases:
        assert T.topic_for_item(item) == topic, (item.title, T.topic_for_item(item))


def test_xrp_ledger_network_news_keeps_its_label_even_with_regulatory_words():
    cases = [
        _item("XRP Ledger amendment fixCleanup3_5_0 reached 80% validator majority"),
        _item("rippled 3.5.0 adds rules for AMM clawback"),
        _item("Amendment voting update", "xrpl-amendments"),
        _item("Why Evernorth needed 20 million more XRP just to stand still", entities=["XRP"]),
    ]
    for item in cases:
        assert T.topic_for_item(item) == T.XRPL, (item.title, T.topic_for_item(item))
