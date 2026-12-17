"""POST each described motion event as JSON to WEBHOOK_URL.

Made for Home Assistant's webhook trigger (/api/webhook/<id>), which needs no
broker and no add-on, but any service that takes a JSON POST will do. Every
live event goes out, notified or not: filtering is the automation's job, and
it can see everything a push would have said, and more.
"""

import asyncio
import logging

from aiohttp import ClientTimeout

from . import config, notify

_LOGGER = logging.getLogger(__name__)

# Sent, failed - for /metrics.
_counts = {"sent": 0, "failed": 0}


def counts():
    """Return how many webhook calls went through and how many failed."""
    return dict(_counts)


def _absolute(path):
    if not path:
        return None
    if path.startswith(("http://", "https://")):
        return path
    return f"{config.BLYNKY_URL}{path}" if config.BLYNKY_URL else path


def payload(event, system=None):
    """Return what is sent about one event."""
    return {
        "type": "motion",
        "id": event.get("id"),
        "camera": event.get("camera"),
        "camera_slug": event.get("slug"),
        "location": system,
        "time": event.get("stamp"),
        "summary": event.get("summary"),
        "subjects": event.get("subjects") or [],
        "details": event.get("details") or [],
        "people_count": event.get("people_count"),
        "night": event.get("night"),
        "recognised": event.get("who") or [],
        "recognised_confidence": event.get("who_confidence"),
        # Somebody was there whom nobody recognised: what most automations
        # (lights on, a louder alarm) actually want to trigger on.
        "unknown_person": "person" in (event.get("subjects") or ())
        and not event.get("who"),
        "image": _absolute(event.get("image")),
        "clip": _absolute(event.get("clip")),
        "link": notify._click(event),
    }


async def send(session, event, system=None):
    """Send one event. Returns True if the receiver accepted it."""
    if not config.WEBHOOK_URL:
        return False
    headers = {}
    if config.WEBHOOK_TOKEN:
        headers["Authorization"] = f"Bearer {config.WEBHOOK_TOKEN}"
    try:
        response = await session.post(
            config.WEBHOOK_URL,
            json=payload(event, system),
            headers=headers,
            timeout=ClientTimeout(total=config.WEBHOOK_TIMEOUT),
        )
        text = await response.text()
        if response.status >= 400:
            _LOGGER.error("webhook returned %s: %s", response.status, text[:200])
            _counts["failed"] += 1
            return False
    except asyncio.CancelledError:
        raise
    except Exception as error:  # noqa: BLE001 - never hold up the event
        _LOGGER.error("webhook request failed: %s", error)
        _counts["failed"] += 1
        return False
    _counts["sent"] += 1
    return True
