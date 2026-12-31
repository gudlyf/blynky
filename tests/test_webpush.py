"""Web Push subscription storage, env gating, and HTTP endpoints."""

from unittest.mock import MagicMock

import pytest
from pywebpush import WebPushException

from blynky import config, notify, webpush

SAMPLE_SUB = {
    "endpoint": "https://fcm.googleapis.com/fcm/send/abc123",
    "keys": {
        "p256dh": "BTestPublicKey",
        "auth": "TestAuthSecret",
    },
}


@pytest.fixture(autouse=True)
def reset_webpush(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WEBPUSH_STATE", tmp_path / "webpush.json")
    monkeypatch.setattr(config, "NTFY_URL", "")
    monkeypatch.setattr(config, "VAPID_PUBLIC_KEY", "")
    monkeypatch.setattr(config, "VAPID_PRIVATE_KEY", "")
    monkeypatch.setattr(config, "VAPID_SUBJECT", "")
    monkeypatch.setattr(webpush, "_subscriptions", [])
    monkeypatch.setattr(notify, "_paused_until", None)


def test_configured_requires_both_keys(monkeypatch):
    assert not webpush.configured()
    monkeypatch.setattr(config, "VAPID_PUBLIC_KEY", "pub")
    assert not webpush.configured()
    monkeypatch.setattr(config, "VAPID_PRIVATE_KEY", "priv")
    assert webpush.configured()
    assert notify.configured()
    assert notify.status()["configured"] is True
    assert notify.status()["webpush"] is True
    assert notify.status()["ntfy"] is False


async def test_subscribe_persists_and_deduplicates():
    await webpush.subscribe(SAMPLE_SUB)
    await webpush.subscribe(SAMPLE_SUB)
    assert len(webpush.subscriptions()) == 1

    webpush._subscriptions.clear()
    await webpush.load()
    assert webpush.subscriptions() == [SAMPLE_SUB]

    assert await webpush.unsubscribe(SAMPLE_SUB["endpoint"]) is True
    assert webpush.subscriptions() == []
    assert await webpush.unsubscribe(SAMPLE_SUB["endpoint"]) is False


async def test_subscribe_rejects_invalid():
    with pytest.raises(ValueError):
        await webpush.subscribe({"endpoint": "http://insecure.example/x", "keys": {}})
    with pytest.raises(ValueError):
        await webpush.subscribe(
            {"endpoint": "https://example.com", "keys": {"auth": "a"}}
        )
    with pytest.raises(ValueError):
        await webpush.subscribe(
            {
                "endpoint": "https://evil.example/push/123",
                "keys": {"p256dh": "pub", "auth": "sec"},
            }
        )


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://fcm.googleapis.com/fcm/send/abc",
        "https://updates.push.services.mozilla.com/wpush/v2/abc",
        "https://web.push.apple.com/abc",
        "https://wns2-bl2p.notify.windows.com/w/?token=abc",
        "https://foo.push.apple.com/abc",
    ],
)
async def test_subscribe_allows_known_push_services(endpoint):
    await webpush.subscribe(
        {"endpoint": endpoint, "keys": {"p256dh": "pub", "auth": "sec"}}
    )
    assert len(webpush.subscriptions()) == 1


async def test_send_prunes_expired_subscription(monkeypatch):
    monkeypatch.setattr(config, "VAPID_PUBLIC_KEY", "pub")
    monkeypatch.setattr(config, "VAPID_PRIVATE_KEY", "priv")
    await webpush.subscribe(SAMPLE_SUB)

    gone_response = MagicMock(status_code=410)

    def fake_webpush(**_kwargs):
        raise WebPushException("gone", response=gone_response)

    monkeypatch.setattr(webpush, "webpush", fake_webpush)
    sent = await webpush.send({"title": "Porch", "body": "Person detected"})
    assert sent == 0
    assert webpush.subscriptions() == []


