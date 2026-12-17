"""Scene memory: what each camera normally sees, and the notes written for it."""

import json

import pytest

from blynky import config, scenes, vision


class _FakeResponse:
    def __init__(self, payload):
        self.status = 200
        self.headers = {}
        self._payload = payload

    async def text(self):
        return self._payload


class _FakeSession:
    def __init__(self, content):
        self.content = content
        self.calls = []

    async def post(self, endpoint, headers=None, json=None, timeout=None):
        self.calls.append(json)
        return _FakeResponse(
            _dumps({"choices": [{"message": {"content": self.content}}]})
        )


def _dumps(value):
    return json.dumps(value)


@pytest.fixture
def scene_dir(tmp_path, monkeypatch):
    """Point scene files at a fresh folder, with the experiment on."""
    monkeypatch.setattr(config, "SCENE_DIR", tmp_path / "scenes")
    monkeypatch.setattr(config, "SCENE_MEMORY", True)
    monkeypatch.setattr(config, "SCENE_LEARN_EVERY", 3)
    monkeypatch.setattr(config, "SCENE_OBSERVATIONS", 5)
    monkeypatch.setattr(config, "VISION_PAUSE", 0)
    return config.SCENE_DIR


def _prompt(session):
    return session.calls[0]["messages"][1]["content"][0]["text"]


# -- the model's side ------------------------------------------------------


def test_background_is_read_when_given_and_none_when_not():
    reply = vision.parse_reply(
        _dumps({"summary": "A cat crosses.", "background": ["silver SUV"]})
    )
    assert reply["background"] == ["silver SUV"]
    assert vision.parse_reply(_dumps({"summary": "x"}))["background"] is None
    # Prose has no list at all, which is not the same as an empty one.
    assert vision.parse_reply("A cat crosses the drive.")["background"] is None


async def test_prompt_is_unchanged_with_the_experiment_off(monkeypatch):
    monkeypatch.setattr(config, "SCENE_MEMORY", False)
    monkeypatch.setattr(config, "VISION_PAUSE", 0)
    session = _FakeSession(_dumps({"summary": "x"}))
    await vision.describe(session, [b"jpeg"], scene="ignored")
    assert _prompt(session) == config.PROMPT


async def test_prompt_carries_the_scene_with_the_experiment_on(scene_dir):
    store = scenes.Scenes()
    await store.set_notes("driveway", "The silver SUV is Deb's.")
    await store.learned("driveway", ["Deb's silver SUV", "gray sedan"])

    session = _FakeSession(_dumps({"summary": "x", "background": []}))
    await vision.describe(session, [b"jpeg"], scene=store.context("driveway"))
    text = _prompt(session)
    assert text.startswith(config.PROMPT + config.SCENE_PROMPT)
    assert "The silver SUV is Deb's." in text
    assert "Deb's silver SUV; gray sedan" in text


async def test_learn_scene_reads_the_list_and_refuses_anything_else(scene_dir):
    given = {
        "camera": "Driveway",
        "notes": "",
        "usual": [],
        "ignored": ["blue tarp"],
        "observations": [["silver SUV"], []],
    }
    session = _FakeSession(_dumps({"usual": ["silver SUV"]}))
    assert await vision.learn_scene(session, given) == ["silver SUV"]
    sent = session.calls[0]["messages"][1]["content"]
    assert "(nothing stationary)" in sent
    assert "never list them: blue tarp" in sent

    # Not the shape asked for: the old list must survive, so None, not [].
    assert await vision.learn_scene(_FakeSession("no idea"), given) is None


# -- what is kept per camera -----------------------------------------------


async def test_relearning_is_due_every_few_clips(scene_dir):
    store = scenes.Scenes()
    assert not await store.observe("driveway", "Driveway", ["silver SUV"])
    assert not await store.observe("driveway", "Driveway", ["silver SUV"])
    assert await store.observe("driveway", "Driveway", [])

    assert store.begin_learning("driveway")
    assert not store.due("driveway")
    assert not store.begin_learning("driveway")
    store.end_learning("driveway")

    await store.learned("driveway", ["silver SUV"])
    assert not store.due("driveway")
    assert store.view("driveway")["since_learn"] == 0


async def test_observations_are_capped(scene_dir):
    store = scenes.Scenes()
    for n in range(8):
        await store.observe("driveway", "Driveway", [f"thing {n}"])
    seen = store.learning_input("driveway")["observations"]
    assert seen == [[f"thing {n}"] for n in range(3, 8)]


async def test_a_forgotten_item_stays_off(scene_dir):
    store = scenes.Scenes()
    await store.learned("driveway", ["silver SUV", "Blue tarp"])
    view = await store.forget("driveway", "blue tarp")
    assert view["usual"] == ["silver SUV"]
    assert view["ignored"] == ["blue tarp"]

    view = await store.learned("driveway", ["silver SUV", "BLUE TARP"])
    assert view["usual"] == ["silver SUV"]

    view = await store.restore("driveway", "Blue Tarp")
    assert view["ignored"] == []


