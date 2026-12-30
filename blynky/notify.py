"""Push notifications to ntfy when a camera sees something worth knowing.

The point of filtering here rather than sending everything is that most of
what these cameras notice is animals, vehicles and weather. A notification for
each of those is a notification nobody reads, and one false alarm a night is
how people turn notifications off for good.
"""

import asyncio
import base64
import json
import logging
import time
from datetime import datetime, timezone
from urllib.parse import quote

from aiohttp import ClientTimeout
from slugify import slugify

from . import config, rules, webpush

_LOGGER = logging.getLogger(__name__)

# When each camera last sent something, so one stuck in a motion loop at 3am
# cannot empty the daily quota by itself.
_last_sent = {}

# Whether someone has paused notifications from the settings menu: None when
# they are on, a wall-clock time when they come back on by themselves, and
# _FOREVER when only someone turning them back on will do. Wall clock rather
# than monotonic, because the pause is kept on disk across restarts.
_FOREVER = float("inf")
_paused_until = None


def _stamp(when):
    return datetime.fromtimestamp(when, timezone.utc).isoformat(timespec="seconds")


def _paused():
    """Say whether a pause is in force, ending one whose time is up."""
    global _paused_until
    if _paused_until is None:
        return False
    if _paused_until != _FOREVER and time.time() >= _paused_until:
        _LOGGER.info("ntfy: pause over, notifications back on")
        _paused_until = None
        return False
    return True


def configured():
    """Return whether any push transport (ntfy or Web Push) is configured."""
    return bool(config.NTFY_URL or webpush.configured())


def status():
    """Return the pause state the settings menu shows."""
    paused = _paused()
    timed = paused and _paused_until != _FOREVER
    return {
        # Without a topic or VAPID keys there is nothing to pause, and the menu
        # says nothing.
        "configured": configured(),
        "ntfy": bool(config.NTFY_URL),
        "webpush": webpush.configured(),
        "paused": paused,
        "until": _stamp(_paused_until) if timed else None,
    }


async def load():
    """Pick up a pause that was in force when the app last stopped."""
    global _paused_until
    try:
        text = await asyncio.to_thread(config.NTFY_STATE.read_text, encoding="utf-8")
    except FileNotFoundError:
        return
    except OSError as error:
        _LOGGER.warning("could not read %s: %s", config.NTFY_STATE, error)
        return
    try:
        stored = json.loads(text)
        if not stored.get("paused"):
            return
        until = stored.get("until")
        _paused_until = (
            _FOREVER if until is None else datetime.fromisoformat(until).timestamp()
        )
    except (ValueError, TypeError, AttributeError) as error:
        _LOGGER.warning("ignoring unreadable %s: %s", config.NTFY_STATE, error)
        return
    if _paused():
        until = status()["until"]
        _LOGGER.info("ntfy: paused %s", f"until {until}" if until else "until resumed")


async def pause(hours=None):
    """Stop sending for this many hours, or until resume() when None."""
    global _paused_until
    _paused_until = _FOREVER if hours is None else time.time() + hours * 3600
    await _save()
    until = status()["until"]
    _LOGGER.info("ntfy: paused %s", f"until {until}" if until else "until resumed")


async def resume():
    """Start sending again."""
    global _paused_until
    _paused_until = None
    await _save()
    _LOGGER.info("ntfy: notifications back on")


async def _save():
    payload = json.dumps({"paused": _paused(), "until": status()["until"]})
    try:
        await asyncio.to_thread(_write, payload)
    except OSError as error:
        # Still paused for as long as this process runs; only a restart forgets.
        _LOGGER.warning("could not write %s: %s", config.NTFY_STATE, error)


def _write(payload):
    path = config.NTFY_STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    spare = path.with_suffix(".tmp")
    spare.write_text(payload, encoding="utf-8")
    spare.replace(path)


def _header(value):
    """Return a header value ntfy will accept, encoding it only if it must be.

    HTTP headers are latin-1; a description is model output and regularly
    carries a curly quote or an accent. RFC 2047 is what the header format
    itself defines for that case.
    """
    text = " ".join((value or "").split())
    try:
        text.encode("ascii")
    except UnicodeEncodeError:
        encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
        return f"=?UTF-8?B?{encoded}?="
    return text


def _tags(subjects, known):
    """Pick the emoji ntfy shows beside the message."""
    if "person" in subjects:
        return "house" if known else "bust_in_silhouette"
    if "package" in subjects:
        return "package"
    if "vehicle" in subjects:
        return "blue_car"
    if "animal" in subjects:
        return "paw_prints"
    return "eyes"


def _all_tags(event, subjects, known):
    """Return the Tags header: the emoji, then the capture's own tags.

    ntfy turns any tag that is an emoji name into the emoji - #dog arrives as
    a dog - and lists the rest under the message.
    """
    tags = [_tags(subjects, known)]
    tags += [tag for tag in event.get("tags") or () if tag not in tags]
    return ",".join(tags)