async def test_notify_sends_webpush_without_ntfy(monkeypatch):
    monkeypatch.setattr(config, "VAPID_PUBLIC_KEY", "pub")
    monkeypatch.setattr(config, "VAPID_PRIVATE_KEY", "priv")
    monkeypatch.setattr(config, "NTFY_SUBJECTS", ("person",))
    monkeypatch.setattr(config, "NTFY_COOLDOWN", 0)
    monkeypatch.setattr(config, "NTFY_INCIDENT_GAP", 0)
    await webpush.subscribe(SAMPLE_SUB)

    seen = []
    monkeypatch.setattr(webpush, "webpush", lambda **kw: seen.append(kw))

    event = {
        "id": "evt-1",
        "camera": "Porch",
        "prefix": "clip",
        "subjects": ["person"],
        "summary": "Person at the door.",
    }
    ok = await notify.send(None, event)
    assert ok is True
    assert len(seen) == 1
    assert '"title": "Porch"' in seen[0]["data"]
    assert '"url": "/#/event/evt-1"' in seen[0]["data"]
    assert '"silent": false' in seen[0]["data"]
    assert seen[0]["headers"] == {"Urgency": "high"}
    assert seen[0]["timeout"] == config.NTFY_TIMEOUT


async def test_notify_known_person_uses_low_urgency_and_silent(monkeypatch):
    monkeypatch.setattr(config, "VAPID_PUBLIC_KEY", "pub")
    monkeypatch.setattr(config, "VAPID_PRIVATE_KEY", "priv")
    monkeypatch.setattr(config, "NTFY_SUBJECTS", ("person",))
    monkeypatch.setattr(config, "NTFY_KNOWN_PRIORITY", 2)
    monkeypatch.setattr(config, "NTFY_SKIP_KNOWN", False)
    monkeypatch.setattr(config, "NTFY_COOLDOWN", 0)
    monkeypatch.setattr(config, "NTFY_INCIDENT_GAP", 0)
    await webpush.subscribe(SAMPLE_SUB)

    seen = []
    monkeypatch.setattr(webpush, "webpush", lambda **kw: seen.append(kw))

    event = {
        "id": "evt-2",
        "camera": "Porch",
        "prefix": "clip",
        "subjects": ["person"],
        "who": ["Sam"],
        "summary": "Walking to the door.",
    }
    ok = await notify.send(None, event)
    assert ok is True
    assert len(seen) == 1
    assert '"silent": true' in seen[0]["data"]
    assert seen[0]["headers"] == {"Urgency": "low"}
    assert seen[0]["timeout"] == config.NTFY_TIMEOUT


async def test_push_endpoints_gate_on_vapid(client, monkeypatch):
    resp = await client.get("/api/push/key")
    assert resp.status == 200
    assert await resp.json() == {"configured": False, "publicKey": ""}

    sub_resp = await client.post("/api/push/subscribe", json=SAMPLE_SUB)
    assert sub_resp.status == 404

    monkeypatch.setattr(config, "VAPID_PUBLIC_KEY", "pub-key")
    monkeypatch.setattr(config, "VAPID_PRIVATE_KEY", "priv-key")

    key_resp = await client.get("/api/push/key")
    assert key_resp.status == 200
    assert await key_resp.json() == {"configured": True, "publicKey": "pub-key"}

    ok_resp = await client.post("/api/push/subscribe", json=SAMPLE_SUB)
    assert ok_resp.status == 200
    assert len(webpush.subscriptions()) == 1

    del_resp = await client.delete(
        "/api/push/subscribe", json={"endpoint": SAMPLE_SUB["endpoint"]}
    )
    assert del_resp.status == 200
    assert webpush.subscriptions() == []


async def test_service_worker_is_served_at_root(client):
    resp = await client.get("/sw.js")
    assert resp.status == 200
    assert resp.headers.get("Service-Worker-Allowed") == "/"
    assert "showNotification" in await resp.text()
