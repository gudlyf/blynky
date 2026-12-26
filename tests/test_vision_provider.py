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
        "VISION_PROVIDERS",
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


def test_resolve_vision_provider_gemini(monkeypatch, caplog):
    with caplog.at_level("WARNING", logger="blynky.providers"):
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
    assert any(
        "deprecated" in record.message and "openai-compatible" in record.message
        for record in caplog.records
    )


def test_vision_providers_gemini_warns_deprecated(monkeypatch, caplog):
    with caplog.at_level("WARNING", logger="blynky.providers"):
        _reload_config(
            monkeypatch,
            {
                "VISION_PROVIDERS": json.dumps(
                    [{"provider": "gemini", "api_key": "gem-secret"}]
                ),
            },
        )
    assert config.VISION_PROVIDERS[0]["provider"] == "gemini"
    assert any(
        "deprecated" in record.message and "openai-compatible" in record.message
        for record in caplog.records
    )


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
    monkeypatch.setattr(
        config,
        "VISION_PROVIDERS",
        [
            {
                "id": "one",
                "provider": "openai-compatible",
                "url": "https://api.groq.com/openai/v1/",
                "model": "qwen/qwen3.8-27b",
                "api_key": api_key,
                "pause": 0,
            }
        ],
    )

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
        "background": None,
    }
    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["endpoint"] == "https://api.groq.com/openai/v1/chat/completions"
    assert call["headers"] == expected_headers
    assert call["json"]["model"] == "qwen/qwen3.8-27b"


def _reply(summary):
    content = json.dumps({"summary": summary, "subjects": [], "people_count": 0})
    return json.dumps({"choices": [{"message": {"content": content}}]})


class _ByEndpoint:
    """A session whose answer depends on which provider is asked."""

    def __init__(self, answers):
        self.answers = answers
        self.asked = []

    async def post(self, endpoint, headers=None, json=None, timeout=None):
        self.asked.append((endpoint, json["model"], headers))
        answer = self.answers[endpoint]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _two(monkeypatch, cooldown=300):
    monkeypatch.setattr(config, "VISION_FAILOVER_COOLDOWN", cooldown)
    monkeypatch.setattr(config, "VISION_MAX_RETRIES", 2)
    monkeypatch.setattr(config, "VISION_RETRY_DELAY", 0)
    monkeypatch.setattr(
        config,
        "VISION_PROVIDERS",
        [
            {
                "id": "a",
                "provider": "openai-compatible",
                "url": "http://first/v1",
                "model": "big",
                "api_key": "",
                "pause": 0,
            },
            {
                "id": "b",
                "provider": "gemini",
                "url": "http://second/v1",
                "model": "small",
                "api_key": "k",
                "pause": 0,
            },
        ],
    )


FIRST = "http://first/v1/chat/completions"
SECOND = "http://second/v1/chat/completions"


async def test_first_provider_answers(monkeypatch):
    _two(monkeypatch)
    session = _ByEndpoint({FIRST: _FakeResponse(200, _reply("from first"))})
    result = await vision.describe(session, [b"jpeg"])
    assert result["summary"] == "from first"
    assert [e for e, _, _ in session.asked] == [FIRST]


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionRefusedError("refused"),
        TimeoutError(),
        _FakeResponse(500, "boom"),
        _FakeResponse(503, "busy"),
        # Answered, but with nothing usable in it.
        _FakeResponse(200, json.dumps({"choices": [{"message": {"content": ""}}]})),
    ],
)
async def test_fails_over_to_the_next_provider(monkeypatch, failure):
    _two(monkeypatch)
    session = _ByEndpoint(
        {FIRST: failure, SECOND: _FakeResponse(200, _reply("from second"))}
    )
    result = await vision.describe(session, [b"jpeg"])
    assert result["summary"] == "from second"
    # Not retried: there was somewhere else to go.
    assert [e for e, _, _ in session.asked] == [FIRST, SECOND]
    # Each provider gets its own model and key.
    assert session.asked[1][1:] == ("small", {"Authorization": "Bearer k"})
    assert vision.last_model() == "small"


async def test_last_provider_still_retries(monkeypatch):
    _two(monkeypatch)
    session = _ByEndpoint(
        {FIRST: _FakeResponse(500, "x"), SECOND: _FakeResponse(503, "busy")}
    )
    assert await vision.describe(session, [b"jpeg"]) is None
    assert [e for e, _, _ in session.asked] == [FIRST, SECOND, SECOND, SECOND]


