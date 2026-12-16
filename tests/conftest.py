"""Point the app at a throwaway data folder before anything imports config.

config reads the environment once, at import, and fills gaps from the
checkout's .env - which on a developer's machine is their real setup. Every
setting a test depends on is therefore set here explicitly, so nothing from
that .env can leak in, and the data folder is a fresh temporary one.
"""

import os
import tempfile
from pathlib import Path

import pytest

DATA_DIR = Path(tempfile.mkdtemp(prefix="blynky-test-"))

os.environ.update(
    {
        "DATA_DIR": str(DATA_DIR),
        "CREDFILE": str(DATA_DIR / ".blink_creds.json"),
        "VISION_PROVIDER": "ollama",
        "PROVIDER_PAUSE": "0",
        "OPENAI_COMPAT_URL": "",
        "OPENAI_COMPAT_MODEL": "",
        "OPENAI_COMPAT_API_KEY": "",
        "NTFY_URL": "",
        "SMTP_HOST": "",
        "BLYNKY_URL": "",
        "ALLOWED_HOSTS": "",
        "AUTH_USER": "",
        "AUTH_PASSWORD": "",
        "RETAIN_DAYS": "0",
        "SCENE_MEMORY": "",
    }
)

from blynky import config, server  # noqa: E402
from blynky.library import Library  # noqa: E402
from blynky.people import People  # noqa: E402
from blynky.scenes import Scenes  # noqa: E402


class _FakeLibrary(Library):
    """An empty archive that still offers one capture as the "newest still"."""

    def recent(self, limit, kind="motion"):
        """Return a single fake record."""
        return [{"id": "x"}][:limit]


class FakeMonitor:
    """Just enough of Monitor for the HTTP layer: no Blink, no model."""

    def __init__(self):
        """Start with nobody enrolled and nothing to stream."""
        self.people = People()
        self.scenes = Scenes()
        self.queues = []
        self.learned = None
        self.session = None
        self.library = _FakeLibrary()
        self.cameras = {}
        self.last_poll = None

    def rule_cameras(self):
        """No cameras."""
        return []

    def backfill_status(self):
        """Nothing is waiting for a description."""
        return {"pending": 0, "running": False}

    async def reference_frame(self, record):
        """Return a stand-in still for any record."""
        return b"still"

    async def learn_scene(self, slug):
        """Answer a relearning with whatever the test put in `learned`."""
        if self.learned is None:
            return None
        return await self.scenes.learned(slug, self.learned)

    def snapshot(self):
        """Return a state message with no cameras."""
        return {"type": "state", "status": "watching", "cameras": []}

    def subscribe(self):
        """Hand out an empty queue, as a fresh browser gets."""
        import asyncio

        queue = asyncio.Queue()
        self.queues.append(queue)
        return queue

    def unsubscribe(self, queue):
        """Forget a queue."""
        self.queues.remove(queue)

    def broadcast_ntfy(self):
        """Nothing is listening."""

    def broadcast_email(self):
        """Nothing is listening."""


@pytest.fixture(autouse=True)
def _forget_provider_failures():
    """Start every test with no vision provider in its cooldown."""
    from blynky import vision

    vision._down_until.clear()
    vision._last_request.clear()
    vision._stats.clear()
    vision._outage = vision._recovered = False
    yield
    vision._down_until.clear()


@pytest.fixture
def data_dir():
    """Return the data folder the app was configured with."""
    return config.DATA_DIR


@pytest.fixture
async def client(aiohttp_client):
    """Return a test client for the app, over a fake monitor."""
    monitor = FakeMonitor()
    await monitor.people.load()
    app = server.create_app(monitor)
    return await aiohttp_client(app)


@pytest.fixture
async def make_client(aiohttp_client):
    """Return a factory for test clients with a given Auth."""

    async def make(login):
        monitor = FakeMonitor()
        await monitor.people.load()
        return await aiohttp_client(server.create_app(monitor, gate=login))

    return make
