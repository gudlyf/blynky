"""Questions in plain words, turned into library filters by the model."""

import json

import pytest

from blynky import library, vision

CONTEXT = {
    "cameras": {"back-yard": "Back Yard", "front-door": "Front Door"},
    "subjects": ["person", "animal", "vehicle", "package"],
    "tags": ["dog", "delivery", "keith"],
    "zone": "America/New_York",
}


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (
            '{"camera": "back-yard", "subject": "animal", "tags": ["dog"], '
            '"since": "2026-12-09", "until": "2026-12-16"}',
            {
                "camera": "back-yard",
                "subject": "animal",
                "q": "#dog",
                "since": "2026-12-09",
                "until": "2026-12-16",
            },
        ),
        # Fenced, a camera by its name, an invented tag dropped, words kept.
        (
            '```json\n{"camera": "Front Door", "tags": ["unicorn", "#Delivery"], '
            '"words": "Box"}\n```',
            {"camera": "front-door", "q": "#delivery box"},
        ),
        # Dates the wrong way round are swapped; bad ones dropped.
        (
            '{"since": "2026-12-16", "until": "2026-12-01", "camera": "attic"}',
            {"camera": "", "since": "2026-12-01", "until": "2026-12-16"},
        ),
        ('{"until": "last tuesday", "starred": true}', {"until": "", "starred": "1"}),
    ],
)
def test_parse_search(reply, expected):
    filters = vision.parse_search(reply, CONTEXT)
    for key, value in expected.items():
        assert filters[key] == value, key


@pytest.mark.parametrize("reply", ["", "I could not tell", "[1, 2]"])
def test_parse_search_refuses_non_answers(reply):
    assert vision.parse_search(reply, CONTEXT) is None


async def test_interpret_search_prompt_names_cameras_and_today(monkeypatch):
    seen = {}

    async def ask(session, messages, timeout, read, what):
        seen["prompt"] = messages[0]["content"]
        seen["what"] = what
        return read({"message": {"content": '{"camera": "back-yard"}'}})

    monkeypatch.setattr(vision, "_ask", ask)
    filters = await vision.interpret_search(None, "dog out back", CONTEXT)
    assert filters["camera"] == "back-yard"
    assert "back-yard: Back Yard" in seen["prompt"]
    assert "America/New_York" in seen["prompt"]
    assert vision.TASKS[seen["what"]] == "summarize"


async def test_ask_endpoint(client, monkeypatch):
    async def interpret(session, question, context):
        assert question == "anyone at the door"
        return {
            "camera": "",
            "subject": "person",
            "q": "",
            "since": "",
            "until": "",
            "starred": "",
        }

    monkeypatch.setattr(vision, "interpret_search", interpret)
    response = await client.post(
        "/api/library/ask", json={"question": "anyone at the door"}
    )
    body = await response.json()
    assert body == {"status": "ok", "filters": {**body["filters"], "subject": "person"}}
    empty = await client.post("/api/library/ask", json={"question": " "})
    assert (await empty.json())["status"] == "error"


async def test_ask_endpoint_when_the_model_is_down(client, monkeypatch):
    async def interpret(session, question, context):
        return None

    monkeypatch.setattr(vision, "interpret_search", interpret)
    response = await client.post("/api/library/ask", json={"question": "dogs"})
    assert (await response.json())["status"] == "error"


def test_since_filters_the_archive():
    lib = library.Library()
    for stamp in ("2026-12-01T12:00:00+00:00", "2026-12-10T12:00:00+00:00"):
        lib.add(library.make_record("motion", "Porch", "porch", stamp))
    since = library.parse_stamp("2026-12-05T00:00:00+00:00")
    page = lib.query(since=since)
    assert [r["stamp"][:10] for r in page["events"]] == ["2026-12-10"]


async def test_archive_refuses_a_bad_since(client):
    response = await client.get("/api/library?since=yesterday")
    assert response.status == 400
    response = await client.get("/api/library?" + "since=" + json.dumps("x")[1:-1])
    assert response.status == 400
