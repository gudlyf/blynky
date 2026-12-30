"""Entry point: serve the UI, log in, start polling."""

import asyncio
import contextlib
import logging
from pathlib import Path

from aiohttp import ClientSession, web

from blynky import config, settings
from blynky.monitor import Monitor
from blynky.server import create_app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
# blinkpy logs the full homescreen payload at INFO on every poll.
logging.getLogger("blinkpy").setLevel(logging.WARNING)

_LOGGER = logging.getLogger("blynky")


async def _bootstrap(monitor):
    # Try the cached token. If it is missing or stale the server stays up and
    # the browser collects credentials instead.
    if not await monitor.bootstrap():
        _LOGGER.info("not authenticated - sign in from the browser")


async def _until_restart(startup, restart):
    """Wait for a restart to be asked for, or for start-up to fail."""
    asked = asyncio.create_task(restart.wait())
    try:
        await asyncio.wait({startup, asked}, return_when=asyncio.FIRST_COMPLETED)
        if startup.done():
            # Raises what went wrong, if anything did: better to exit, and be
            # started again, than to serve a page that never gets anywhere.
            startup.result()
        await asked
    finally:
        asked.cancel()


async def main():
    """Serve until interrupted, connecting to Blink once the server is up."""
    async with ClientSession() as session:
        monitor = Monitor(session)
        await monitor.prepare()
        app = create_app(monitor)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, config.HOST, config.PORT)
        try:
            await site.start()
        except OSError as error:
            # Almost always a second copy of this app already running - which
            # looks like "it ignored my token file" from the browser, because
            # the tab is talking to the older process.
            await monitor.stop()
            await runner.cleanup()
            raise SystemExit(
                f"Cannot bind {config.HOST}:{config.PORT} ({error.strerror}). "
                "Another instance is probably already running - stop it, or "
                "set PORT to something else."
            ) from None

        _LOGGER.info("http://%s:%s", config.HOST, config.PORT)
        if config.AUTH_ENABLED:
            _LOGGER.info("login is on, as %s", config.AUTH_USER)
        elif config.HOST not in ("127.0.0.1", "localhost", "::1") and not (
            Path("/.dockerenv").exists()
        ):
            # Under Docker HOST is always 0.0.0.0 and BIND_ADDR decides, which
            # this cannot see; outside it, this is the whole of the exposure.
            _LOGGER.warning(
                "listening on %s with no login: anyone who can reach this "
                "port sees the cameras. Set AUTH_USER and AUTH_PASSWORD, or "
                "HOST=127.0.0.1 behind tailscale serve",
                config.HOST,
            )
        # After the port is open: indexing a big archive can take minutes, and
        # until the port answers Docker calls the container unhealthy.
        startup = asyncio.create_task(_bootstrap(monitor))
        try:
            # Runs until interrupted, or until the settings screen asks for a
            # restart.
            await _until_restart(startup, app["restart"])
        finally:
            monitor.library.stop()
            startup.cancel()
            # A failure has already been raised above.
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await startup
            await monitor.stop()
            await runner.cleanup()
    return True


if __name__ == "__main__":
    try:
        restarting = asyncio.run(main())
    except KeyboardInterrupt:
        restarting = False
    if restarting:
        _LOGGER.info("restarting to apply new settings")
        logging.shutdown()
        settings.restart()
