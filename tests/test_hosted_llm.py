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
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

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


def test_env_builds_gemini_then_groq(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("GROQ_API_KEY", "q")
    provider = build_provider_from_env(timeout=30)
    assert [p.name for p in provider.providers] == ["gemini", "groq"]


def test_env_without_keys_raises(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(ValueError):
        build_provider_from_env(timeout=30)
