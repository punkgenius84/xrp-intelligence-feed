from datetime import datetime, timezone

from discord.digest import format_weekly_digest
from storage.delivery_history import PostedItem


def test_weekly_digest_contains_only_the_requested_week():
    end = datetime(2026, 9, 27, 17, tzinfo=timezone.utc)
    items = [
        PostedItem(
            key="old",
            source="Old Source",
            title="Old item",
            url="https://example.com/old",
            published_at=end,
            posted_at=datetime(2026, 9, 10, tzinfo=timezone.utc),
            relevance_score=90,
            score_reason="old reason",
        ),
        PostedItem(
            key="current",
            source="SEC",
            title="Current item",
            url="https://example.com/current",
            published_at=end,
            posted_at=datetime(2026, 9, 25, tzinfo=timezone.utc),
            relevance_score=72,
            score_reason="primary source",
        ),
    ]
    message = format_weekly_digest(items, end=end)
    assert "Current item" in message
    assert "Old item" not in message
    assert "https://example.com/current" in message
    assert "Posted items:** 1" in message


def test_weekly_digest_labels_source_publication_date_separately_from_digest_window():
    end = datetime(2026, 10, 11, 17, tzinfo=timezone.utc)
    item = PostedItem(
        key="discovered-late",
        source="Circle",
        title="Circle stablecoin partnership",
        url="https://example.com/circle-partnership",
        published_at=datetime(2026, 4, 29, tzinfo=timezone.utc),
        posted_at=datetime(2026, 10, 10, 12, tzinfo=timezone.utc),
        relevance_score=70,
        score_reason="primary source",
    )

    message = format_weekly_digest([item], end=end)

    # Inclusion is based on when the item posted to Discord; the line label
    # makes its older source publication date explicit rather than implying it
    # was published during the digest week.
    assert "Posted items:** 1" in message
    assert "2026-10-04 → 2026-10-11" in message
    assert ("Published 2026-04-29 · Circle — [Circle stablecoin partnership]"
            "(<https://example.com/circle-partnership>)") in message


def test_weekly_digest_uses_posted_date_when_publication_date_is_unknown():
    end = datetime(2026, 10, 11, 17, tzinfo=timezone.utc)
    item = PostedItem(
        key="unknown-publication",
        source="Test Source",
        title="Undated source item",
        url="https://example.com/undated",
        published_at=None,
        posted_at=datetime(2026, 10, 10, 12, tzinfo=timezone.utc),
        relevance_score=40,
        score_reason="",
    )

    message = format_weekly_digest([item], end=end)

    assert "Posted 2026-10-10 · Test Source — [Undated source item]" in message


def test_empty_weekly_digest_is_explicit():
    end = datetime(2026, 9, 27, 17, tzinfo=timezone.utc)
    message = format_weekly_digest([], end=end)
    assert "Posted items:** 0" in message
    assert "No publishable items were posted" in message

def test_weekly_digest_includes_strategic_readthrough_for_partnerships():
    end = datetime(2026, 11, 8, 17, tzinfo=timezone.utc)
    events = [
        {
            "event_id": "evt-partnership",
            "event_type": "partnership",
            "summary": "Ripple and a major bank agreed to explore tokenized settlement services.",
            "significance": (
                "Strategic read-through: the bank could gain tokenization infrastructure and "
                "a new institutional distribution channel, while Ripple could gain access to "
                "bank clients. This may signal a future product rollout; no XRP usage or launch "
                "is confirmed."
            ),
            "status": "active",
            "evidence": [
                {
                    "published_at": "2026-11-06T12:00:00+00:00",
                    "title": "Bank and Ripple announce tokenization partnership",
                    "url": "https://example.com/partnership",
                }
            ],
        }
    ]

    message = format_weekly_digest([], end=end, intelligence_events=events)

    assert "Validated intelligence developments:** 1" in message
    assert "Strategic signals & partnership read-through" in message
    assert "Strategic read-through:" in message
    assert "bank could gain tokenization infrastructure" in message
    assert "https://example.com/partnership" in message
    assert "no XRP usage or launch is confirmed" in message


def test_weekly_digest_excludes_stale_or_out_of_window_intelligence():
    end = datetime(2026, 11, 8, 17, tzinfo=timezone.utc)
    events = [
        {
            "event_id": "evt-old",
            "event_type": "partnership",
            "summary": "Old partnership",
            "significance": "Old significance",
            "status": "active",
            "evidence": [
                {
                    "published_at": "2026-10-20T12:00:00+00:00",
                    "title": "Old partnership",
                    "url": "https://example.com/old",
                }
            ],
        },
        {
            "event_id": "evt-superseded",
            "event_type": "partnership",
            "summary": "Superseded partnership",
            "significance": "Superseded significance",
            "status": "superseded",
            "evidence": [
                {
                    "published_at": "2026-11-06T12:00:00+00:00",
                    "title": "Superseded partnership",
                    "url": "https://example.com/superseded",
                }
            ],
        },
    ]

    message = format_weekly_digest([], end=end, intelligence_events=events)

    assert "Validated intelligence developments:** 0" in message
    assert "Old partnership" not in message
    assert "Superseded partnership" not in message



