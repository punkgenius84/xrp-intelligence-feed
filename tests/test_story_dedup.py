from types import SimpleNamespace

from storage.intelligence_delivery_history import event_signature_keys, story_signature_keys


def ev(summary, *titles, event_type="filing"):
    return SimpleNamespace(
        summary=summary,
        event_type=event_type,
        evidence=[SimpleNamespace(title=title) for title in titles],
    )


def overlap(a, b):
    return bool(event_signature_keys(a) & event_signature_keys(b))


def test_same_doj_forfeiture_at_two_urls_is_one_story():
    # Real Discord duplicates from 2026-12-05.
    opa = ev(
        "The United States Department of Justice announced actions to forfeit over $1.1 billion "
        "in cryptocurrency obtained by North Korean actors from Binance.",
        "United States Files Action to Recover More Than $1 Billion in Cryptocurrency Assets "
        "Stolen by North Korean Cyber Actors in Binance Hack",
    )
    usao = ev(
        "The U.S. Department of Justice announced actions to forfeit over $1.1 billion in "
        "cryptocurrency criminally obtained from Binance by North Korean actors in October 2026.",
        "United States Files Action to Recover More Than $1 Billion in Cryptocurrency Assets "
        "Related to North Korean Cyber Actors in Binance Hack",
    )
    assert overlap(opa, usao)


def test_same_mexc_action_from_fincen_and_coindesk_is_one_story():
    fincen = ev(
        "FinCEN extends the effective date of an order prohibiting certain transmittals of funds involving MEXC Global.",
        "FinCEN Extends Effective Date of Order Prohibiting Certain Transmittals of Funds Involving MEXC Global",
        event_type="regulatory_action",
    )
    coindesk = ev(
        "FinCEN has delayed the implementation of a ban on U.S. fund transfers involving MEXC.",
        "FinCEN delays U.S. transfer ban on crypto exchange MEXC over money laundering concerns - CoinDesk",
        event_type="regulatory_action",
    )
    assert overlap(fincen, coindesk)


def test_different_ripple_stories_are_not_merged():
    custody = ev(
        "Yapı Kredi and Ripple have partnered to advance institutional digital asset custody in Türkiye.",
        "Yapı Kredi and Ripple partner to advance institutional digital asset custody in Turkey",
        event_type="partnership",
    )
    lending = ev(
        "Ripple's lending plan moves closer to tapping the XRP Ledger's $800 million in stablecoins.",
        "Ripple's lending plan moves closer to tapping XRP Ledger's $800 million in stablecoins - CoinDesk",
        event_type="product_launch",
    )
    assert not overlap(custody, lending)


def test_same_entity_different_amounts_are_not_merged():
    a = ev("Strategy buys another $450 million of bitcoin.", "Strategy buys $450 million in bitcoin")
    b = ev("Trump Media sends $25 million to cover a bitcoin margin call.", "Trump Media margin call $25 million bitcoin")
    assert not overlap(a, b)


def test_common_acronyms_alone_do_not_merge_stories():
    a = ev("The SEC approved a new XRP ETF listing standard.", "SEC approves XRP ETF listing standard", event_type="regulatory_action")
    b = ev("The SEC sued an unregistered dealer.", "SEC sues unregistered dealer over USDC swaps", event_type="regulatory_action")
    assert not (story_signature_keys(a) & story_signature_keys(b))
