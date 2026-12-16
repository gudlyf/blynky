"""The settings screen: what it shows, what it saves, and what it refuses."""

import json
import os

import pytest

from blynky import config, settings


@pytest.fixture(autouse=True)
def clean_file():
    """Start and end every test with no settings saved."""
    settings.PATH.unlink(missing_ok=True)
    yield
    settings.PATH.unlink(missing_ok=True)


def _field(view, key):
    for group in view["groups"]:
        for field in group["fields"]:
            if field["key"] == key:
                return field
    raise KeyError(key)


async def test_lists_settings_without_secret_values(client, monkeypatch):
    monkeypatch.setitem(settings.ORIGINAL_ENV, "SMTP_PASSWORD", "hunter22")
    response = await client.get("/api/settings")
    assert response.status == 200
    body = await response.json()
    assert "hunter22" not in await response.text()
    password = _field(body, "SMTP_PASSWORD")
    assert password["set"] is True
    assert "value" not in password
    assert password["source"] == "environment"
    assert _field(body, "MAX_FRAMES")["source"] in ("default", "environment")
    assert body["restart"] is False


async def test_saves_to_the_file_and_asks_for_a_restart(client):
    response = await client.post(
        "/api/settings", json={"set": {"MAX_FRAMES": "3", "SCENE_MEMORY": "1"}}
    )
    body = await response.json()
    assert body["status"] == "ok", body
    frames = _field(body, "MAX_FRAMES")
    assert (frames["value"], frames["source"]) == ("3", "settings")
    assert body["restart"] is True
    assert settings.read() == {"MAX_FRAMES": "3", "SCENE_MEMORY": "1"}
    # Secrets can land in here, so nobody else on the machine reads it.
    assert settings.PATH.stat().st_mode & 0o077 == 0


async def test_reset_takes_a_setting_back_out(client):
    await client.post("/api/settings", json={"set": {"MAX_FRAMES": "3"}})
    response = await client.post("/api/settings", json={"reset": ["MAX_FRAMES"]})
    body = await response.json()
    assert body["status"] == "ok"
    assert settings.read() == {}
    assert _field(body, "MAX_FRAMES")["source"] != "settings"


async def test_empty_secret_leaves_it_alone(client):
    await client.post(
        "/api/settings",
        json={"set": {"AUTH_USER": "me", "AUTH_PASSWORD": "long-enough"}},
    )
    await client.post("/api/settings", json={"set": {"AUTH_PASSWORD": ""}})
    assert settings.read()["AUTH_PASSWORD"] == "long-enough"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"MAX_FRAMES": "four"}, "whole number"),
        ({"IDENTIFY_MIN_CONFIDENCE": "certain"}, "one of"),
        ({"SCENE_MEMORY": "yes"}, "on or off"),
        ({"NTFY_URL": "https://a\nB=1"}, "one line"),
        # Only config knows this one: it is two settings disagreeing.
        ({"AUTH_USER": "me"}, "AUTH_PASSWORD"),
        ({"LOCATION_TZ": "Cabin=Mars/Olympus"}, "not a time zone"),
    ],
)
async def test_refuses_what_config_would_not_start_with(client, changes, message):
    response = await client.post("/api/settings", json={"set": changes})
    body = await response.json()
    assert body["status"] == "error"
    assert message in body["message"]
    assert not settings.PATH.exists()


async def test_refuses_settings_it_does_not_manage(client):
    for payload in ({"set": {"DATA_DIR": "/"}}, {"reset": ["CREDFILE"]}):
        body = await (await client.post("/api/settings", json=payload)).json()
        assert body["status"] == "error"
    assert not settings.PATH.exists()


async def test_read_only_when_switched_off(client, monkeypatch):
    monkeypatch.setitem(settings.ORIGINAL_ENV, "SETTINGS_UI", "0")
    response = await client.post("/api/settings", json={"set": {"MAX_FRAMES": "3"}})
    assert response.status == 403
    assert (await client.post("/api/restart", json={})).status == 403
    assert (await (await client.get("/api/settings")).json())["editable"] is False


async def test_cross_site_save_is_refused(client):
    response = await client.post(
        "/api/settings",
        json={"set": {"MAX_FRAMES": "3"}},
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert response.status == 403
    assert not settings.PATH.exists()


async def test_file_is_not_served(client):
    await client.post("/api/settings", json={"set": {"MAX_FRAMES": "3"}})
    assert (await client.get("/media/settings.env")).status == 404


def test_file_wins_over_the_environment(tmp_path, monkeypatch):
    path = tmp_path / "settings.env"
    path.write_text(
        'MAX_FRAMES="2"\nOLLAMA_MODEL="a \\"quoted\\" one"\nDATA_DIR="/x"\n'
    )
    monkeypatch.setenv(settings.FILE_OVERRIDE, str(path))
    monkeypatch.setenv("MAX_FRAMES", "4")
    saved = (settings.PATH, settings.LOADED, settings.ORIGINAL_ENV)
    try:
        settings.apply(tmp_path)
        assert os.environ["MAX_FRAMES"] == "2"
        assert os.environ["OLLAMA_MODEL"] == 'a "quoted" one'
        # Only the settings the screen manages are read from the file.
        assert os.environ.get("DATA_DIR") != "/x"
        # A restart starts from the environment as it was, not as changed.
        assert settings.ORIGINAL_ENV["MAX_FRAMES"] == "4"
    finally:
        settings.PATH, settings.LOADED, settings.ORIGINAL_ENV = saved


def test_written_values_read_back_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "PATH", tmp_path / "settings.env")
    tricky = {"NTFY_URL": 'a "b" \\ c $HOME #x', "SMTP_PASSWORD": "p'w=#"}
    settings._write(tricky)
    assert settings.read() == tricky


