"""Guesses below the bar become suggestions; floors per person and per camera."""

import pytest

from blynky import config, library, monitor, vision


@pytest.fixture
async def watcher(monkeypatch, data_dir):
    monkeypatch.setattr(config, "IDENTIFY", True)
    monkeypatch.setattr(config, "IDENTIFY_MIN_CONFIDENCE", "high")
    monkeypatch.setattr(config, "IDENTIFY_CAMERA_CONFIDENCE", "")
    watcher = monitor.Monitor(session=None)
    for name in ("Dan", "Keith"):
        await watcher.people.add(name)
    monkeypatch.setattr(watcher.people, "gallery", lambda: [("Dan", b"ref")])
    writes = []

    async def no_write(record):
        writes.append(record)

    monkeypatch.setattr(library, "write_sidecar", no_write)
    watcher.writes = writes
    yield watcher
    for slug in ("dan", "keith"):
        await watcher.people.remove(slug)


def _event(slug="front-door"):
    return library.make_record(
        "motion", "Front Door", slug, "2026-12-16T15:00:00+00:00"
    )


def _answer(monkeypatch, who, confidence):
    async def identify(session, images, gallery):
        return {"who": who, "confidence": confidence, "why": "build"}

    monkeypatch.setattr(vision, "identify", identify)


async def test_unsure_guess_is_kept_as_a_suggestion(watcher, monkeypatch):
    _answer(monkeypatch, ["Dan"], "medium")
    event = _event()
    await watcher._identify(event, [b"frame"])
    assert event["who"] == []
    assert event["who_suggested"] == ["Dan"]
    assert event["who_suggested_confidence"] == "medium"


async def test_sure_guess_names_them(watcher, monkeypatch):
    _answer(monkeypatch, ["Dan"], "high")
    event = _event()
    await watcher._identify(event, [b"frame"])
    assert (event["who"], event["who_suggested"]) == (["Dan"], [])


async def test_a_persons_own_floor_wins(watcher, monkeypatch):
    await watcher.people.set_min_confidence("dan", "medium")
    _answer(monkeypatch, ["Dan"], "medium")
    event = _event()
    await watcher._identify(event, [b"frame"])
    assert event["who"] == ["Dan"]


async def test_a_cameras_floor_overrides_the_default(watcher, monkeypatch):
    monkeypatch.setattr(
        config, "IDENTIFY_CAMERA_CONFIDENCE", "Front Door=low, Garage = high"
    )
    _answer(monkeypatch, ["Dan"], "low")
    front = _event("front-door")
    await watcher._identify(front, [b"frame"])
    assert front["who"] == ["Dan"]
    garage = _event("garage")
    await watcher._identify(garage, [b"frame"])
    assert garage["who"] == []


async def test_a_rejected_name_is_not_guessed_again(watcher, monkeypatch):
    event = _event()
    event["who_suggested"] = ["Dan"]
    await watcher.reject_person(event, "Dan")
    assert (event["who_suggested"], event["who_rejected"]) == ([], ["Dan"])
    _answer(monkeypatch, ["Dan"], "high")
    await watcher._identify(event, [b"frame"])
    assert event["who"] == []


async def test_confirming_clears_the_suggestion(watcher):
    event = _event()
    event["who_suggested"] = ["Dan"]
    event["who_rejected"] = ["Dan"]
    await watcher.confirm_person(event, "Dan")
    assert event["who"] == ["Dan"]
    assert event["who_confidence"] == "confirmed"
    assert (event["who_suggested"], event["who_rejected"]) == ([], [])


async def test_rejecting_a_named_guess_unnames_it(watcher):
    event = _event()
    event["who"], event["who_confidence"] = ["Dan"], "high"
    await watcher.reject_person(event, "Dan")
    assert (event["who"], event["who_confidence"]) == ([], None)


async def test_bad_person_floor_is_refused(watcher):
    with pytest.raises(ValueError):
        await watcher.people.set_min_confidence("dan", "certain")
    assert watcher.people.all()[0]["min_confidence"] == ""


async def test_update_person_endpoint(client):
    monitor_ = client.server.app["monitor"]
    await monitor_.people.add("Sam")
    response = await client.post("/api/people/sam", json={"min_confidence": "low"})
    body = await response.json()
    assert body["status"] == "ok"
    assert body["people"][0]["min_confidence"] == "low"
    response = await client.post("/api/people/sam", json={"min_confidence": "x"})
    assert (await response.json())["status"] == "error"
    await monitor_.people.remove("sam")
