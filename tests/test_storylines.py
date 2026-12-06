from dataclasses import replace
from datetime import datetime, timezone

from intelligence.storylines import format_storyline_context, record_storyline_event, storyline_slug

NOW = datetime(2026, 12, 6, tzinfo=timezone.utc)


def test_quantum_week_chains_across_different_companies():
    lines = {}
    name = "Post-quantum crypto security"
    assert record_storyline_event(lines, name, event_id="a", summary="Anthropic publishes quantum research on ECDSA.", date="2026-12-01") == ""
    record_storyline_event(lines, name, event_id="b", summary="Coinbase and Bitget urge testing of cryptographic defenses.", date="2026-12-01")
    record_storyline_event(lines, name, event_id="c", summary="Ripple CEO says firm moving faster to make XRP quantum-safe.", date="2026-12-04")
    recap = record_storyline_event(
        lines, "post-quantum  crypto SECURITY", event_id="d",  # same storyline despite casing/spacing
        summary="Binance launches $10 million program for AI-driven encryption threats.", date="2026-12-05",
    )
    assert len(lines) == 1
    assert recap.startswith("development #4 since Dec 1.")
    assert "Ripple CEO says firm moving faster" in recap and "(Dec 4)" in recap
    assert "Anthropic" not in recap  # only the two most recent earlier developments


def test_recording_the_same_event_twice_does_not_double_count():
    lines = {}
    record_storyline_event(lines, "MEXC sanctions pressure", event_id="x", summary="FinCEN designates MEXC.", date="2026-11-10")
    first = record_storyline_event(lines, "MEXC sanctions pressure", event_id="y", summary="FinCEN delays MEXC ban.", date="2026-12-04")
    again = record_storyline_event(lines, "MEXC sanctions pressure", event_id="y", summary="FinCEN delays MEXC ban.", date="2026-12-04")
    assert first == again
    assert len(lines[storyline_slug("MEXC sanctions pressure")]["events"]) == 2


def test_context_lists_active_storylines_and_hides_stale_ones():
    lines = {}
    record_storyline_event(lines, "Bank stablecoin payment rails", event_id="p", summary="PNC adds USDC payments via Coinbase.", date="2026-12-03")
    record_storyline_event(lines, "Old forgotten saga", event_id="o", summary="Something long ago.", date="2026-08-01")
    context = format_storyline_context(lines, now=NOW)
    assert '"Bank stablecoin payment rails"' in context
    assert "Old forgotten saga" not in context
    assert format_storyline_context({}, now=NOW) == ""


def test_empty_name_is_ignored():
    lines = {}
    assert record_storyline_event(lines, "  ", event_id="z", summary="s", date="2026-12-01") == ""
    assert lines == {}


def test_reused_storyline_must_share_a_distinctive_word():
    from intelligence.storylines import storyline_fits
    lines = {}
    record_storyline_event(lines, "Post-quantum crypto security", event_id="q",
                           summary="Binance migrates cold wallets for quantum safety.", date="2026-12-05")
    tbill = "Analysts say crypto sell-offs are unlikely to impact the $7 trillion Treasury bill market."
    assert not storyline_fits(lines, "Post-quantum crypto security", tbill)  # real live mistake
    assert storyline_fits(lines, "Post-quantum crypto security",
                          "Developers accelerate quantum-resistant signature roadmaps to 2027.")
    assert storyline_fits(lines, "Brand new theme", tbill)  # new names always accepted
