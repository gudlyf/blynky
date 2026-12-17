"""Notification rules per camera, and grouping activity into incidents."""

import time
from datetime import datetime, timezone

import pytest

from blynky import config, notify, rules


@pytest.fixture(autouse=True)
def _fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "NTFY_URL", "https://ntfy.example/topic")
    monkeypatch.setattr(config, "NTFY_SUBJECTS", ("person", "vehicle"))
    monkeypatch.setattr(config, "NTFY_SKIP_KNOWN", False)
    monkeypatch.setattr(config, "NTFY_COOLDOWN", 120)
    monkeypatch.setattr(config, "NTFY_INCIDENT_GAP", 300)
    monkeypatch.setattr(rules, "_rules", {})
    monkeypatch.setattr(notify, "_incidents", {})
    monkeypatch.setattr(notify, "_last_sent", {})
    monkeypatch.setattr(notify, "_paused_until", None)


def _event(camera="Front Door", subjects=("person",), who=None):
    return {
        "camera": camera,
        "slug": camera.lower().replace(" ", "-"),
        "subjects": list(subjects),
        "who": who or [],
    }


def _at(hour, minute=0, zone="UTC"):
    from zoneinfo import ZoneInfo

    local = datetime(2026, 12, 16, hour, minute, tzinfo=ZoneInfo(zone))
    return local.astimezone(timezone.utc).timestamp()


async def test_snooze_holds_back_and_ends(monkeypatch):
    await rules.update(["front-door"], {"snooze_hours": 2})
    assert rules.check(_event()) == "snoozed"
    assert rules.view([("front-door", "Front Door", "Home")])[0]["snooze_until"]
    await rules.update(["front-door"], {"snooze_hours": 0})
    assert rules.check(_event()) is None


async def test_quiet_hours_across_midnight_in_the_locations_zone():
    await rules.update(["front-door"], {"quiet": "22:00-06:00"})
    zone = "America/New_York"
    assert rules.check(_event(), zone, _at(23, 30, zone)) == "quiet hours"
    assert rules.check(_event(), zone, _at(5, 59, zone)) == "quiet hours"
    assert rules.check(_event(), zone, _at(6, 0, zone)) is None
    assert rules.check(_event(), zone, _at(12, 0, zone)) is None


async def test_people_only_and_unknown_only():
    await rules.update(["front-door"], {"only": "people"})
    assert rules.check(_event(subjects=["vehicle"])) == "people only"
    assert rules.check(_event()) is None
    await rules.update(["front-door"], {"only": "unknown"})
    assert rules.check(_event(who=["Dan"])) == "unknown people only"
    assert rules.check(_event()) is None


async def test_rules_survive_a_reload(monkeypatch):
    await rules.update(["front-door", "garage"], {"quiet": "01:00-02:00"})
    monkeypatch.setattr(rules, "_rules", {})
    await rules.load()
    assert rules.rule_for("garage") == {"quiet": "01:00-02:00"}


async def test_clearing_everything_drops_the_camera():
    await rules.update(["front-door"], {"quiet": "01:00-02:00", "only": "people"})
    await rules.update(["front-door"], {"quiet": "", "only": ""})
    assert rules._rules == {}


@pytest.mark.parametrize(
    ("slugs", "changes", "message"),
    [
        ([], {"quiet": ""}, "at least one"),
        (["a"], {"quiet": "late"}, "22:00-06:00"),
        (["a"], {"quiet": "10:00-10:00"}, "22:00-06:00"),
        (["a"], {"only": "cats"}, "Only must be"),
        (["a"], {"snooze_hours": 9999}, "Snooze for"),
        (["a"], {"snooze_hours": True}, "Snooze for"),
    ],
)
async def test_bad_rules_are_refused(slugs, changes, message):
    with pytest.raises(ValueError, match=message):
        await rules.update(slugs, changes)


def test_rules_hold_back_a_push():
    rules._rules["front-door"] = {"snooze_until": time.time() + 60}
    assert notify.should_send(_event()) == (False, "snoozed")


def test_an_incident_is_pushed_once_then_only_for_news():
    first = _event("Driveway", ["vehicle"])
    assert notify.should_send(first, "Lake House") == (True, "new incident")
    notify._remember(first, "Lake House", time.monotonic())
    # Another camera, same place, same kind of thing: quiet, cooldown or not.
    assert notify.should_send(_event("Basement", ["vehicle"]), "Lake House") == (
        False,
        "same incident",
    )
    # Somebody unrecognised turning up is news.
    stranger = _event("Basement", ["person", "vehicle"])
    assert notify.should_send(stranger, "Lake House") == (True, "new in incident")
    notify._remember(stranger, "Lake House", time.monotonic())
    assert notify.should_send(_event("Upstairs"), "Lake House")[1] == "same incident"
    # So is a recognised person, even with the stranger already reported.
    assert notify.should_send(_event("Upstairs", who=["Dan"]), "Lake House")[0]
    # Another location has its own incidents.
    assert notify.should_send(_event("Porch"), "Home") == (True, "new incident")


def test_an_incident_ends_after_a_quiet_gap(monkeypatch):
    first = _event("Driveway")
    notify._remember(first, "Lake House", time.monotonic() - 301)
    assert notify.should_send(_event("Basement"), "Lake House") == (
        True,
        "new incident",
    )


def test_grouping_can_be_turned_off(monkeypatch):
    monkeypatch.setattr(config, "NTFY_INCIDENT_GAP", 0)
    first = _event("Driveway")
    notify._remember(first, "Lake House", time.monotonic())
    assert notify.should_send(_event("Basement"), "Lake House") == (
        True,
        "new incident",
    )


async def test_rules_endpoint(client):
    response = await client.post(
        "/api/notify/rules", json={"cameras": ["porch"], "only": "unknown"}
    )
    assert (await response.json())["status"] == "ok"
    assert rules.rule_for("porch") == {"only": "unknown"}
    response = await client.post(
        "/api/notify/rules", json={"cameras": ["porch"], "quiet": "soon"}
    )
    assert (await response.json())["status"] == "error"
