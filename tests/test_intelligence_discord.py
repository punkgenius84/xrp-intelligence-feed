from discord.intelligence import format_intelligence_event
from dataclasses import replace

from intelligence.events import IntelligenceEvent
from intelligence.evidence import Evidence
from intelligence.llm.schemas import Claim


def make_event():
    return IntelligenceEvent(
        event_id="evt-1",
        event_type="regulatory_action",
        summary="A regulator announced an action involving a monitored company.",
        significance="The supplied source identifies a formal regulatory action.",
        entities=["Ripple", "SEC"],
        claims=[
            Claim(
                text="The source reports the action.",
                certainty="high",
                evidence=["source-1 title"],
            )
        ],
        conflicts=["Source A says planned; Source B says launched."],
        uncertainties=["Implementation timing is not established by the supplied material."],
        member_ids=["a", "b"],
        evidence=[
            Evidence(
                source_id="source-1",
                source="SEC",
                url="https://example.test/source-1",
                published_at="2026-10-01T00:00:00+00:00",
                title="Formal action",
                source_quality="primary",
            ),
            Evidence(
                source_id="source-2",
                source="Company",
                url="https://example.test/source-2",
                published_at="2026-10-01T01:00:00+00:00",
                title="Company response",
                source_quality="primary",
            ),
        ],
        model="test-model",
    )


def test_format_uses_compact_labels_and_clickable_source_titles():
    message = format_intelligence_event(make_event())
    assert "**Conflicting reports:**" in message
    assert "Source A says planned; Source B says launched." in message
    assert "**Sources:**" in message
    assert "Primary source · Formal action · 2026-10-01" in message
    assert "Primary source · Company response · 2026-10-01" in message
    assert "https://example.test/source-1" in message
    assert "https://example.test/source-2" in message
    assert "**Independent members:**" not in message


def test_format_is_bounded():
    event = replace(make_event(), summary="x" * 5000, significance="y" * 5000)
    message = format_intelligence_event(event)
    assert len(message) <= 2000


def test_format_does_not_add_unverified_content():
    message = format_intelligence_event(make_event())
    assert "therefore" not in message.lower()
    assert "likely" not in message.lower()
    assert "confirmed" not in message.lower()



def test_unknown_claim_certainty_is_not_rendered_as_a_confidence_label():
    event = replace(
        make_event(),
        claims=[
            Claim(
                text="The source reports a partnership.",
                certainty="unknown",
                evidence=["source title"],
            )
        ],
    )
    message = format_intelligence_event(event)
    assert "• The source reports a partnership." in message
    assert "[unknown]" not in message


def test_default_status_does_not_claim_event_is_active():
    message = format_intelligence_event(make_event())
    # "reported" is the default and no longer printed; it was noise on every post.
    assert "**Status:**" not in message
    assert "**Status:** active" not in message
    assert "**Status:** superseded" in format_intelligence_event(make_event(), status="superseded")


def test_renders_xrp_angle_and_next_moves_and_skips_headline_echo_claims():
    base = make_event()
    event = replace(
        base,
        xrp_angle="Competes with RLUSD for bank settlement.",
        next_moves=["Likely: OCC conditional approval | Confirms if: OCC release | Kills it if: withdrawal"],
        claims=[replace(base.claims[0], text=base.summary)] + list(base.claims[1:]),
    )
    message = format_intelligence_event(event)
    assert "**XRP angle:** Competes with RLUSD" in message
    assert "**Next probable moves (analyst forecast, not fact):**" in message
    assert "Likely: OCC conditional approval" in message


def test_partnership_uses_strategic_read_through_label():
    event = replace(make_event(), event_type="partnership")
    message = format_intelligence_event(event)
    assert "**Strategic read-through:**" in message
    assert "**Why it matters:**" not in message


def test_format_normalizes_legacy_list_significance_without_python_repr():
    event = replace(
        make_event(),
        significance=[
            "A new filing expands the institution's regulatory path.",
            "Together with prior infrastructure steps, this may indicate a bank-like strategy.",
        ],
    )
    message = format_intelligence_event(event)
    assert "A new filing expands the institution's regulatory path." in message
    assert "bank-like strategy." in message
    assert "['" not in message



def test_secondary_evidence_is_labeled_as_reporting_not_primary():
    event = make_event()
    event.evidence[1] = replace(event.evidence[1], source_quality="secondary")
    message = format_intelligence_event(event)
    assert "Independent reporting · Company response" in message


def test_long_event_fits_discord_limit_and_never_loses_source_links():
    google = "https://news.google.com/rss/articles/" + "CBMi" + "x" * 240 + "?oc=5"
    long_sentence = "Circle is expanding regional distribution for USDC into African corridors. "
    base = make_event()
    event = replace(
        base,
        summary="Luno has partnered with Circle to explore the role of USDC in Africa. " * 3,
        significance=long_sentence * 20,
        xrp_angle="Deepening USDC liquidity competes with XRP as a bridge asset. " * 6,
        next_moves=[f"Likely: move {i} " + "y" * 250 + " | Confirms if: a | Kills it if: b" for i in range(3)],
        claims=[Claim(text=f"Claim number {i} " + "z" * 200, certainty="high", evidence=["source title"]) for i in range(4)],
        uncertainties=["The source does not provide production volumes " + "w" * 150] * 3,
        evidence=[
            replace(base.evidence[0], url=google, title="T" * 200),
            replace(base.evidence[1], url=google + "2", title="U" * 200),
        ],
    )
    message = format_intelligence_event(event)
    assert len(message) <= 2000
    assert google in message and google + "2" in message  # links always survive
    assert "**Sources:**" in message
    for line in message.splitlines():
        assert line.strip() not in {"•", "• *"}  # no half-built bullets
    why = next(line for line in message.splitlines() if line.startswith("**Why it matters:**"))
    assert why.endswith(".") or why.endswith("…")  # trimmed on a sentence/word boundary


def test_storyline_line_renders_after_summary_only_when_there_is_history():
    base = make_event()
    linked = replace(base, storyline="Post-quantum crypto security",
                     storyline_recap="development #4 since Dec 1. Earlier: Ripple quantum-safe push (Dec 4)")
    message = format_intelligence_event(linked)
    lines = message.splitlines()
    assert lines[2].startswith("**Storyline:** Post-quantum crypto security: development #4")
    fresh = replace(base, storyline="Post-quantum crypto security", storyline_recap="")
    assert "**Storyline:**" not in format_intelligence_event(fresh)


def test_tracking_parameters_are_stripped_from_links():
    from discord.intelligence import _strip_tracking
    url = "https://cointelegraph.com/news/x?utm_source=rss_feed&utm_medium=rss&utm_campaign=rss_partner_inbound"
    assert _strip_tracking(url) == "https://cointelegraph.com/news/x"
    assert _strip_tracking("https://example.com/a?id=5&utm_source=x") == "https://example.com/a?id=5"
    assert _strip_tracking("https://example.com/a") == "https://example.com/a"


def test_scorecard_lines_render_near_top():
    event = replace(make_event(), forecast_resolutions=["✅ Confirms our Dec 5 call (Likely): Binance publishes reserves"])
    lines = format_intelligence_event(event).splitlines()
    assert lines[2] == "**Scorecard:**"
    assert lines[3].startswith("• ✅ Confirms our Dec 5 call")