def _click(event):
    """Return the address that opens this capture in Blynky, or None."""
    if not config.BLYNKY_URL or not event.get("id"):
        return None
    return f"{config.BLYNKY_URL}/#/event/{quote(event['id'], safe='')}"


def day_link(slug, day):
    """Return the address that opens one camera's day in the library.

    A summary of a location or of every camera opens the whole library on
    that day instead, where those are shown.
    """
    if not config.BLYNKY_URL:
        return None
    query = f"until={day}"
    if not slug.startswith("_"):
        query = f"camera={quote(slug, safe='')}&{query}"
    return f"{config.BLYNKY_URL}/#/library?{query}"


# The longest topic name ntfy accepts.
_TOPIC_MAX = 64


def topic_url(system=None):
    """Return where a notification about `system` goes.

    NTFY_URL itself, unless NTFY_SYSTEM_TOPICS gives each system a topic of
    its own: the system's name, slugified, in front of NTFY_URL's topic.
    """
    if not (config.NTFY_SYSTEM_TOPICS and system and config.NTFY_URL):
        return config.NTFY_URL
    base, _, topic = config.NTFY_URL.rstrip("/").rpartition("/")
    prefix = slugify(system)
    if not base or not topic or not prefix:
        return config.NTFY_URL
    return f"{base}/{prefix}-{topic}"[: len(base) + 1 + _TOPIC_MAX]


async def send_daily(session, camera, slug, day, summary, system=None):
    """Push one daily summary. Returns True if it was accepted.

    `camera` is what it covers: a camera's name, a location's, or "All
    cameras", and `slug` the summary's key. `system`, when it covers one
    system or a camera on one, picks that system's topic; see topic_url().

    Not subject to the per-camera cooldown, which is for motion, but a pause
    from the settings menu holds for these too.
    """
    if not config.NTFY_URL or _paused():
        return False
    when = datetime.fromisoformat(day)
    headers = {
        **_auth(),
        "Title": _header(f"{camera} - {when:%A, %B} {when.day}"),
        "Tags": "calendar",
        "Priority": str(config.NTFY_DAILY_PRIORITY),
    }
    click = day_link(slug, day)
    if click:
        headers["Click"] = click
    try:
        response = await session.post(
            topic_url(system),
            data=summary.encode("utf-8"),
            headers=headers,
            timeout=ClientTimeout(total=config.NTFY_TIMEOUT),
        )
        text = await response.text()
        if response.status >= 400:
            _LOGGER.error("ntfy returned %s: %s", response.status, text[:200])
            return False
    except asyncio.CancelledError:
        raise
    except Exception as error:  # noqa: BLE001 - a missed summary is not fatal
        _LOGGER.error("ntfy request failed: %s", error)
        return False
    _LOGGER.info("ntfy: daily summary for %s on %s", camera, day)
    return True


def _auth():
    """Return the Authorization header NTFY_TOKEN asks for, if any."""
    if not config.NTFY_TOKEN:
        return {}
    return {"Authorization": f"Bearer {config.NTFY_TOKEN}"}


# What became of each motion event offered for a push, since start-up.
_counts = {"sent": 0, "failed": 0, "skipped": 0}


def counts():
    """Return how many pushes were sent, failed, or skipped by the rules."""
    return dict(_counts)


_NOTED = {
    "snoozed",
    "quiet hours",
    "people only",
    "unknown people only",
    "same incident",
}

# The incident at each site (Blink system): activity that keeps going without
# a gap of NTFY_INCIDENT_GAP seconds is one incident, and a push only goes out
# for one when it starts or when something new turns up in it. A crew working
# all morning is one notification, not forty; a stranger arriving among them
# is still news.
_incidents = {}


def _news(event):
    """Return the things in an event a push could be about."""
    subjects = event.get("subjects") or ()
    found = {f"subject:{s}" for s in subjects if s in config.NTFY_SUBJECTS}
    found |= {f"who:{name}" for name in event.get("who") or ()}
    if "person" in subjects and not event.get("who"):
        found.add("unknown")
    return found


def _incident(site, event, now):
    """Return the open incident at a site and what this event adds to it.

    (None, news) when there is no open incident.
    """
    if config.NTFY_INCIDENT_GAP <= 0:
        return None, _news(event)
    current = _incidents.get(site)
    if current is None or now - current["last"] > config.NTFY_INCIDENT_GAP:
        return None, _news(event)
    return current, _news(event) - current["seen"]


