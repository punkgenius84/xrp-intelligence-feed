"""Outage catch-up window and the Groq per-request token fit."""
from datetime import datetime, timedelta, timezone

from intelligence.catch_up import HEALTH_KEY, effective_max_age_days, record_run_health
from intelligence.llm.hosted import OpenAICompatibleProvider, fit_user_prompt
from intelligence.llm.prompts import SYSTEM_PROMPT

NOW = datetime(2026, 12, 13, 18, tzinfo=timezone.utc)
quiet = lambda *_: None  # noqa: E731


def test_normal_runs_keep_the_normal_window():
    state = {}
    assert effective_max_age_days(3, state, now=NOW, log=quiet) == 3  # first run ever
    record_run_health(state, [], attempted=2, now=NOW - timedelta(minutes=30))
    assert effective_max_age_days(3, state, now=NOW, log=quiet) == 3


def test_bot_offline_for_two_days_widens_the_window_to_cover_the_gap():
    state = {}
    record_run_health(state, [], attempted=1, now=NOW - timedelta(days=2))
    assert round(effective_max_age_days(3, state, now=NOW, log=quiet), 1) == 5.0


def test_ai_down_keeps_widening_until_it_answers_again():
    state = {}
    record_run_health(state, [], attempted=1, now=NOW - timedelta(days=4))
    failure = "cluster-1: all LLM providers unavailable: gemini returned HTTP 503"
    for hours in (72, 48, 24, 1):  # runs kept happening, AI kept failing
        record_run_health(state, [failure], attempted=1, now=NOW - timedelta(hours=hours))
    assert round(effective_max_age_days(3, state, now=NOW, log=quiet), 1) == 7.0
    assert state[HEALTH_KEY]["ai_down_since"]
    record_run_health(state, [], attempted=1, now=NOW)  # AI back
    assert effective_max_age_days(3, state, now=NOW + timedelta(minutes=30), log=quiet) == 3
    assert "ai_down_since" not in state[HEALTH_KEY]


def test_window_is_capped_and_disabled_cutoff_stays_disabled():
    state = {}
    record_run_health(state, [], attempted=0, now=NOW - timedelta(days=60))
    assert effective_max_age_days(3, state, now=NOW, log=quiet) == 14.0
    assert effective_max_age_days(0, state, now=NOW, log=quiet) == 0


def test_groq_requests_are_trimmed_to_fit_but_keep_their_structure():
    summary = "word " * 3000
    user = "\n".join(["ARTICLE METADATA (trusted by the application):", "source: Reuters",
                      "--- BEGIN UNTRUSTED ARTICLE ---", "TITLE: Big story", f"SUMMARY: {summary}",
                      "--- END UNTRUSTED ARTICLE ---", "HISTORY: " + "older item " * 800])
    out = fit_user_prompt(SYSTEM_PROMPT, user, 7800 - 1600)
    assert len(SYSTEM_PROMPT) + len(out) <= (7800 - 1600) * 3.6 + 10
    for marker in ("--- BEGIN UNTRUSTED ARTICLE ---", "--- END UNTRUSTED ARTICLE ---", "TITLE: Big story"):
        assert marker in out
    assert "[...]" in out
    short = "ARTICLE METADATA\nTITLE: t\nSUMMARY: s"
    assert fit_user_prompt(SYSTEM_PROMPT, short, 6200) == short


class _Session:
    def __init__(self):
        self.payloads = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.payloads.append(json)
        return type("R", (), {"status_code": 200, "headers": {},
                              "json": lambda self: {"choices": [{"message": {"content": "{}"}}]}})()


def test_capped_provider_sends_trimmed_prompt_output_cap_and_extras():
    session = _Session()
    provider = OpenAICompatibleProvider(name="groq", endpoint="https://x", api_key="k", model="openai/gpt-oss-120b",
                                        max_request_tokens=7800, max_output_tokens=1600,
                                        extra_payload={"reasoning_effort": "low"}, session=session,
                                        sleep=lambda s: None)
    provider.generate(system=SYSTEM_PROMPT, user="SUMMARY: " + "x " * 20000)
    sent = session.payloads[0]
    assert sent["max_tokens"] == 1600 and sent["reasoning_effort"] == "low"
    assert len(sent["messages"][1]["content"]) < 40000


def test_catch_up_widening_works_on_the_real_frozen_discord_settings():
    # Regression: main() used to assign to the frozen DiscordSettings, which crashed
    # the first run after an outage (FrozenInstanceError) - exactly when catch-up is needed.
    import dataclasses
    from discord.publisher import DiscordSettings
    from main import widen_for_catch_up

    settings = DiscordSettings("https://example.invalid/webhook", 3, True, max_age_days=3)
    assert dataclasses.is_dataclass(settings)
    import pytest
    with pytest.raises(dataclasses.FrozenInstanceError):
        settings.max_age_days = 5  # the old in-place assignment
    widened = widen_for_catch_up(settings, 5.5)
    assert widened.max_age_days == 5.5 and widened.webhook_url == settings.webhook_url
    assert settings.max_age_days != 5.5  # original untouched
    assert widen_for_catch_up(settings, None) is settings
    assert widen_for_catch_up(settings, 1) is settings  # never narrows
