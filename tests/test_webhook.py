"""Described motion, POSTed as JSON to WEBHOOK_URL (such as Home Assistant)."""

import pytest

from blynky import config, webhook


class _Response:
    def __init__(self, status):
        self.status = status

    async def text(self):
        return "nope" if self.status >= 400 else ""


class _Session:
    def __init__(self, status=200, error=None):
        self.status, self.error, self.calls = status, error, []

    async def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        if self.error:
            raise self.error
        return _Response(self.status)


EVENT = {
    "id": "m-front-door-2026",
    "camera": "Front Door",
    "slug": "front-door",
    "stamp": "2026-12-16T15:00:00+00:00",
    "summary": "A person leaves a box.",
    "subjects": ["person", "package"],
    "details": ["delivery"],
    "people_count": 1,
    "night": False,
    "who": [],
    "image": "/media/events/front-door/x.jpg",
    "clip": "/media/events/front-door/x.mp4",
}


@pytest.fixture(autouse=True)
def _config(monkeypatch):
    monkeypatch.setattr(config, "WEBHOOK_URL", "http://ha.local/api/webhook/abc")
    monkeypatch.setattr(config, "WEBHOOK_TOKEN", "")
    monkeypatch.setattr(config, "BLYNKY_URL", "https://blynky.example")
    monkeypatch.setattr(webhook, "_counts", {"sent": 0, "failed": 0})


async def test_sends_the_event():
    session = _Session()
    assert await webhook.send(session, EVENT, "Home")
    call = session.calls[0]
    assert call["url"] == "http://ha.local/api/webhook/abc"
    assert call["headers"] == {}
    body = call["json"]
    assert body["location"] == "Home"
    assert body["unknown_person"] is True
    assert body["image"] == "https://blynky.example/media/events/front-door/x.jpg"
    assert body["link"] == "https://blynky.example/#/event/m-front-door-2026"
    assert webhook.counts() == {"sent": 1, "failed": 0}


async def test_a_recognised_person_is_not_unknown(monkeypatch):
    monkeypatch.setattr(config, "WEBHOOK_TOKEN", "t0k")
    session = _Session()
    await webhook.send(session, {**EVENT, "who": ["Dan"], "who_confidence": "high"})
    call = session.calls[0]
    assert call["headers"] == {"Authorization": "Bearer t0k"}
    assert call["json"]["unknown_person"] is False
    assert call["json"]["recognised"] == ["Dan"]


@pytest.mark.parametrize(
    "session", [_Session(status=500), _Session(error=ConnectionRefusedError())]
)
async def test_failures_are_counted_not_raised(session):
    assert await webhook.send(session, EVENT) is False
    assert webhook.counts()["failed"] == 1


async def test_nothing_without_a_url(monkeypatch):
    monkeypatch.setattr(config, "WEBHOOK_URL", "")
    session = _Session()
    assert await webhook.send(session, EVENT) is False
    assert session.calls == []