async def test_failed_provider_is_skipped_for_a_while(monkeypatch):
    _two(monkeypatch)
    session = _ByEndpoint(
        {
            FIRST: ConnectionRefusedError("refused"),
            SECOND: _FakeResponse(200, _reply("ok")),
        }
    )
    await vision.describe(session, [b"jpeg"])
    await vision.describe(session, [b"jpeg"])
    assert [e for e, _, _ in session.asked] == [FIRST, SECOND, SECOND]


async def test_unusable_reply_does_not_bench_a_provider(monkeypatch):
    _two(monkeypatch)
    empty = json.dumps({"choices": [{"message": {"content": ""}}]})
    session = _ByEndpoint(
        {FIRST: _FakeResponse(200, empty), SECOND: _FakeResponse(200, _reply("ok"))}
    )
    await vision.describe(session, [b"jpeg"])
    await vision.describe(session, [b"jpeg"])
    assert [e for e, _, _ in session.asked] == [FIRST, SECOND, FIRST, SECOND]


async def test_all_cooling_down_are_tried_anyway(monkeypatch):
    _two(monkeypatch)
    down = ConnectionRefusedError("refused")
    session = _ByEndpoint({FIRST: down, SECOND: down})
    assert await vision.describe(session, [b"jpeg"]) is None
    session.answers[FIRST] = _FakeResponse(200, _reply("back"))
    result = await vision.describe(session, [b"jpeg"])
    assert result["summary"] == "back"


def test_resolve_list(monkeypatch):
    _reload_config(
        monkeypatch,
        {
            "PROVIDER_PAUSE": "1",
            "VISION_PROVIDERS": json.dumps(
                [
                    {
                        "provider": "openai-compatible",
                        "url": "http://box:1234/v1",
                        "model": "qwen/qwen3.8-27b",
                    },
                    {"provider": "ollama", "pause": 0},
                ]
            ),
            # Ignored once there is a list.
            "VISION_PROVIDER": "gemini",
        },
    )
    assert [
        (p["provider"], p["url"], p["model"], p["pause"])
        for p in (config.VISION_PROVIDERS)
    ] == [
        ("openai-compatible", "http://box:1234/v1", "qwen/qwen3.8-27b", 1.0),
        ("ollama", "http://localhost:11434/v1", "gemma4:e4b", 0.0),
    ]
    assert config.VISION_MODEL == "qwen/qwen3.8-27b"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("not json", "JSON list"),
        ("[]", "at least one"),
        ('[{"provider": "skynet"}]', "must be one of"),
        ('[{"provider": "openai-compatible", "url": "http://x/v1"}]', "needs a model"),
        ('[{"provider": "gemini"}]', "needs an API key"),
        ('[{"provider": "ollama", "url": "ftp://x"}]', "http://"),
    ],
)
def test_resolve_list_refuses(monkeypatch, value, message):
    with pytest.raises(SystemExit, match=message):
        _reload_config(monkeypatch, {"VISION_PROVIDERS": value})


async def test_reasoning_is_sent_only_when_set(monkeypatch):
    _two(monkeypatch)
    config.VISION_PROVIDERS[0]["reasoning"] = "none"
    bodies = []

    class _Session(_ByEndpoint):
        async def post(self, endpoint, headers=None, json=None, timeout=None):
            bodies.append(json)
            return await super().post(endpoint, headers, json, timeout)

    empty = json.dumps({"choices": [{"message": {"content": ""}}]})
    session = _Session(
        {FIRST: _FakeResponse(200, empty), SECOND: _FakeResponse(200, _reply("ok"))}
    )
    await vision.describe(session, [b"jpeg"])
    assert bodies[0]["reasoning_effort"] == "none"
    assert "reasoning_effort" not in bodies[1]


async def test_identification_says_why_a_reply_was_empty(monkeypatch, caplog):
    _two(monkeypatch)
    out_of_tokens = json.dumps(
        {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}
    )
    session = _ByEndpoint(
        {FIRST: _FakeResponse(200, out_of_tokens), SECOND: _FakeResponse(503, "")}
    )
    monkeypatch.setattr(config, "VISION_MAX_RETRIES", 0)
    assert await vision.identify(session, [b"jpeg"], [("Ann", b"ref")]) is None
    assert "identification ran out of tokens" in caplog.text


def test_resolve_list_reasoning(monkeypatch):
    _reload_config(
        monkeypatch,
        {
            "VISION_PROVIDERS": json.dumps(
                [{"provider": "ollama", "reasoning": "None"}, {"provider": "ollama"}]
            )
        },
    )
    assert [p["reasoning"] for p in config.VISION_PROVIDERS] == ["none", ""]
    from blynky import providers

    assert '"reasoning":"none"' in providers.dump(config.VISION_PROVIDERS)
    with pytest.raises(SystemExit, match="reasoning must be one of"):
        _reload_config(
            monkeypatch,
            {"VISION_PROVIDERS": '[{"provider": "ollama", "reasoning": "lots"}]'},
        )