def test_long_digest_splits_into_messages_without_losing_sections():
    """Live 2026-12-06: one 2,000-char message chopped 3 of 5 developments and all of 'What posted'."""
    from discord.digest import MAX_DIGEST_LENGTH, format_weekly_digest_parts
    end = datetime(2026, 12, 6, 17, tzinfo=timezone.utc)
    long_why = ("This move addresses a specific institutional friction: the requirement for federally "
                "regulated qualified custodians. ") * 6
    events = [{
        "event_id": f"evt-{n}", "event_type": "regulatory_action",
        "summary": f"Development number {n} " + "with a fairly long summary " * 8,
        "significance": long_why, "status": "active",
        "evidence": [{"published_at": f"2026-12-0{n}T12:00:00+00:00", "title": f"Source {n}",
                      "url": f"https://example.com/{n}"}],
    } for n in range(1, 6)]
    items = [PostedItem(key=f"k{n}", source="SEC", title=f"Posted headline {n}",
                        url=f"https://example.com/post/{n}", published_at=end,
                        posted_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
                        relevance_score=70, score_reason="primary source") for n in range(12)]
    parts = format_weekly_digest_parts(items, end=end, intelligence_events=events,
                                       scorecard_lines=["**Forecast scorecard (all-time):**"])
    assert len(parts) > 1
    assert all(len(part) <= MAX_DIGEST_LENGTH for part in parts)
    joined = "\n".join(parts)
    for n in range(1, 6):
        assert f"https://example.com/{n})" in joined
    assert "**Top posts this week:**" in joined
    assert sum(1 for line in joined.splitlines() if "https://example.com/post/" in line) == 8
    assert "…and 4 more news-feed posts." in joined
    assert parts[0].startswith("**XRP") or "Weekly Digest" in parts[0]
    assert "Forecast scorecard" in parts[0]


def test_clip_cuts_on_sentence_or_word_boundary():
    from discord.digest import _clip
    text = ("Kraken can compete for fund managers. This follows a strategic sequence seen with "
            "Ripple, which activated its own OCC-chartered National Trust Bank in October.")
    clipped = _clip(text, 60)
    assert clipped == "Kraken can compete for fund managers."
    longer = _clip(text, 100)
    assert longer.endswith("which\u2026") and len(longer) <= 100
    word_cut = _clip("alpha beta gamma delta epsilon zeta eta theta", 20)
    assert word_cut == "alpha beta gamma…"
    assert _clip("short", 20) == "short"


def test_top_posts_ranked_by_relevance():
    end = datetime(2026, 12, 6, 17, tzinfo=timezone.utc)
    items = [PostedItem(key=f"k{score}", source="S", title=f"Score {score}",
                        url=f"https://example.com/{score}", published_at=end,
                        posted_at=datetime(2026, 12, 1 + n, tzinfo=timezone.utc),
                        relevance_score=score, score_reason="") for n, score in enumerate([20, 90, 55])]
    message = format_weekly_digest(items, end=end)
    assert message.index("Score 90") < message.index("Score 55") < message.index("Score 20")


def test_clip_does_not_treat_abbreviations_as_sentence_ends():
    """Live 2026-12-07: digest ended a read-through on 'a total U.S.'"""
    from discord.digest import _clip
    text = ("This delay follows a November 10, 2026, FinCEN order designating MEXC as a primary "
            "money laundering concern. The pause could suggest a procedural hurdle or a legal "
            "challenge. While the immediate threat of a total U.S. ban has eased, the order stands "
            "and banks must keep screening for MEXC-linked transfers going forward.")
    clipped = _clip(text, 230)
    assert clipped.endswith("legal challenge.")
    assert not clipped.endswith("U.S.")
    assert _clip("Ripple Labs Inc. filed a brief today with the court and more words follow here", 30).endswith("…")


def test_messages_never_start_with_an_orphaned_indented_line():
    """Live 2026-12-07: a '  Source:' line opened message 2 and lost its indent."""
    from discord.digest import MAX_DIGEST_LENGTH, _pack
    lines = ["**Header**"]
    for n in range(8):
        lines += [f"• Item {n} " + "x" * 300, "  **Why it matters:** " + "y" * 300, f"  [Source: {n}](https://e.com/{n})"]
    parts = _pack(lines)
    assert len(parts) > 1
    assert all(len(p) <= MAX_DIGEST_LENGTH for p in parts)
    assert all(not p.startswith(" ") for p in parts)
    assert "\n".join(parts) == "\n".join(lines)