async def test_reset_keeps_the_notes(scene_dir):
    store = scenes.Scenes()
    await store.set_notes("driveway", "  The SUV is Deb's.  ")
    await store.observe("driveway", "Driveway", ["silver SUV"])
    await store.learned("driveway", ["silver SUV"])
    view = await store.reset("driveway")
    assert view["notes"] == "The SUV is Deb's."
    assert view["usual"] == []
    assert view["clips"] == 0


async def test_context_is_empty_until_there_is_something_to_say(scene_dir):
    store = scenes.Scenes()
    assert store.context("driveway") == ""
    await store.observe("driveway", "Driveway", ["silver SUV"])
    assert store.context("driveway") == ""
    await store.set_notes("driveway", "The SUV is Deb's.")
    assert "Deb's" in store.context("driveway")


async def test_model_output_is_cleaned_before_it_is_kept(scene_dir):
    store = scenes.Scenes()
    view = await store.learned(
        "driveway", ["  silver   SUV. ", "Silver SUV", 7, "", "x" * 500]
    )
    assert view["usual"] == ["silver SUV", "x" * 80]


async def test_a_scene_survives_a_restart(scene_dir):
    store = scenes.Scenes()
    await store.set_notes("driveway", "The SUV is Deb's.")
    await store.observe("driveway", "Driveway", ["silver SUV"])
    await store.learned("driveway", ["silver SUV"])

    again = scenes.Scenes()
    await again.load()
    view = again.view("driveway")
    assert view["notes"] == "The SUV is Deb's."
    assert view["usual"] == ["silver SUV"]
    assert view["clips"] == 1
    assert view["camera"] == "Driveway"


# -- over HTTP -------------------------------------------------------------


async def test_scene_api_is_absent_with_the_experiment_off(client):
    assert (await client.get("/api/scenes/driveway")).status == 404


async def test_scene_api_reads_and_writes(client, scene_dir):
    response = await client.post(
        "/api/scenes/driveway", json={"notes": "The SUV is Deb's."}
    )
    assert response.status == 200
    assert (await response.json())["notes"] == "The SUV is Deb's."

    view = await (await client.get("/api/scenes/driveway")).json()
    assert view["notes"] == "The SUV is Deb's."
    assert view["learn_every"] == 3


async def test_scene_api_refuses_what_it_should(client, scene_dir):
    # The slug becomes a filename.
    assert (await client.get("/api/scenes/..%2Fsecret")).status == 404
    assert (await client.get("/api/scenes/Driveway")).status == 404

    too_long = "x" * (config.SCENE_NOTES_MAX + 1)
    response = await client.post("/api/scenes/driveway", json={"notes": too_long})
    assert response.status == 400
    response = await client.post("/api/scenes/driveway", json={"notes": 5})
    assert response.status == 400
    response = await client.post("/api/scenes/driveway", json={"forget": " "})
    assert response.status == 400
    response = await client.post("/api/scenes/driveway", json={})
    assert response.status == 400


async def test_learning_needs_clips_first(client, scene_dir):
    response = await client.post("/api/scenes/driveway", json={"learn": True})
    assert (await response.json())["status"] == "error"


# -- daily summaries --------------------------------------------------------


async def test_digest_context_covers_each_camera_with_something_to_say(scene_dir):
    store = scenes.Scenes()
    assert store.digest_context([("driveway", "Driveway")]) == ""

    await store.set_notes("driveway", "The silver SUV is Deb's.")
    await store.learned("driveway", ["Deb's silver SUV"])
    await store.learned("porch", ["bench"])
    text = store.digest_context(
        [("driveway", "Driveway"), ("porch", "Porch"), ("yard", "Yard")]
    )
    assert text.startswith(config.SCENE_DAILY_HEAD)
    assert (
        "- Driveway: The silver SUV is Deb's. Usually in view: Deb's silver SUV."
        in text
    )
    assert "- Porch: Usually in view: bench." in text
    assert "Yard" not in text
    assert text.endswith(config.SCENE_DAILY_RULES)


async def test_daily_summary_prompt_carries_the_scene(scene_dir):
    from datetime import date

    session = _FakeSession("A quiet day.")
    await vision.summarize_day(
        session,
        "Driveway",
        date(2026, 12, 3),
        ["08:00 A car leaves."],
        scene="\nSCENE",
    )
    content = session.calls[0]["messages"][1]["content"]
    assert "08:00 A car leaves.\nSCENE\n\n" + config.DAILY_PROMPT in content


async def test_daily_write_asks_scene_memory_about_the_day_s_cameras(
    scene_dir, monkeypatch
):
    from blynky import daily, library

    asked = []

    def scene(cameras):
        asked.append(cameras)
        return "\nSCENE"

    sent = {}

    async def fake_summarize(session, camera, day, lines, group=None, scene=""):
        sent["scene"] = scene
        return "A quiet day."

    monkeypatch.setattr(vision, "summarize_day", fake_summarize)
    record = library.make_record(
        library.MOTION, "Driveway", "driveway", "2026-12-03T08:00:00+00:00"
    )
    record["summary"] = "A car leaves."
    book = daily.Daily(scene=scene)
    await book.write(None, [record], "driveway", "2026-12-03")
    assert asked == [[("driveway", "Driveway")]]
    assert sent["scene"] == "\nSCENE"