def should_send(event, system=None, zone=None):
    """Say whether this event is one to push. Returns (bool, reason)."""
    if not configured():
        return False, "no push target"
    if _paused():
        _LOGGER.debug("ntfy: paused, staying quiet about %s", event["camera"])
        return False, "paused"
    subjects = event.get("subjects")
    if subjects is None:
        # The model never said what it saw. Guessing from prose is fine for
        # highlighting a word; it is not good enough to wake a phone.
        return False, "not described"
    if not any(name in subjects for name in config.NTFY_SUBJECTS):
        return False, "nothing to report"
    # The point of recognising anyone at all: a household member coming home
    # is not news, and being told about it every time is how someone learns to
    # swipe these away without reading them.
    if config.NTFY_SKIP_KNOWN and event.get("who"):
        _LOGGER.debug("ntfy: %s recognised, staying quiet", ", ".join(event["who"]))
        return False, "recognised"
    held = rules.check(event, zone)
    if held:
        _LOGGER.debug("ntfy: %s held back: %s", event["camera"], held)
        return False, held

    now = time.monotonic()
    site = system or event["camera"]
    current, news = _incident(site, event, now)
    if current is not None:
        # Still the same goings-on. Only something new is worth a buzz, and
        # that is worth one even inside the camera's cooldown.
        current["last"] = now
        if not news:
            _LOGGER.debug("ntfy: %s is more of the same incident", event["camera"])
            return False, "same incident"
        return True, "new in incident"

    last = _last_sent.get(event["camera"])
    if last is not None and now - last < config.NTFY_COOLDOWN:
        _LOGGER.debug("ntfy: %s still in cooldown", event["camera"])
        return False, "cooldown"
    return True, "new incident"


def _remember(event, system, now):
    """Note what a push just said, so the rest of its incident stays quiet."""
    if config.NTFY_INCIDENT_GAP <= 0:
        return
    site = system or event["camera"]
    current, _ = _incident(site, event, now)
    if current is None:
        current = _incidents[site] = {"last": now, "seen": set(), "pushes": 0}
    current["last"] = now
    current["seen"] |= _news(event)
    current["pushes"] += 1


async def send(session, event, image=None, system=None, zone=None):
    """Push one event to ntfy and/or subscribed browsers. Returns True if accepted.

    `system` is the Blink system the camera is on, for topic_url() and for
    grouping activity into incidents; `zone` is that system's time zone, for
    quiet hours.
    """
    ok, why = should_send(event, system, zone)
    if not ok:
        if configured():
            _counts["skipped"] += 1
            # The everyday reasons stay out of the log; what a rule or an
            # incident held back is worth seeing, or they look broken.
            log = _LOGGER.info if why in _NOTED else _LOGGER.debug
            log("ntfy: not pushing %s: %s", event["camera"], why)
        return False
    _remember(event, system, time.monotonic())

    subjects = event.get("subjects") or []
    known = event.get("who") or []
    summary = event.get("summary") or "Motion detected."
    if known:
        # Hedged on purpose. The model is matching build and clothing on a
        # hundred-pixel figure, and saying so keeps a wrong guess honest.
        summary = f"Looks like {', '.join(known)}. {summary}"

    # A stranger at the door is the alert worth having; someone who lives
    # here is a note. Anyone unrecognised keeps the louder priority, which
    # includes the case where identification was never asked for.
    priority = config.NTFY_KNOWN_PRIORITY if known else config.NTFY_PRIORITY

    _last_sent[event["camera"]] = time.monotonic()
    sent_any = False
    attempted = False

    if config.NTFY_URL:
        attempted = True
        headers = {
            **_auth(),
            "Title": _header(event["camera"]),
            "Tags": _all_tags(event, subjects, known),
            "Priority": str(priority),
        }
        click = _click(event)
        if click:
            # What opens when the notification is tapped.
            headers["Click"] = click

        # An attachment has to travel as the request body, which leaves the
        # text to the Message header. Without an image the body is the text
        # itself.
        if image:
            headers["Message"] = _header(summary)
            headers["Filename"] = f"{event['prefix']}.jpg"
            body = image
        else:
            body = summary.encode("utf-8")

        try:
            response = await session.post(
                topic_url(system),
                data=body,
                headers=headers,
                timeout=ClientTimeout(total=config.NTFY_TIMEOUT),
            )
            text = await response.text()
            if response.status >= 400:
                _LOGGER.error("ntfy returned %s: %s", response.status, text[:200])
            else:
                sent_any = True
                _LOGGER.info("ntfy: %s - %s", event["camera"], summary[:80])
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - a missed alert is not fatal
            _LOGGER.error("ntfy request failed: %s", error)

    if webpush.configured() and webpush.subscriptions():
        attempted = True
        event_id = event.get("id") or ""
        urgency = "low" if priority <= 2 else ("high" if priority >= 4 else "normal")
        payload = {
            "title": event["camera"],
            "body": summary,
            "tag": event_id or event.get("prefix") or "",
            "url": f"/#/event/{quote(event_id, safe='')}" if event_id else "/",
            "icon": event.get("image") or "/static/icon-192.png",
            "silent": priority <= 2,
        }
        if await webpush.send(payload, urgency=urgency):
            sent_any = True

    if sent_any:
        _counts["sent"] += 1
        return True
    if attempted:
        _counts["failed"] += 1
    return False
