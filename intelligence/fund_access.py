"""Headlines about where an XRP fund can be bought: a broker, bank or adviser opening or closing access."""
from __future__ import annotations

import re

_FUND = re.compile(
    r"\b(?:XRPC|XRPZ|GXRP|TOXR|XRPR)\b"
    r"|\bXRP\b.*\b(?:ETFs?|ETPs?|funds?|trust)\b|\b(?:ETFs?|ETPs?|funds?)\b.*\bXRP\b", re.IGNORECASE)
_PLACE = re.compile(
    r"\b(?:Fidelity|Schwab|Vanguard|Merrill|Morgan Stanley|Wells Fargo|J\.?P\.? ?Morgan|UBS|Citi(?:bank|group)?|"
    r"Bank of America|Goldman Sachs|Edward Jones|Raymond James|LPL|Ameriprise|Robinhood|E-?\*?Trade|"
    r"Interactive Brokers|SoFi|Webull|eToro|TradeStation|Ally|broker(?:s|age|ages)?|wirehouses?|"
    r"wealth|advis[eo]rs?|clients|customers|retirement|401\(k\)s?|IRAs?)\b", re.IGNORECASE)
_ACCESS = re.compile(
    r"\b(?:available|availability|access(?:ible)?|open(?:s|ed|ing)?|allow(?:s|ed|ing)?|lets?|permit(?:s|ted)?|"
    r"offer(?:s|ed|ing)?|add(?:s|ed|ing)?|list(?:s|ed|ing)?|launch(?:es|ed|ing)?|roll(?:s|ed|ing)? out|"
    r"can (?:now )?(?:trade|buy|invest|hold)|enabl(?:es?|ed|ing)|approv(?:es?|ed|al)|recommend(?:s|ed)?|trading|unblocks?|lifts?|restrict(?:s|ed)?|"
    r"block(?:s|ed)?|halts?|removes?|drops?)\b", re.IGNORECASE)
_NOT_ACCESS = re.compile(
    r"\bpresale\b|\bprice (?:prediction|analysis|forecast|target)|\bpredict|\bforecast|\bdisclos|\bholdings?\b|"
    r"\bstakes?\b|\bexposure\b|\b(?:in|out)flows?\b|\b13F\b|\bcollateral\b|\bcould\b|\bmight\b|"
    r"^(?:how|what|why|should|can|will)\b|\bhow to\b|\?", re.IGNORECASE)


_DOMAIN_TAIL = re.compile(r"\s+-\s+[\w.-]+\.[a-z]{2,}$", re.IGNORECASE)


def names_fund_access(title: str, publisher: str = "") -> bool:
    """The publisher's name is taken off first: "The Block" or "Brokers Weekly" isn't part of the news."""
    headline = _DOMAIN_TAIL.sub("", title.strip())
    if publisher.strip():
        headline = re.sub(rf"\s+-\s+{re.escape(publisher.strip())}$", "", headline, flags=re.IGNORECASE)
    return bool(_FUND.search(headline) and _PLACE.search(headline) and _ACCESS.search(headline)
                and not _NOT_ACCESS.search(headline))
