"""Tests for vision provider resolution and OpenAI-compatible request plumbing."""

import importlib
import json

import pytest

from blynky import config, vision


class _FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self.headers = {}
        self._payload = payload

    async def text(self):
        return self._payload


class _FakeSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    async def post(self, endpoint, headers=None, json=None, timeout=None):
        self.calls.append(
            {
                "endpoint": endpoint,
                "headers": headers,
                "json": json,
                "timeout": timeout,
            }
        )
        return self.response


def _reload_config(monkeypatch, env):
    for key in (
        "VISION_PROVIDER",
        "PROVIDER_PAUSE",
        "GEMINI_PAUSE",
        "OLLAMA_URL",
        "OLLAMA_MODEL",
        "GEMINI_URL",
        "GEMINI_MODEL",
        "GEMINI_API_KEY",
        "OPENAI_COMPAT_URL",
        "OPENAI_COMPAT_MODEL",
        "OPENAI_COMPAT_API_KEY",
    ):
        monkeypatch.setenv(key, "")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return importlib.reload(config)


@pytest.fixture(autouse=True)
def _restore_vision_config():
    yield
    importlib.reload(config)


def _resolved():
    return {
        "provider": config.VISION_PROVIDER,
        "url": config.VISION_URL,
        "model": config.VISION_MODEL,
        "api_key": config.VISION_API_KEY,
        "pause": config.VISION_PAUSE,
    }


def test_resolve_vision_provider_defaults_to_ollama(monkeypatch):
    _reload_config(monkeypatch, {})
    assert _resolved() == {
        "provider": "ollama",
        "url": "http://localhost:11434/v1",
        "model": "gemma4:e4b",
        "api_key": "",
        "pause": 0,
    }


def test_resolve_vision_provider_ollama_pause_precedence(monkeypatch):
    _reload_config(monkeypatch, {"PROVIDER_PAUSE": "1.5"})
    assert config.VISION_PAUSE == 1.5


def test_resolve_vision_provider_gemini(monkeypatch):
    _reload_config(
        monkeypatch,
        {
            "VISION_PROVIDER": "gemini",
            "GEMINI_API_KEY": "gem-secret",
            "GEMINI_PAUSE": "3.0",
            "PROVIDER_PAUSE": "1.0",
        },
    )
    assert _resolved() == {
        "provider": "gemini",
        "url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-3.5-flash-lite",
        "api_key": "gem-secret",
        "pause": 3.0,
    }


def test_resolve_vision_provider_gemini_requires_api_key(monkeypatch):
    with pytest.raises(SystemExit, match="GEMINI_API_KEY"):
        _reload_config(monkeypatch, {"VISION_PROVIDER": "gemini"})


def test_resolve_vision_provider_openai_compatible_with_key(monkeypatch):
    _reload_config(
        monkeypatch,
        {
            "VISION_PROVIDER": "openai-compatible",
            "OPENAI_COMPAT_URL": "https://api.groq.com/openai/v1",
            "OPENAI_COMPAT_MODEL": "qwen/qwen3.8-27b",
            "OPENAI_COMPAT_API_KEY": "gsk_test",
            "PROVIDER_PAUSE": "2.0",
        },
    )
    assert _resolved() == {
        "provider": "openai-compatible",
        "url": "https://api.groq.com/openai/v1",
        "model": "qwen/qwen3.8-27b",
        "api_key": "gsk_test",
        "pause": 2.0,
    }


def test_resolve_vision_provider_openai_compatible_without_key(monkeypatch):
    _reload_config(
        monkeypatch,
        {
            "VISION_PROVIDER": "openai-compatible",
            "OPENAI_COMPAT_URL": "http://localhost:8000/v1",
            "OPENAI_COMPAT_MODEL": "local-vl",
        },
    )
    assert _resolved() == {
        "provider": "openai-compatible",
        "url": "http://localhost:8000/v1",
        "model": "local-vl",
        "api_key": "",
        "pause": 0,
    }


@pytest.mark.parametrize(
    ("missing", "env"),
    [
        (
            "OPENAI_COMPAT_URL",
            {"VISION_PROVIDER": "openai-compatible", "OPENAI_COMPAT_MODEL": "m"},
        ),
        (
            "OPENAI_COMPAT_MODEL",
            {
                "VISION_PROVIDER": "openai-compatible",
                "OPENAI_COMPAT_URL": "http://x/v1",
            },
        ),
    ],
)
def test_resolve_vision_provider_openai_compatible_requires_url_and_model(
    monkeypatch, missing, env
):
    with pytest.raises(SystemExit, match=missing):
        _reload_config(monkeypatch, env)


def test_resolve_vision_provider_rejects_unknown_provider(monkeypatch):
    with pytest.raises(SystemExit, match="VISION_PROVIDER must be one of"):
        _reload_config(monkeypatch, {"VISION_PROVIDER": "anthropic"})


@pytest.mark.parametrize(
    ("api_key", "expected_headers"),
    [
        ("gsk_test", {"Authorization": "Bearer gsk_test"}),
        ("", {}),
    ],
)
async def test_describe_uses_active_vision_config(
    monkeypatch, api_key, expected_headers
):
    monkeypatch.setattr(config, "VISION_URL", "https://api.groq.com/openai/v1/")
    monkeypatch.setattr(config, "VISION_MODEL", "qwen/qwen3.8-27b")
    monkeypatch.setattr(config, "VISION_API_KEY", api_key)
    monkeypatch.setattr(config, "VISION_PAUSE", 0)

    payload = json.dumps(
        {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "summary": "A delivery person on the porch.",
                                "subjects": ["person"],
                                "details": [],
                                "people_count": 1,
                                "night": False,
                            }
                        )
                    }
                }
            ]
        }
    )
    session = _FakeSession(_FakeResponse(200, payload))

    result = await vision.describe(session, [b"fake-jpeg-bytes"])

    assert result == {
        "summary": "A delivery person on the porch.",
        "subjects": ["person"],
        "details": [],
        "people_count": 1,
        "night": False,
    }
    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["endpoint"] == "https://api.groq.com/openai/v1/chat/completions"
    assert call["headers"] == expected_headers
    assert call["json"]["model"] == "qwen/qwen3.8-27b"
