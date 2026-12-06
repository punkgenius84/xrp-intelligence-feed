from intelligence.relevance import _is_site_homepage_title


def test_flags_publisher_homepage_titles():
    assert _is_site_homepage_title("CoinDesk: Bitcoin, Ethereum, XRP, Crypto News and Price Data - CoinDesk")


def test_keeps_real_headlines():
    assert not _is_site_homepage_title("Ripple's lending plan moves closer to tapping XRP Ledger's $800 million in stablecoins - CoinDesk")
    assert not _is_site_homepage_title("SEC Chair Atkins signals broader tokenized securities rulemaking in coming months - The Block")
    assert not _is_site_homepage_title("Reuters: SEC delays decision on XRP fund - Reuters")
