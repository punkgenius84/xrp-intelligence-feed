"""Catch one development re-reported by several outlets under different wording.

Exact title/summary fingerprints miss rewrites such as five outlets covering one SEC
broker-dealer proposal, or Payward's OCC charter reported by Kraken, PYMNTS and
Finextra on three days. Here each event becomes a bag of content words from its
summary and first headlines, weighted by rarity across the stored events (IDF). Two
events of the same type whose evidence lands within the window are the same story
when the rare words they share cover enough of the smaller event's weight.

Calibrated on the stored events from 2026-12-09: true duplicates scored 0.45-0.91,
distinct follow-ups (the Binance hack and its withdrawal reopening, a Coinbase custody
note) scored at most 0.44.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

SAME_STORY_THRESHOLD = 0.45
SAME_STORY_WINDOW = timedelta(hours=48)
MIN_STORY_WORDS = 5  # too little text to judge: never call it a repeat

_STOP = set(
    """a an the and or of to in on for with by from at as is are was were be been has have had
    that this which it its their his her into over after before about than more less new also says
    said say will would could may might per via amid while not no us u.s announced announces
    announce reported reports report launch launches launched plans plan proposes proposed propose
    crypto cryptocurrency digital assets asset""".split()
)


def _value(event: Any, name: str, default: Any = "") -> Any:
    if isinstance(event, dict):
        return event.get(name, default)
    return getattr(event, name, default)


def _evidence(event: Any) -> list[Any]:
    return list(_value(event, "evidence", []) or [])


def _norm(word: str) -> str:
    word = word.replace("‑", "-")
    for suffix in ("ies", "es", "s"):
        if len(word) > 5 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def story_words(event: Any) -> set[str]:
    titles = " ".join(str(_value(item, "title", "") or "") for item in _evidence(event)[:2])
    text = f"{_value(event, 'summary', '') or ''} {titles}".casefold().replace("‑", "-")
    return {
        _norm(word.strip(".-"))
        for word in re.findall(r"[a-z0-9][a-z0-9\-\.]+", text)
        if word.strip(".-") not in _STOP and len(word.strip(".-")) > 2
    }


def latest_evidence_time(event: Any) -> datetime | None:
    stamps = []
    for item in _evidence(event):
        raw = _value(item, "published_at", "")
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            continue
        stamps.append(parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc))
    return max(stamps) if stamps else None


class StoryMatcher:
    """IDF-weighted same-story test against a reference set of already-posted events."""

    def __init__(self, corpus: Iterable[Any], *, threshold: float = SAME_STORY_THRESHOLD,
                 window: timedelta = SAME_STORY_WINDOW):
        self.threshold = threshold
        self.window = window
        self._df: dict[str, int] = {}
        self._size = 0
        for event in corpus:
            self._size += 1
            for word in story_words(event):
                self._df[word] = self._df.get(word, 0) + 1
        self._posted: list[tuple[Any, set[str], datetime | None, str]] = []

    def _idf(self, word: str) -> float:
        return math.log((self._size + 1) / (self._df.get(word, 0) + 1)) + 1.0

    def score(self, a: set[str], b: set[str]) -> float:
        if not a or not b:
            return 0.0
        shared = sum(self._idf(word) for word in a & b)
        smaller = min(sum(self._idf(word) for word in a), sum(self._idf(word) for word in b))
        return shared / smaller if smaller else 0.0

    def add_posted(self, event: Any) -> None:
        """Remember an event that is (or is about to be) posted. Events without a linked
        source can never post, so they must not shadow a later valid report."""
        if not any(str(_value(item, "url", "") or "").startswith("http") for item in _evidence(event)):
            return
        words = story_words(event)
        if len(words) < MIN_STORY_WORDS:
            return
        self._posted.append((event, words, latest_evidence_time(event),
                             str(_value(event, "event_type", "") or "")))

    def match(self, event: Any) -> tuple[Any, float] | None:
        """The posted event this one repeats, with its score, or None."""
        words = story_words(event)
        if len(words) < MIN_STORY_WORDS:
            return None
        when = latest_evidence_time(event)
        kind = str(_value(event, "event_type", "") or "")
        best: tuple[Any, float] | None = None
        for posted, posted_words, posted_when, posted_kind in self._posted:
            if posted_kind != kind:
                continue
            if when is not None and posted_when is not None and abs(when - posted_when) > self.window:
                continue
            value = self.score(words, posted_words)
            if value >= self.threshold and (best is None or value > best[1]):
                best = (posted, value)
        return best
