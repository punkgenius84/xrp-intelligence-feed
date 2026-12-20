"""Topic label and Discord embed side-bar color for a post, so the channel reads by subject.

Discord doesn't let a bot change font color, so each post is sent as an embed whose left bar
has the topic's color, with an emoji label on the first line. Only the look changes: the
title, summary, source line and link are the same text as before.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True)
class Topic:
    key: str
    label: str
    color: int


XRPL = Topic("xrpl", "🔗 XRP & XRP Ledger", 0x1ABC9C)
RIPPLE = Topic("ripple", "🏢 Ripple", 0x3498DB)
REGULATION = Topic("regulation", "⚖️ Regulation & courts", 0xE74C3C)
STABLECOINS = Topic("stablecoins", "💵 Stablecoins & banking", 0x2ECC71)
MARKETS = Topic("markets", "📈 ETFs & markets", 0xF1C40F)
MACRO = Topic("macro", "🏛️ Macro: Fed, Treasury & central banks", 0x9B59B6)
GENERAL = Topic("general", "📰 Crypto news", 0x95A5A6)
TOPICS = (XRPL, RIPPLE, REGULATION, STABLECOINS, MARKETS, MACRO, GENERAL)

_XRPL_CATEGORIES = {"xrp_protocol_development", "xrp_ledger_tokenization_development"}
_RIPPLE_CATEGORIES = {"direct_ripple_institutional_action", "ripple_payments_network"}
_REG_CATEGORIES = {
    "relevant_regulatory_digital_asset_payments", "relevant_regulatory_payment_action",
    "government_digital_asset_action", "government_payment_action", "legislative_digital_asset_action",
    "legislative_catalyst", "regulatory_tokenization_action", "government_tokenization_action",
}
_REG_SOURCES = re.compile(
    r"^(?:sec-|cftc-|occ-|fdic-|fincen-|ofac-|doj-|federal-register|courtlistener|white-house|"
    r"senate-|house-|lummis-|ncua-|finra-|esma-|fca-|fsb-|iosco-|fatf-)"
)
_MACRO_SOURCES = re.compile(
    r"^(?:federal-reserve|frbservices|treasury-|ecb-|bank-of-|boe-|bis-|imf-|mas-|hkma-|bnm-|"
    r"bot-|sgpc-|canada-gazette)"
)
_REG_WORDS = re.compile(r"\b(?:SEC|CFTC|OCC|FDIC|OFAC|FinCEN|CLARITY|"
                        r"(?i:court|lawsuit|judge|regulat\w*|rules?|bill|senate|congress|genius act|"
                        r"no-action|charter|penalty|settlement with))\b")
_STABLE_WORDS = re.compile(r"\b(?:stablecoins?|RLUSD|USDC|USDT|tokenized deposits?|bank(?:s|ing)?)\b",
                           re.IGNORECASE)
_MARKET_WORDS = re.compile(r"\b(?:ETFs?|ETPs?|futures|options|perpetuals?|order book|outflows?|"
                           r"inflows?|exchange|listing|liquidations?)\b", re.IGNORECASE)
_MACRO_WORDS = re.compile(r"\b(?:Fed|FOMC|Federal Reserve|Treasury|central bank|rate (?:hike|cut)s?|"
                          r"interest rates?|inflation|Bank of Japan|BOJ|ECB|Bank of England)\b")
# XRP itself, or an XRPL amendment-style identifier (fixCleanup3_5_0, fixAMMv1_1). The bare words
# "amendment" and "validator" only count when one of these is in the headline too, so an SEC
# rule amendment or an Ethereum validator story is not labeled as XRP Ledger news.
_XRPL_WORDS = re.compile(r"\b(?:XRPL|XRP Ledger|rippled)\b|\bfix[A-Z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)*\b")
# A plain XRP mention. Regulation and ETF/market news that names XRP is labeled by its
# subject ("SEC approves XRP ETF" is ETFs/regulation news), so this is checked after them.
_XRP_WORD = re.compile(r"\bXRP\b")


def _values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [str(v) for v in (value or []) if v]


def topic_for(*, title: str = "", source_id: str = "", categories: Iterable[str] = (),
              entities: Iterable[str] = ()) -> Topic:
    title = str(title or "")
    source_id = str(source_id or "").casefold()
    cats = set(_values(categories))
    ents = {e.casefold() for e in _values(entities)}
    if cats & _RIPPLE_CATEGORIES or source_id.startswith("ripple") or re.search(r"\bRipple\b", title):
        return RIPPLE
    # XRP Ledger network news (amendments, rippled, an XRPL source) keeps its own label.
    if cats & _XRPL_CATEGORIES or source_id.startswith("xrpl") or _XRPL_WORDS.search(title):
        return XRPL
    if cats & _REG_CATEGORIES or _REG_SOURCES.match(source_id) or _REG_WORDS.search(title):
        return REGULATION
    if _XRP_WORD.search(title) and _MARKET_WORDS.search(title):
        return MARKETS
    if _XRP_WORD.search(title) or "direct_xrp_xrpl" in cats:
        return XRPL
    if "stablecoin_development" in cats or re.search(r"\b(?:stablecoins?|RLUSD|USDC|USDT)\b", title, re.I):
        return STABLECOINS
    if _MACRO_SOURCES.match(source_id) or _MACRO_WORDS.search(title):
        return MACRO
    if _STABLE_WORDS.search(title):
        return STABLECOINS
    if _MARKET_WORDS.search(title) or source_id.startswith("cme"):
        return MARKETS
    if "ripple" in ents or "rlusd" in ents:
        return RIPPLE
    return GENERAL


def topic_for_item(item: Any) -> Topic:
    return topic_for(
        title=getattr(item, "title", ""),
        source_id=getattr(item, "source_id", ""),
        categories=getattr(item, "relevance_categories", ()) or (),
        entities=getattr(item, "detected_entities", ()) or (),
    )


def topic_for_event(event: Any) -> Topic:
    evidence = list(getattr(event, "evidence", ()) or ())
    first = evidence[0] if evidence else None
    return topic_for(
        title=getattr(first, "title", "") if first is not None else "",
        source_id=getattr(first, "source_id", "") if first is not None else "",
        entities=getattr(event, "entities", ()) or (),
    )
