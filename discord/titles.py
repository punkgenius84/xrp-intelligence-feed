"""Headline cleanup for display only. Stored titles never change (they key delivery history)."""
from __future__ import annotations

import re

# Google News appends the publisher: "... - cointelegraph.com", "... - U.S. Senate (.gov)",
# "... - Reuters". Only these shapes are removed, so a headline's own dash survives.
_DOMAIN_TAIL = re.compile(r"\s+-\s+[\w.-]+\.(?:com|co|org|net|io|news|gov|ai)$", re.IGNORECASE)
_GOV_TAIL = re.compile(r"\s+-\s+[^-]{2,60}\(\.gov\)$", re.IGNORECASE)
_KNOWN_PUBLISHERS = {
    "reuters", "bloomberg", "coindesk", "cointelegraph", "the block", "blockworks", "dl news", "decrypt",
    "cryptoslate", "pymnts", "finextra", "banking dive", "american banker", "financial times", "cnbc",
    "the wall street journal", "wsj", "forbes", "fortune", "axios", "politico", "yahoo finance",
    "international monetary fund", "imf", "society for worldwide interbank financial telecommunication",
    "swift", "coinbase", "monetary authority of singapore", "bank of thailand", "u.s. senate",
}
_MIN_LEFT = 15


def display_headline(title: str, source: str = "") -> str:
    text = " ".join(str(title or "").split())
    for pattern in (_DOMAIN_TAIL, _GOV_TAIL):
        bare = pattern.sub("", text)
        if bare != text and len(bare) >= _MIN_LEFT:
            return bare
    head, sep, tail = text.rpartition(" - ")
    if sep and len(head) >= _MIN_LEFT:
        name = tail.strip().casefold()
        if name in _KNOWN_PUBLISHERS or (source and name == str(source).strip().casefold()):
            return head.strip()
    return text
