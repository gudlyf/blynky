"""Start-up: the archive's cache, and serving before the archive is read."""

import asyncio
import json
import os
from pathlib import Path

import pytest

import run
from blynky import config, library, monitor


@pytest.fixture
def archive(tmp_path, monkeypatch):
    """Point the library at an archive of its own, with three captures."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "EVENT_DIR", tmp_path / "events")
    monkeypatch.setattr(config, "STILL_DIR", tmp_path / "stills")
    monkeypatch.setattr(config, "LIBRARY_INDEX", tmp_path / ".library-index.json")
    folder = tmp_path / "events" / "yard"
    folder.mkdir(parents=True)
    for day in (1, 2, 3):
        stem = f"2026-12-0{day}t10-00-00-00-00"
        (folder / f"{stem}.mp4").write_bytes(b"clip")
        (folder / f"{stem}.json").write_text(
            json.dumps(
                {
                    "stamp": f"2026-12-0{day}T10:00:00+00:00",
                    "camera": "Yard",
                    "summary": f"day {day}",
                }
            )
        )
    return folder


@pytest.fixture
def opened(monkeypatch):
    """Collect the archive files that get opened."""
    names = []
    real = Path.read_text

    def read_text(self, *args, **kwargs):
        if self.parent.name == "yard":
            names.append(self.name)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    return names


async def _load():
    index = library.Library()
    return await index.load()


async def test_second_start_opens_nothing(archive, opened):
    """An unchanged archive loads from the cache alone, and loads the same."""
    first = await _load()
    assert len(opened) == 3
    opened.clear()
    assert await _load() == first
    assert opened == []


async def test_only_changed_sidecars_are_opened(archive, opened):
    """An edit is noticed, a deleted capture goes, a new one arrives."""
    await _load()
    opened.clear()
    edited = archive / "2026-12-02t10-00-00-00-00.json"
    stored = json.loads(edited.read_bytes())
    edited.write_text(json.dumps({**stored, "summary": "day two"}))
    for path in archive.glob("2026-12-01*"):
        path.unlink()
    (archive / "2026-12-04t10-00-00-00-00.mp4").write_bytes(b"clip")
    (archive / "2026-12-04t10-00-00-00-00.txt").write_text("from the text")

    records = await _load()
    assert [r["summary"] for r in records] == ["from the text", "day 3", "day two"]
    assert sorted(opened) == [
        "2026-12-02t10-00-00-00-00.json",
        "2026-12-04t10-00-00-00-00.txt",
    ]
    held = json.loads(config.LIBRARY_INDEX.read_bytes())["files"]
    assert not any("2026-12-01" in key for key in held)


async def test_interrupted_scan_keeps_what_it_read(archive, opened, monkeypatch):
    """Progress is saved on the way, and does not hide deleted files."""
    monkeypatch.setattr(library._TextCache, "_SAVE_EVERY", 1)
    await _load()
    later = archive.parent / "zoo"
    later.mkdir()
    (later / "2026-12-05t10-00-00-00-00.json").write_text("{}")
    for path in archive.glob("2026-12-01*"):
        path.unlink()
    await _load()
    held = json.loads(config.LIBRARY_INDEX.read_bytes())["files"]
    assert len(held) == 3
    assert not any("2026-12-01" in key for key in held)


async def test_same_size_edit_is_noticed(archive):
    """The modification time counts, not only the size."""
    await _load()
    path = archive / "2026-12-01t10-00-00-00-00.json"
    path.write_text(path.read_text().replace("day 1", "day X"))
    os.utime(path, ns=(1, 1))
    assert (await _load())[-1]["summary"] == "day X"


@pytest.mark.parametrize("junk", ["{", "[]", '{"version": 1, "files": {"a": 1}}'])
async def test_broken_cache_is_rebuilt(archive, junk):
    """A cache that makes no sense costs a slow start, never the archive."""
    config.LIBRARY_INDEX.write_text(junk)
    assert len(await _load()) == 3
    assert len(json.loads(config.LIBRARY_INDEX.read_bytes())["files"]) == 3


async def test_stop_abandons_the_scan(archive):
    """A shutdown does not wait for a long first scan."""
    index = library.Library()
    index.stop()
    with pytest.raises(library._Stopped):
        await index.load()


async def test_status_is_starting_until_the_archive_is_read(archive, monkeypatch):
    """Sign-in is refused while indexing, and asked for straight after."""
    monkeypatch.setattr(config, "CREDFILE", str(archive.parent / "none.json"))
    watcher = monitor.Monitor(None)
    go = asyncio.Event()
    load = watcher.library.load

    async def slow():
        await go.wait()
        return await load()

    monkeypatch.setattr(watcher.library, "load", slow)
    messages = watcher.subscribe()
    task = asyncio.create_task(watcher.bootstrap())
    await asyncio.sleep(0)
    assert watcher.status == "starting"
    assert (await watcher.login("a", "b"))["status"] == "error"
    go.set()
    assert await task is False
    assert (await messages.get())["status"] == "needs-credentials"
    await watcher.stop()


async def test_failed_startup_is_raised():
    """A start-up that dies takes the process with it, to be restarted."""

    async def fail():
        raise RuntimeError("no disk")

    with pytest.raises(RuntimeError):
        await run._until_restart(asyncio.create_task(fail()), asyncio.Event())


async def test_restart_is_heard_during_startup():
    """The restart button works while the archive is still being read."""
    startup = asyncio.create_task(asyncio.sleep(60))
    restart = asyncio.Event()
    restart.set()
    await asyncio.wait_for(run._until_restart(startup, restart), 1)
    startup.cancel()
