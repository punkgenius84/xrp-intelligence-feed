from datetime import datetime, timedelta, timezone

from intelligence.forecasts import (apply_resolutions, expire_forecasts, format_scorecard,
                                    open_forecast_context, parse_move, record_forecasts,
                                    resolution_lines)

T0 = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
MOVE = ("Likely: Binance publishes updated proof of reserves reflecting the new cold-wallet migration"
        " | Confirms if: Binance releases an onchain reserve audit with new cold addresses"
        " | Kills it if: Cold-wallet balances remain stationary on legacy addresses")


def test_parse_move_reads_likelihood_and_signals():
    parsed = parse_move(MOVE)
    assert parsed["likelihood"] == "Likely"
    assert parsed["call"].startswith("Binance publishes updated proof of reserves")
    assert parsed["confirm"].startswith("Binance releases an onchain reserve audit")
    assert parsed["kill"].startswith("Cold-wallet balances remain stationary")
    assert parse_move("Long shot: Something wild")["likelihood"] == "Long shot"


def test_related_open_call_is_offered_then_confirmed():
    state = {}
    [fid] = record_forecasts(state, event_id="evt-binance", moves=[MOVE], entities=["Binance"],
                             made_at=T0.isoformat())
    later = T0 + timedelta(days=2)
    news = "Binance publishes new proof of reserves audit showing cold wallets moved to fresh addresses"
    context, offered = open_forecast_context(state, news, now=later)
    assert offered == [fid] and f"[{fid}]" in context and "Confirms if:" in context
    applied = apply_resolutions(state, [{"forecast_id": fid, "outcome": "confirmed", "reason": "Audit published."}],
                                offered=offered, event_id="evt-por", now=later)
    assert state["forecasts"][fid]["status"] == "confirmed"
    assert resolution_lines(applied) == [
        "✅ Confirms our Dec 5 call (Likely): Binance publishes updated proof of reserves reflecting the new cold-wallet migration"
    ]


def test_unrelated_news_and_fresh_calls_are_not_offered():
    state = {}
    record_forecasts(state, event_id="e", moves=[MOVE], entities=["Binance"], made_at=T0.isoformat())
    assert open_forecast_context(state, "SEC approves new XRP ETF listing standard", now=T0 + timedelta(days=1))[1] == []
    # The story that produced the call cannot settle it a moment later.
    assert open_forecast_context(state, "Binance proof of reserves cold wallets", now=T0 + timedelta(hours=1))[1] == []


def test_verdicts_for_ids_not_offered_or_bad_outcomes_are_ignored():
    state = {}
    [fid] = record_forecasts(state, event_id="e", moves=[MOVE], entities=["Binance"], made_at=T0.isoformat())
    assert apply_resolutions(state, [{"forecast_id": fid, "outcome": "confirmed"}], offered=[], event_id="x") == []
    assert apply_resolutions(state, [{"forecast_id": fid, "outcome": "maybe"}], offered=[fid], event_id="x") == []
    assert apply_resolutions(state, [{"forecast_id": "fc-invented", "outcome": "killed"}], offered=["fc-invented"], event_id="x") == []
    assert state["forecasts"][fid]["status"] == "open"


def test_expiry_and_scorecard_counts_expired_as_misses():
    state = {}
    [a] = record_forecasts(state, event_id="a", moves=["Likely: A happens | Confirms if: A | Kills it if: no A"],
                           entities=["X"], made_at=T0.isoformat())
    [b] = record_forecasts(state, event_id="b", moves=["Likely: B happens"], entities=["X"],
                           made_at=(T0 - timedelta(days=60)).isoformat())
    record_forecasts(state, event_id="c", moves=["Possible: C happens"], entities=["X"], made_at=T0.isoformat())
    apply_resolutions(state, [{"forecast_id": a, "outcome": "confirmed"}], offered=[a], event_id="z", now=T0)
    assert expire_forecasts(state, now=T0) == 1 and state["forecasts"][b]["status"] == "expired"
    lines = format_scorecard(state)
    assert lines[0] == "**Forecast scorecard (all-time):**"
    assert "• Likely: 1 confirmed, 0 killed, 1 expired, 0 open (50% hit)" in lines
    assert "• Possible: 0 confirmed, 0 killed, 0 expired, 1 open (no results yet)" in lines
    assert format_scorecard({}) == []


def test_backfill_seeds_once_and_skips_superseded():
    from intelligence.forecasts import backfill_forecasts
    state = {"events": {
        "evt-a": {"status": "active", "updated_at": "2026-12-05T10:00:00+00:00",
                  "entities": ["Ripple"], "next_moves": [
                      "Likely: Ripple files a reply brief | Confirms if: brief on docket | Kills it if: settlement"]},
        "evt-b": {"status": "superseded", "updated_at": "2026-12-05T10:00:00+00:00",
                  "entities": ["X"], "next_moves": ["Possible: X does Y | Confirms if: a | Kills it if: b"]},
        "evt-c": {"status": "stale", "updated_at": "2026-12-04T10:00:00+00:00", "entities": []},
    }}
    assert backfill_forecasts(state) == 1
    (fc,) = state["forecasts"].values()
    assert fc["event_id"] == "evt-a" and fc["made_at"] == "2026-12-05T10:00:00+00:00"
    assert fc["status"] == "open"
    # second call is a no-op
    assert backfill_forecasts(state) == 0
    assert len(state["forecasts"]) == 1
    # empty store still leaves the key so it never re-runs
    empty = {"events": {}}
    assert backfill_forecasts(empty) == 0 and empty["forecasts"] == {}


def test_stale_items_skipped_unless_tied_to_history():
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from intelligence.pipeline import skip_stale_without_history
    now = datetime(2026, 12, 6, 20, tzinfo=timezone.utc)
    old = now - timedelta(days=5)

    def item(title, when, summary=""):
        return SimpleNamespace(title=title, summary=summary, published_at=when,
                               collected_at=None, relevance_score=50, source="x")

    fresh = item("Luno partners with Circle", now - timedelta(hours=2))
    stale_plain = item("Paribu and Circle Sign MOU to Explore USDC Access", old)
    stale_history = item("DBS and Circle Expand Institutional Access to USDC", old)
    undated = item("Undated official notice", None)
    state = {"forecasts": {"fc-1": {
        "status": "open", "event_id": "evt-x", "made_at": (now - timedelta(days=2)).isoformat(),
        "likelihood": "Likely", "entities": ["Christian Larsen"],
        "call": "Ripple and Christian Larsen file a reply brief", "confirm": "reply brief on docket",
        "kill": "settlement"}}}
    stale_forecast = item("Christian Larsen reply brief filed", old, "reply brief on the docket")

    kept, skipped = skip_stale_without_history(
        [fresh, stale_plain, stale_history, undated, stale_forecast], 3, state, now=now)
    assert kept == [fresh, stale_history, undated, stale_forecast]
    assert skipped == [stale_plain]
    # disabled when max age is 0
    assert skip_stale_without_history([stale_plain], 0, state, now=now) == ([stale_plain], [])
