"""Per-camera notification rules: snooze, quiet hours, and what is worth a push.

Kept in DATA_DIR/notify-rules.json and changed from the Notification rules
dialog. They narrow what NTFY_SUBJECTS and the rest already allow; they never
let through anything those would stop.
"""

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import config, files

_LOGGER = logging.getLogger(__name__)

# What a camera can be limited to: everything NTFY_SUBJECTS allows, only
# people, or only people nobody recognised.
ONLY = ("", "people", "unknown")

MAX_SNOOZE_HOURS = 24 * 7

_rules = {}


def _path():
    return config.DATA_DIR / "notify-rules.json"


def _clean(raw):
    """Return one camera's rule, or None if there is nothing in it."""
    if not isinstance(raw, dict):
        return None
    rule = {}
    until = raw.get("snooze_until")
    if isinstance(until, (int, float)) and until > time.time():
        rule["snooze_until"] = float(until)
    quiet = raw.get("quiet")
    if isinstance(quiet, str) and _window(quiet):
        rule["quiet"] = quiet.strip()
    only = raw.get("only")
    if only in ONLY and only:
        rule["only"] = only
    return rule or None


async def load():
    """Read the rules from disk."""
    global _rules
    try:
        text = await asyncio.to_thread(_path().read_text, encoding="utf-8")
        stored = json.loads(text)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as error:
        _LOGGER.warning("ignoring unreadable %s: %s", _path(), error)
        return
    if isinstance(stored, dict):
        _rules = {
            slug: rule
            for slug, raw in stored.items()
            if isinstance(slug, str) and (rule := _clean(raw))
        }


async def _save():
    payload = json.dumps(_rules, indent=1, sort_keys=True)
    await asyncio.to_thread(files.write_atomic, _path(), payload)


def _minutes(text):
    hours, sep, minutes = text.strip().partition(":")
    if not sep:
        return None
    try:
        hours, minutes = int(hours), int(minutes)
    except ValueError:
        return None
    if not (0 <= hours < 24 and 0 <= minutes < 60):
        return None
    return hours * 60 + minutes


def _window(text):
    """Parse "22:00-06:00" into (start, end) minutes after midnight, or None."""
    start, sep, end = (text or "").partition("-")
    if not sep:
        return None
    start, end = _minutes(start), _minutes(end)
    if start is None or end is None or start == end:
        return None
    return start, end


def _in_window(window, now_minutes):
    start, end = window
    if start < end:
        return start <= now_minutes < end
    # Across midnight, such as 22:00-06:00.
    return now_minutes >= start or now_minutes < end


def _stamp(when):
    return datetime.fromtimestamp(when, timezone.utc).isoformat(timespec="seconds")


def rule_for(slug):
    """Return one camera's rule, with an expired snooze forgotten."""
    rule = dict(_rules.get(slug) or {})
    if rule.get("snooze_until", 0) <= time.time():
        rule.pop("snooze_until", None)
    return rule


def check(event, zone=None, now=None):
    """Return why this camera's rules hold a push back, or None to let it go.

    `zone` is the IANA name of the camera's location, for quiet hours; None
    is the server's own.
    """
    rule = rule_for(event.get("slug") or "")
    if not rule:
        return None
    now = time.time() if now is None else now
    if rule.get("snooze_until", 0) > now:
        return "snoozed"
    window = _window(rule.get("quiet", ""))
    if window:
        try:
            where = ZoneInfo(zone) if zone else None
        except (KeyError, ValueError, OSError):
            where = None
        local = datetime.fromtimestamp(now, timezone.utc).astimezone(where)
        if _in_window(window, local.hour * 60 + local.minute):
            return "quiet hours"
    subjects = event.get("subjects") or ()
    only = rule.get("only")
    if only == "people" and "person" not in subjects:
        return "people only"
    if only == "unknown" and ("person" not in subjects or event.get("who")):
        return "unknown people only"
    return None


def view(cameras):
    """Return every camera's rule for the dialog: cameras is [(slug, name, site)]."""
    out = []
    for slug, name, site in cameras:
        rule = rule_for(slug)
        out.append(
            {
                "slug": slug,
                "camera": name,
                "site": site or "",
                "snooze_until": _stamp(rule["snooze_until"])
                if "snooze_until" in rule
                else None,
                "quiet": rule.get("quiet", ""),
                "only": rule.get("only", ""),
            }
        )
    return out


async def update(slugs, changes):
    """Change the rules of some cameras, or raise ValueError.

    changes may hold "snooze_hours" (a number, 0 to end a snooze), "quiet"
    ("HH:MM-HH:MM", or "" for none) and "only" (one of ONLY).
    """
    if not isinstance(slugs, list) or not slugs:
        raise ValueError("Name at least one camera.")
    if not all(isinstance(slug, str) and slug for slug in slugs):
        raise ValueError("Cameras are named by slug.")
    if "quiet" in changes:
        quiet = changes["quiet"]
        if not isinstance(quiet, str) or (quiet.strip() and not _window(quiet)):
            raise ValueError("Quiet hours look like 22:00-06:00.")
    if "only" in changes and changes["only"] not in ONLY:
        raise ValueError(f"Only must be one of: {', '.join(o or 'all' for o in ONLY)}.")
    if "snooze_hours" in changes:
        hours = changes["snooze_hours"]
        if (
            isinstance(hours, bool)
            or not isinstance(hours, (int, float))
            or not 0 <= hours <= MAX_SNOOZE_HOURS
        ):
            raise ValueError(f"Snooze for 0 to {MAX_SNOOZE_HOURS} hours.")
    for slug in slugs:
        rule = rule_for(slug)
        if "quiet" in changes:
            rule["quiet"] = changes["quiet"].strip()
        if "only" in changes:
            rule["only"] = changes["only"]
        if "snooze_hours" in changes:
            hours = changes["snooze_hours"]
            rule["snooze_until"] = time.time() + hours * 3600 if hours else 0
        cleaned = _clean(rule)
        if cleaned:
            _rules[slug] = cleaned
        else:
            _rules.pop(slug, None)
    await _save()