async def test_tasks_limit_which_providers_are_asked(monkeypatch):
    _two(monkeypatch)
    config.VISION_PROVIDERS[0]["tasks"] = ["identify"]
    session = _ByEndpoint({SECOND: _FakeResponse(200, _reply("small did it"))})
    result = await vision.describe(session, [b"jpeg"])
    assert result["summary"] == "small did it"
    assert [e for e, _, _ in session.asked] == [SECOND]


async def test_a_task_nobody_takes_goes_to_everyone(monkeypatch):
    _two(monkeypatch)
    for provider in config.VISION_PROVIDERS:
        provider["tasks"] = ["identify"]
    session = _ByEndpoint({FIRST: _FakeResponse(200, _reply("first"))})
    assert (await vision.describe(session, [b"jpeg"]))["summary"] == "first"


async def test_status_counts_answers_failures_and_cooldown(monkeypatch):
    _two(monkeypatch)
    session = _ByEndpoint(
        {FIRST: _FakeResponse(500, "boom"), SECOND: _FakeResponse(200, _reply("ok"))}
    )
    await vision.describe(session, [b"jpeg"])
    first, second = vision.status()
    assert (first["failed"], first["answered"]) == (1, 0)
    assert first["last_error"] == "HTTP 500"
    assert first["cooling_down"] > 0
    assert (second["answered"], second["cooling_down"]) == (1, 0)
    assert second["last_ok"]
    assert vision.stats()["a"][1]["by_task"] == {"describe:failed": 1}


async def test_recovery_is_reported_once_after_an_outage(monkeypatch):
    _two(monkeypatch)
    down = ConnectionRefusedError("refused")
    session = _ByEndpoint({FIRST: down, SECOND: down})
    assert await vision.describe(session, [b"jpeg"]) is None
    assert vision.take_recovery() is False
    session.answers[SECOND] = _FakeResponse(200, _reply("back"))
    await vision.describe(session, [b"jpeg"])
    assert vision.take_recovery() is True
    assert vision.take_recovery() is False


async def test_an_unusable_reply_is_not_an_outage(monkeypatch):
    _two(monkeypatch)
    empty = json.dumps({"choices": [{"message": {"content": ""}}]})
    session = _ByEndpoint(
        {FIRST: _FakeResponse(200, empty), SECOND: _FakeResponse(200, empty)}
    )
    await vision.describe(session, [b"jpeg"])
    session.answers[FIRST] = _FakeResponse(200, _reply("fine"))
    await vision.describe(session, [b"jpeg"])
    assert vision.take_recovery() is False


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (
            _FakeResponse(
                200, json.dumps({"choices": [{"message": {"content": "A yard."}}]})
            ),
            {"ok": True, "reply": "A yard."},
        ),
        (
            ConnectionRefusedError("no"),
            {"ok": False, "error": "Unreachable, or timed out."},
        ),
        (_FakeResponse(401, "bad key"), {"ok": False, "error": "HTTP 401: bad key"}),
        (
            _FakeResponse(
                200,
                json.dumps(
                    {
                        "choices": [
                            {"message": {"content": ""}, "finish_reason": "length"}
                        ]
                    }
                ),
            ),
            {"ok": False},
        ),
    ],
)
async def test_test_reports_plainly(monkeypatch, answer, expected):
    _two(monkeypatch)
    session = _ByEndpoint({FIRST: answer})
    result = await vision.test(session, config.VISION_PROVIDERS[0], b"jpeg")
    for key, value in expected.items():
        assert result[key] == value
    if not result["ok"] and "length" in result.get("error", ""):
        assert "Thinking" in result["error"]
    # A test is not traffic: no counts, no cooldown.
    assert vision.status()[0]["requests"] == 0
    assert vision.status()[0]["cooling_down"] == 0


def test_resolve_list_tasks(monkeypatch):
    _reload_config(
        monkeypatch,
        {
            "VISION_PROVIDERS": json.dumps(
                [
                    {"provider": "ollama", "tasks": ["Scenes", "describe"]},
                    {
                        "provider": "ollama",
                        "id": "x",
                        "tasks": list(("describe", "identify", "summarize", "scenes")),
                    },
                ]
            )
        },
    )
    assert [p["tasks"] for p in config.VISION_PROVIDERS] == [["describe", "scenes"], []]
    with pytest.raises(SystemExit, match="tasks must be among"):
        _reload_config(
            monkeypatch,
            {"VISION_PROVIDERS": '[{"provider": "ollama", "tasks": ["dance"]}]'},
        )
