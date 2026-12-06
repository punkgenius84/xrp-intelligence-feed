import pytest

from intelligence.llm.base import LLMInvalidResponse, LLMResponse, LLMUnavailable
from intelligence.llm.hosted import (FailoverProvider, OpenAICompatibleProvider,
                                     build_provider_from_env)


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeSession:
    def __init__(self, responses, models=None):
        self.responses = list(responses)
        self.calls = []
        self.models = models

    def get(self, url, headers=None, timeout=None):
        if self.models is None:
            return FakeResponse(500, {})
        return FakeResponse(200, {"data": [{"id": f"models/{m}"} for m in self.models]})

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        return self.responses.pop(0)


def ok(content, model="m"):
    return FakeResponse(200, {"model": model, "choices": [{"message": {"content": content}}]})


def make(session, **kw):
    return OpenAICompatibleProvider(
        name="gemini", endpoint="https://x.test", api_key="k", model="m",
        session=session, sleep=lambda s: None, clock=lambda: 0.0, **kw,
    )


def test_returns_content_and_requests_json_mode():
    session = FakeSession([ok('{"a": 1}')])
    result = make(session).generate(system="s", user="u", options={"temperature": 0})
    assert result.content == '{"a": 1}'
    assert result.model == "gemini:m"
    sent = session.calls[0]
    assert sent["json"]["response_format"] == {"type": "json_object"}
    assert sent["json"]["temperature"] == 0.0
    assert sent["headers"]["Authorization"] == "Bearer k"


def test_strips_markdown_code_fence():
    session = FakeSession([ok('```json\n{"a": 1}\n```')])
    assert make(session).generate(system="s", user="u").content == '{"a": 1}'


def test_retries_once_after_rate_limit_then_succeeds():
    waits = []
    session = FakeSession([FakeResponse(429, headers={"retry-after": "3"}), ok("{}")])
    provider = OpenAICompatibleProvider(
        name="groq", endpoint="https://x.test", api_key="k", model="m",
        session=session, sleep=waits.append, clock=lambda: 0.0,
    )
    assert provider.generate(system="s", user="u").content == "{}"
    assert 3.0 in waits


def test_http_error_is_unavailable_without_leaking_body():
    session = FakeSession([FakeResponse(500, {"secret": "x"})])
    with pytest.raises(LLMUnavailable, match="HTTP 500"):
        make(session).generate(system="s", user="u")


def test_missing_content_is_invalid_response():
    session = FakeSession([FakeResponse(200, {"choices": []})])
    with pytest.raises(LLMInvalidResponse):
        make(session).generate(system="s", user="u")


class Stub:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, 0

    def generate(self, **kw):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


def test_failover_moves_on_only_when_unavailable():
    first = Stub(error=LLMUnavailable("down"))
    second = Stub(result=LLMResponse(content="{}", model="groq"))
    assert FailoverProvider([first, second]).generate(system="s", user="u").model == "groq"


def test_failover_does_not_mask_bad_output():
    first = Stub(error=LLMInvalidResponse("bad"))
    second = Stub(result=LLMResponse(content="{}"))
    with pytest.raises(LLMInvalidResponse):
        FailoverProvider([first, second]).generate(system="s", user="u")
    assert second.calls == 0


def test_all_down_raises_unavailable():
    with pytest.raises(LLMUnavailable, match="all LLM providers"):
        FailoverProvider([Stub(error=LLMUnavailable("a")), Stub(error=LLMUnavailable("b"))]).generate(system="s", user="u")


@pytest.fixture(autouse=True)
def _fresh_model_cache():
    from intelligence.llm import hosted
    hosted._MODEL_LIST_CACHE.clear()
    yield
    hosted._MODEL_LIST_CACHE.clear()


def names(provider):
    return [p.name for p in provider.providers]


def test_env_builds_gemini_chain_then_groq_then_gemma(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("GROQ_API_KEY", "q")
    monkeypatch.delenv("GEMINI_MODELS", raising=False)
    session = FakeSession([], models=[
        "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3-flash-preview",
        "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemma-4-31b-it",
        "gemini-3.8-flash-tts",
    ])
    logs = []
    provider = build_provider_from_env(timeout=30, session=session, log=logs.append)
    assert names(provider) == [
        "gemini/gemini-3.8-flash", "gemini/gemini-3.6-flash",
        "gemini/gemini-3-flash-preview",  # suffixed id accepted when the bare id is missing
        "gemini/gemini-3.5-flash-lite", "gemini/gemini-3.1-flash-lite",
        "groq", "gemini/gemma-4-31b-it",
    ]
    assert any("gemma-4-26b-it not available" in line for line in logs)


def test_unlisted_models_still_tried_when_model_list_unavailable(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODELS", raising=False)
    provider = build_provider_from_env(timeout=30, session=FakeSession([], models=None), log=lambda _: None)
    assert names(provider)[0] == "gemini/gemini-3.8-flash"
    assert not any("gemma" in n for n in names(provider))


def test_gemini_models_override(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.5-flash-lite")
    provider = build_provider_from_env(timeout=30, session=FakeSession([], models=["gemini-3.5-flash-lite"]), log=lambda _: None)
    assert provider.name == "gemini/gemini-3.5-flash-lite"


def test_quota_429_without_retry_after_marks_model_spent_and_skips_it_next_time():
    session = FakeSession([FakeResponse(429, {})])
    provider = make(session)
    with pytest.raises(LLMUnavailable, match="HTTP 429"):
        provider.generate(system="s", user="u")
    with pytest.raises(LLMUnavailable, match="out of quota"):
        provider.generate(system="s", user="u")
    assert len(session.calls) == 1  # no second HTTP call


def test_chain_hands_off_when_first_model_runs_out():
    first = make(FakeSession([FakeResponse(429, {})]))
    second = make(FakeSession([ok("{}", model="lite")]))
    result = FailoverProvider([first, second]).generate(system="s", user="u")
    assert result.content == "{}"


def test_env_without_keys_raises(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(ValueError):
        build_provider_from_env(timeout=30)
