"""Direct Web Push (VAPID) notifications to subscribed browsers and PWAs.

Enabled only when both VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY are set.
Filtering, cooldown, quiet hours, snooze and pause all happen in notify.py, so
this module only tracks subscriptions and delivers payloads.
"""

import asyncio
import json
import logging
from urllib.parse import urlparse

from pywebpush import WebPushException, webpush

from . import config

_LOGGER = logging.getLogger(__name__)

# In-memory list of browser PushSubscription objects, persisted to WEBPUSH_STATE.
_subscriptions = []


def configured():
    """Return whether VAPID keys are configured for Web Push."""
    return bool(config.VAPID_PUBLIC_KEY and config.VAPID_PRIVATE_KEY)


def subscriptions():
    """Return a copy of the stored push subscriptions."""
    return list(_subscriptions)


_ALLOWED_PUSH_HOSTS = (
    "fcm.googleapis.com",
    "updates.push.services.mozilla.com",
    "web.push.apple.com",
)
_ALLOWED_PUSH_SUFFIXES = (
    ".notify.windows.com",
    ".push.apple.com",
)


def _allowed_endpoint(endpoint):
    """Return True when endpoint is an HTTPS URL on a known browser push service."""
    try:
        parsed = urlparse(endpoint)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme != "https" or not host:
        return False
    return host in _ALLOWED_PUSH_HOSTS or host.endswith(_ALLOWED_PUSH_SUFFIXES)


def _valid(sub):
    if not isinstance(sub, dict):
        return False
    endpoint = sub.get("endpoint")
    keys = sub.get("keys")
    if not isinstance(endpoint, str) or not _allowed_endpoint(endpoint):
        return False
    if not isinstance(keys, dict):
        return False
    return bool(
        isinstance(keys.get("p256dh"), str)
        and keys["p256dh"].strip()
        and isinstance(keys.get("auth"), str)
        and keys["auth"].strip()
    )


async def load():
    """Load persisted browser push subscriptions from disk."""
    global _subscriptions
    try:
        text = await asyncio.to_thread(config.WEBPUSH_STATE.read_text, encoding="utf-8")
    except FileNotFoundError:
        _subscriptions = []
        return
    except OSError as error:
        _LOGGER.warning("could not read %s: %s", config.WEBPUSH_STATE, error)
        _subscriptions = []
        return
    try:
        stored = json.loads(text)
    except (ValueError, TypeError) as error:
        _LOGGER.warning("ignoring unreadable %s: %s", config.WEBPUSH_STATE, error)
        _subscriptions = []
        return
    if not isinstance(stored, list):
        _subscriptions = []
        return
    _subscriptions = [item for item in stored if _valid(item)]
    if _subscriptions:
        _LOGGER.info("webpush: loaded %d subscription(s)", len(_subscriptions))


async def _save():
    payload = json.dumps(_subscriptions)
    try:
        await asyncio.to_thread(_write, payload)
    except OSError as error:
        _LOGGER.warning("could not write %s: %s", config.WEBPUSH_STATE, error)


def _write(payload):
    path = config.WEBPUSH_STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    spare = path.with_suffix(".tmp")
    spare.write_text(payload, encoding="utf-8")
    spare.replace(path)


async def subscribe(sub):
    """Store (or update) a browser PushSubscription. Raises ValueError if invalid."""
    if not _valid(sub):
        raise ValueError("invalid push subscription")
    clean = {
        "endpoint": sub["endpoint"].strip(),
        "keys": {
            "p256dh": sub["keys"]["p256dh"].strip(),
            "auth": sub["keys"]["auth"].strip(),
        },
    }
    _subscriptions[:] = [
        item for item in _subscriptions if item["endpoint"] != clean["endpoint"]
    ]
    _subscriptions.append(clean)
    await _save()
    _LOGGER.info("webpush: subscribed (%d total)", len(_subscriptions))


async def unsubscribe(endpoint):
    """Remove a browser PushSubscription by endpoint."""
    if not isinstance(endpoint, str) or not endpoint:
        return False
    before = len(_subscriptions)
    _subscriptions[:] = [
        item for item in _subscriptions if item["endpoint"] != endpoint
    ]
    if len(_subscriptions) == before:
        return False
    await _save()
    _LOGGER.info("webpush: unsubscribed (%d remaining)", len(_subscriptions))
    return True


def _send_one(sub, data, urgency):
    """Deliver one Web Push message synchronously. Returns 'ok', 'gone' or 'error'."""
    claims = {"sub": config.VAPID_SUBJECT or "mailto:noreply@localhost"}
    try:
        webpush(
            subscription_info=sub,
            data=data,
            vapid_private_key=config.VAPID_PRIVATE_KEY,
            vapid_claims=claims,
            headers={"Urgency": urgency},
            ttl=300,
            timeout=config.NTFY_TIMEOUT,
        )
        return "ok"
    except WebPushException as error:
        status = getattr(getattr(error, "response", None), "status_code", None)
        if status in (404, 410):
            return "gone"
        _LOGGER.error("webpush failed (%s): %s", status, error)
        return "error"
    except Exception as error:  # noqa: BLE001 - a missed alert is not fatal
        _LOGGER.error("webpush failed: %s", error)
        return "error"


async def send(payload, urgency="normal"):
    """Push `payload` dict to every subscribed browser. Returns number accepted."""
    if not configured() or not _subscriptions:
        return 0
    data = json.dumps(payload)
    targets = list(_subscriptions)
    results = await asyncio.gather(
        *(asyncio.to_thread(_send_one, sub, data, urgency) for sub in targets)
    )
    gone = {
        sub["endpoint"]
        for sub, result in zip(targets, results, strict=True)
        if result == "gone"
    }
    if gone:
        _subscriptions[:] = [
            item for item in _subscriptions if item["endpoint"] not in gone
        ]
        await _save()
        _LOGGER.info("webpush: pruned %d expired subscription(s)", len(gone))
    sent = sum(1 for result in results if result == "ok")
    if sent:
        _LOGGER.info("webpush: delivered to %d/%d device(s)", sent, len(targets))
    return sent