LMSTUDIO = {
    "provider": "openai-compatible",
    "url": "http://box:1234/v1",
    "model": "qwen/qwen3.8-27b",
    "api_key": "lm-key",
}


async def _save_providers(client, listed, **extra):
    response = await client.post("/api/settings", json={"providers": listed, **extra})
    return await response.json()


async def test_saves_an_ordered_provider_list(client):
    body = await _save_providers(client, [LMSTUDIO, {"provider": "ollama"}])
    assert body["status"] == "ok", body
    listed = body["providers"]["list"]
    assert [(p["provider"], p["model"]) for p in listed] == [
        ("openai-compatible", "qwen/qwen3.8-27b"),
        ("ollama", "gemma4:e4b"),
    ]
    assert body["providers"]["source"] == "settings"
    assert [p["key_set"] for p in listed] == [True, False]
    assert "lm-key" not in json.dumps(body)


async def test_saves_each_providers_thinking(client):
    body = await _save_providers(
        client, [{**LMSTUDIO, "reasoning": "none"}, {"provider": "ollama"}]
    )
    assert body["status"] == "ok", body
    assert [p["reasoning"] for p in body["providers"]["list"]] == ["none", ""]
    assert body["providers"]["reasoning"] == ["none", "low", "medium", "high"]
    body = await _save_providers(client, [{**LMSTUDIO, "reasoning": "lots"}])
    assert body["status"] == "error"
    assert "reasoning must be one of" in body["message"]


async def test_reordering_keeps_each_key_with_its_provider(client):
    body = await _save_providers(client, [LMSTUDIO, {"provider": "ollama"}])
    first, second = body["providers"]["list"]
    # Sent back the way the browser does: ids, no keys, swapped.
    body = await _save_providers(
        client,
        [
            {"id": second["id"], "provider": "ollama"},
            {**LMSTUDIO, "id": first["id"], "api_key": ""},
        ],
    )
    assert [p["key_set"] for p in body["providers"]["list"]] == [False, True]
    saved = json.loads(settings.read()["VISION_PROVIDERS"])
    assert saved[1]["api_key"] == "lm-key"
    assert "api_key" not in saved[0]


async def test_clear_key(client):
    body = await _save_providers(client, [LMSTUDIO])
    entry = body["providers"]["list"][0]
    body = await _save_providers(
        client, [{**LMSTUDIO, "id": entry["id"], "api_key": "", "clear_key": True}]
    )
    assert body["providers"]["list"][0]["key_set"] is False


async def test_provider_list_replaces_single_provider_settings(client):
    settings._write({"VISION_PROVIDER": "ollama", "OLLAMA_MODEL": "old"})
    await _save_providers(client, [LMSTUDIO])
    assert set(settings.read()) == {"VISION_PROVIDERS"}


async def test_reset_providers(client):
    await _save_providers(client, [LMSTUDIO])
    body = await (
        await client.post("/api/settings", json={"reset_providers": True})
    ).json()
    assert body["status"] == "ok"
    assert settings.read() == {}
    assert body["providers"]["source"] != "settings"


@pytest.mark.parametrize(
    ("listed", "message"),
    [
        ([], "at least one"),
        ([{"provider": "skynet"}], "must be one of"),
        ([{"provider": "openai-compatible", "model": "m"}], "needs a URL"),
        ([{"provider": "gemini"}], "needs an API key"),
        ([{"provider": "ollama", "pause": "soon"}], "pause must be a number"),
        ([{"provider": "ollama", "model": "a\nb"}], "one line"),
        ([{"provider": "ollama"}] * 9, "At most"),
    ],
)
async def test_refuses_bad_provider_lists(client, listed, message):
    body = await _save_providers(client, listed)
    assert body["status"] == "error"
    assert message in body["message"]
    assert not settings.PATH.exists()


async def test_saves_each_providers_tasks(client):
    body = await _save_providers(
        client, [{**LMSTUDIO, "tasks": ["identify"]}, {"provider": "ollama"}]
    )
    assert body["status"] == "ok", body
    assert [p["tasks"] for p in body["providers"]["list"]] == [["identify"], []]
    assert body["providers"]["tasks"] == ["describe", "identify", "summarize", "scenes"]


async def test_provider_status(client):
    response = await client.get("/api/providers/status")
    body = await response.json()
    assert [p["label"] for p in body["providers"]] == [
        f"{p['provider']} {p['model']}" for p in config.VISION_PROVIDERS
    ]


async def test_provider_test_uses_the_saved_key(client, monkeypatch):
    from blynky import vision

    body = await _save_providers(client, [LMSTUDIO])
    saved = body["providers"]["list"][0]
    seen = {}

    async def fake_test(session, entry, image=None):
        seen.update(entry=entry, image=image)
        return {"ok": True, "seconds": 0.1, "reply": "hello"}

    monkeypatch.setattr(vision, "test", fake_test)
    response = await client.post(
        "/api/providers/test",
        json={
            "id": saved["id"],
            "provider": "openai-compatible",
            "url": "http://box:1234/v1",
            "model": "qwen/qwen3.8-27b",
        },
    )
    assert (await response.json())["reply"] == "hello"
    assert seen["entry"]["api_key"] == "lm-key"
    assert seen["image"] == b"still"


async def test_provider_test_refuses_a_bad_card(client):
    response = await client.post("/api/providers/test", json={"provider": "skynet"})
    body = await response.json()
    assert body["ok"] is False
    assert "must be one of" in body["error"]
