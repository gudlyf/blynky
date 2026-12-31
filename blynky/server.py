"""aiohttp app: serves the UI, the saved media, and the live event stream."""

import asyncio
import contextlib
import logging
import platform
import re
import shutil
import subprocess
from functools import cache
from importlib import metadata
from pathlib import Path

from aiohttp import WSMsgType, web
from slugify import slugify

from . import (
    auth,
    config,
    daily,
    email,
    guard,
    library,
    metrics,
    notify,
    rules,
    settings,
    vision,
    webpush,
)

_LOGGER = logging.getLogger(__name__)
PACKAGE_DIR = Path(__file__).resolve().parent
STATIC_DIR = PACKAGE_DIR / "static"
# Written by the Docker build, which has .git but not git at runtime.
BUILD_FILE = PACKAGE_DIR / "BUILD"


async def index(request):
    """Serve the single page."""
    del request
    return web.FileResponse(STATIC_DIR / "index.html")


async def state(request):
    """Return the current UI state as JSON."""
    return web.json_response(request.app["monitor"].snapshot())


def _version(package):
    """Return an installed package's version, or None if it isn't installed."""
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return None


def _git(*args):
    """Run git against this checkout, or return None if that isn't possible."""
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=PACKAGE_DIR,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def _project_version():
    """Return the version pyproject.toml declares, or None without one.

    Read from the file beside the code rather than the installed metadata,
    which is only as new as the last install.
    """
    try:
        text = (PACKAGE_DIR.parent / "pyproject.toml").read_text()
    except OSError:
        return None
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return match.group(1) if match else None


@cache
def build_info():
    """Return the running version and the commit it was built from.

    The version is what pyproject.toml says, so a build of unreleased code
    already shows the number it will be released as. The commit pins it down
    exactly: from the file the image bakes in, else from git when running from
    a checkout, marked -dirty when that checkout has uncommitted changes.
    """
    try:
        commit = BUILD_FILE.read_text().strip()
    except OSError:
        # --exclude='*' ignores every tag, leaving just the hash and -dirty.
        commit = _git("describe", "--always", "--dirty", "--exclude=*")
    return {
        "version": _project_version() or _version("blynky"),
        "commit": commit or None,
    }


async def diagnostics(request):
    """Return the facts a bug report needs, and nothing that identifies the user.

    These end up in a public GitHub issue, so no camera or system names, URLs,
    topics or account details: counts and versions only.
    """
    monitor = request.app["monitor"]
    cameras = list(monitor.cameras.values())
    return web.json_response(
        {
            **build_info(),
            "blinkpy": _version("blinkpy"),
            "python": platform.python_version(),
            "platform": f"{platform.system()} {platform.machine()}",
            "docker": Path("/.dockerenv").exists(),
            "ffmpeg": shutil.which("ffmpeg") is not None,
            "provider": config.VISION_PROVIDER,
            "model": config.VISION_MODEL,
            "status": monitor.status,
            "cameras": len(cameras),
            "offline": sum(1 for c in cameras if c.get("online") is False),
            "systems": len({c.get("sync") for c in cameras}),
            "poll_seconds": config.POLL_SECONDS,
            "ntfy": bool(config.NTFY_URL),
            "identify": config.IDENTIFY,
            "login": config.AUTH_ENABLED,
        }
    )


async def _json_object(request):
    """Return the request body as a dict, or answer 400.

    Every handler reads fields off it with .get(), which a list, a string or
    null in the body would turn into a 500.
    """
    try:
        body = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(reason="expected JSON") from None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(reason="expected a JSON object")
    return body


def _text(body, key):
    """Return a string field, "" when missing, or answer 400 for anything else."""
    value = body.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise web.HTTPBadRequest(reason=f"{key} must be a string")
    return value


async def login(request):
    """Accept credentials from the browser and attempt a sign-in."""
    body = await _json_object(request)

    username = _text(body, "username").strip()
    password = _text(body, "password")
    if not username or not password:
        return web.json_response(
            {"status": "error", "message": "Username and password are required."}
        )

    result = await request.app["monitor"].login(username, password)
    return web.json_response(result)


async def submit_2fa(request):
    """Accept a 2FA code from the browser."""
    body = await _json_object(request)

    code = _text(body, "code").strip()
    if not code:
        return web.json_response(
            {"status": "error", "message": "Enter the code Blink sent you."}
        )

    result = await request.app["monitor"].submit_2fa(code)
    return web.json_response(result)


async def snap(request):
    """Ask one camera for a new still, on request from the browser."""
    body = await _json_object(request)

    # Not stripped: Blink keeps whitespace in a camera's name, and the name is
    # the key it is looked up by.
    camera = body.get("camera")
    if not isinstance(camera, str) or not camera.strip():
        return web.json_response({"status": "error", "message": "No camera named."})

    result = await request.app["monitor"].snap(camera)
    return web.json_response(result)


async def archive(request):
    """Return one page of the archive, newest first."""
    query = request.query
    kind = query.get("kind") or None
    if kind not in (None, library.MOTION, library.STILL):
        raise web.HTTPBadRequest(reason="unknown kind")

    try:
        limit = int(query.get("limit") or config.PAGE_SIZE)
    except ValueError:
        raise web.HTTPBadRequest(reason="limit must be a number") from None
    # A page big enough to matter is a page big enough to hurt; cap it here
    # rather than trusting whatever the query string asked for.
    limit = max(1, min(limit, 200))

    subject = query.get("subject") or None
    if subject is not None and subject not in config.SUBJECTS:
        raise web.HTTPBadRequest(reason="unknown subject")

    until = None
    if query.get("until"):
        until = library.parse_stamp(query["until"])
        if until is None:
            raise web.HTTPBadRequest(reason="until must be an ISO timestamp")

    since = None
    if query.get("since"):
        since = library.parse_stamp(query["since"])
        if since is None:
            raise web.HTTPBadRequest(reason="since must be an ISO timestamp")

    page = request.app["monitor"].library.query(
        camera=query.get("camera") or None,
        kind=kind,
        subject=subject,
        search=query.get("q") or None,
        cursor=query.get("cursor") or None,
        limit=limit,
        until=until,
        starred=query.get("starred") == "1",
        since=since,
    )
    return web.json_response(page)


async def ask_library(request):
    """Turn a question in plain words into library filters, using the model.

    POST {"question": "the dog in the back yard last week", "zone": "..."}
    returns {"status": "ok", "filters": {...}} in the shape the library's own
    controls use, so the page shows what was understood and it can be changed.
    """
    monitor = request.app["monitor"]
    body = await _json_object(request)
    question = _text(body, "question").strip()
    if not question:
        return web.json_response({"status": "error", "message": "Ask something."})
    if len(question) > 300:
        return web.json_response({"status": "error", "message": "Ask more briefly."})
    zone = _text(body, "zone").strip() if isinstance(body.get("zone"), str) else ""
    stats = monitor.library.stats()
    context = {
        "cameras": {c["slug"]: c["camera"] or c["slug"] for c in stats["cameras"]},
        "subjects": list(config.SUBJECTS),
        "tags": list(stats["tags"])[:80],
        "zone": zone or None,
    }
    filters = await vision.interpret_search(monitor.session, question, context)
    if filters is None:
        return web.json_response(
            {
                "status": "error",
                "message": "The vision model could not answer. Try the search "
                "box's words and #tags instead.",
            }
        )
    return web.json_response({"status": "ok", "filters": filters})


async def archive_event(request):
    """Return one capture by id, for a link straight to it."""
    record = request.app["monitor"].library.find(request.match_info["event_id"])
    if record is None:
        raise web.HTTPNotFound(reason="unknown capture")
    return web.json_response(record)


async def star_event(request):
    """Star or unstar one capture. POST {"starred": true} or false."""
    monitor = request.app["monitor"]
    record = monitor.library.find(request.match_info["event_id"])
    if record is None:
        raise web.HTTPNotFound(reason="unknown capture")
    body = await _json_object(request)
    if not isinstance(body.get("starred"), bool):
        raise web.HTTPBadRequest(reason="starred must be true or false")
    return web.json_response(await monitor.set_starred(record, body["starred"]))


async def archive_stats(request):
    """Return archive totals and the cameras that appear in it."""
    return web.json_response(request.app["monitor"].library.stats())


async def known_people(request):
    """List the enrolled people and their reference frames."""
    return web.json_response({"people": request.app["monitor"].people.all()})


async def enroll(request):
    """Tag one saved capture as being a named person.

    The frame becomes a reference, which is why this takes an event rather
    than an upload: every example comes out of footage these cameras actually
    produced, at the angle and resolution they produce it at.
    """
    monitor = request.app["monitor"]
    body = await _json_object(request)

    name = _text(body, "name").strip()
    event_id = _text(body, "event").strip()
    if not name:
        return web.json_response({"status": "error", "message": "Name required."})

    record = monitor.library.find(event_id) if event_id else None
    if event_id and record is None:
        return web.json_response({"status": "error", "message": "Unknown capture."})

    try:
        person = await monitor.people.add(name)
    except ValueError as error:
        return web.json_response({"status": "error", "message": str(error)})

    added = None
    note = None
    if record is not None:
        # A frame showing two people is a poor example of either: filed under
        # one name it teaches the model that the other one is also them. The
        # confirmation is still worth recording, the picture is not.
        crowded = (record.get("people_count") or 0) > 1
        if crowded:
            note = (
                f"Noted as {person['name']}, but not kept as an example - "
                "there is more than one person in this clip."
            )
        else:
            image = await monitor.reference_frame(record)
            if image is None:
                return web.json_response(
                    {"status": "error", "message": "That capture has no usable frame."}
                )
            added = await monitor.people.add_reference(
                person["slug"], image, event_id=record["id"]
            )
        # Somebody has just said, in as many words, who this is. That outranks
        # anything the model guessed, so it is recorded on the capture too -
        # otherwise tagging changes nothing visible and looks like it failed.
        await monitor.confirm_person(record, person["name"])

    return web.json_response(
        {
            "status": "ok",
            "person": person["slug"],
            "added": added,
            "note": note,
            "event": record,
            "people": monitor.people.all(),
        }
    )


async def reject_person(request):
    """Record that one capture does not show a person the model suggested."""
    monitor = request.app["monitor"]
    record = monitor.library.find(request.match_info["event_id"])
    if record is None:
        raise web.HTTPNotFound(reason="unknown capture")
    body = await _json_object(request)
    name = _text(body, "reject").strip()
    if not name:
        raise web.HTTPBadRequest(reason="say who it is not")
    return web.json_response(await monitor.reject_person(record, name))


async def update_person(request):
    """Change one person's settings: for now, how sure a match must be."""
    monitor = request.app["monitor"]
    body = await _json_object(request)
    try:
        await monitor.people.set_min_confidence(
            request.match_info["slug"], _text(body, "min_confidence")
        )
    except ValueError as error:
        return web.json_response({"status": "error", "message": str(error)})
    return web.json_response({"status": "ok", "people": monitor.people.all()})


async def forget_person(request):
    """Remove one person, or one of their reference frames."""
    monitor = request.app["monitor"]
    slug = request.match_info["slug"]
    reference = request.query.get("reference")
    try:
        if reference:
            await monitor.people.remove_reference(slug, reference)
        elif not await monitor.people.remove(slug):
            raise web.HTTPNotFound(reason="no such person")
    except KeyError:
        raise web.HTTPNotFound(reason="no such person or reference") from None
    return web.json_response({"status": "ok", "people": monitor.people.all()})


def _scene_slug(request):
    """Return the camera slug a scene request is for, or answer 404.

    It becomes a filename, so only something slugify() would itself produce
    gets that far, and only with the experiment switched on.
    """
    if not config.SCENE_MEMORY:
        raise web.HTTPNotFound(reason="scene memory is turned off")
    slug = request.match_info["slug"]
    if not slug or slugify(slug) != slug:
        raise web.HTTPNotFound(reason="unknown camera")
    return slug


async def scene(request):
    """Return one camera's scene memory, or change it.

    POST {"notes": "..."} replaces the camera's notes; {"forget": "item"}
    takes one thing off its "usually here" list and keeps it off;
    {"restore": "item"} lets it back on; {"reset": true} forgets everything
    learned, keeping the notes; {"learn": true} relearns now.
    """
    monitor = request.app["monitor"]
    slug = _scene_slug(request)
    scenes = monitor.scenes
    if request.method == "GET":
        return web.json_response(scenes.view(slug))

    body = await _json_object(request)
    if "notes" in body:
        notes = _text(body, "notes")
        if len(notes) > config.SCENE_NOTES_MAX:
            raise web.HTTPBadRequest(
                reason=f"notes may be at most {config.SCENE_NOTES_MAX} characters"
            )
        return web.json_response(await scenes.set_notes(slug, notes))
    for key, action in (("forget", scenes.forget), ("restore", scenes.restore)):
        if key in body:
            item = _text(body, key).strip()
            if not item:
                raise web.HTTPBadRequest(reason=f"{key} needs an item")
            return web.json_response(await action(slug, item))
    if body.get("reset") is True:
        return web.json_response(await scenes.reset(slug))
    if body.get("learn") is True:
        if scenes.view(slug)["learning"]:
            return web.json_response(
                {"status": "error", "message": "Already learning this camera."}
            )
        if not scenes.view(slug)["clips"]:
            return web.json_response(
                {
                    "status": "error",
                    "message": "No clips from this camera described yet.",
                }
            )
        view = await monitor.learn_scene(slug)
        if view is None:
            return web.json_response(
                {
                    "status": "error",
                    "message": "Nothing learned. The server log says why.",
                }
            )
        return web.json_response(view)
    raise web.HTTPBadRequest(reason="nothing to change")


async def backfill(request):
    """Start describing saved clips that have none, and say how many there are."""
    monitor = request.app["monitor"]
    if request.method == "GET":
        return web.json_response(monitor.backfill_status())
    return web.json_response(monitor.start_backfill())


async def sync(request):
    """Pull the clips Blink still holds, and say how it is going."""
    monitor = request.app["monitor"]
    if request.method == "GET":
        return web.json_response(monitor.sync_status())
    return web.json_response(monitor.start_sync())


async def daily_summaries(request):
    """Change the daily summary settings, and say how the backlog stands.

    POST {"enabled": bool} turns summaries on or off, {"notify": bool} sends
    each night's to ntfy or not, {"email": bool} sends each night's by email,
    and {"scopes": [...]} picks what gets one - "camera", "location" and "all",
    at least one; any of them at once. Like the ntfy pause, these are the
    server's settings, so they hold for everyone.
    """
    monitor = request.app["monitor"]
    if request.method == "POST":
        body = await _json_object(request)
        changes = {
            key: body[key] for key in ("enabled", "notify", "email") if key in body
        }
        if not all(isinstance(v, bool) for v in changes.values()):
            raise web.HTTPBadRequest(
                reason="enabled, notify and email must be true or false"
            )
        if "scopes" in body:
            scopes = body["scopes"]
            if (
                not isinstance(scopes, list)
                or not scopes
                or not all(scope in daily.SCOPES for scope in scopes)
            ):
                raise web.HTTPBadRequest(
                    reason="scopes must list one or more of " + ", ".join(daily.SCOPES)
                )
            changes["scopes"] = scopes
        if not changes:
            raise web.HTTPBadRequest(reason="nothing to change")
        return web.json_response(await monitor.set_daily(**changes))
    return web.json_response(monitor.daily_status())


async def daily_backfill(request):
    """Start summarizing every past day that has none, or cancel that."""
    monitor = request.app["monitor"]
    if request.method == "DELETE":
        return web.json_response(monitor.cancel_daily_backfill())
    if not monitor.daily.enabled:
        raise web.HTTPConflict(reason="daily summaries are turned off")
    return web.json_response(monitor.start_daily_backfill())


async def camera_days(request):
    """List one camera's days, newest first, with their summaries."""
    monitor = request.app["monitor"]
    before = request.query.get("before") or None
    if before is not None and daily.parse_day(before) is None:
        raise web.HTTPBadRequest(reason="before must be YYYY-MM-DD")
    try:
        limit = max(1, min(int(request.query.get("limit") or 14), 60))
    except ValueError:
        raise web.HTTPBadRequest(reason="limit must be a number") from None
    page = monitor.daily.days(
        monitor.library.all(), request.match_info["slug"], before=before, limit=limit
    )
    return web.json_response(page)


async def camera_day(request):
    """Return one camera's day, for the library's heading over that day."""
    monitor = request.app["monitor"]
    day = daily.parse_day(request.match_info["day"])
    if day is None:
        raise web.HTTPBadRequest(reason="day must be YYYY-MM-DD")
    entry = monitor.daily.day(
        monitor.library.all(), request.match_info["slug"], day.isoformat()
    )
    return web.json_response(entry)


async def summarize_day(request):
    """Write the summary for one camera's day, and return it."""
    monitor = request.app["monitor"]
    if not monitor.daily.enabled:
        raise web.HTTPConflict(reason="daily summaries are turned off")
    day = daily.parse_day(request.match_info["day"])
    if day is None:
        raise web.HTTPBadRequest(reason="day must be YYYY-MM-DD")
    kind = daily.kind_of(request.match_info["slug"])
    if kind not in monitor.daily.scopes:
        return web.json_response(
            {
                "status": "error",
                "message": {
                    "camera": "Summaries of each camera are turned off.",
                    "location": "Summaries of each location are turned off.",
                    "all": "Summaries of all cameras together are turned off.",
                }[kind],
            }
        )
    # Today is still happening; a summary of half of it would read as all.
    if day.isoformat() >= monitor.daily.today_for(request.match_info["slug"]):
        return web.json_response(
            {"status": "error", "message": "That day is not over yet."}
        )
    try:
        entry = await monitor.summarize_day(request.match_info["slug"], day.isoformat())
    except LookupError:
        return web.json_response(
            {"status": "error", "message": "That day has no descriptions to summarize."}
        )
    if entry is None:
        return web.json_response(
            {
                "status": "error",
                "message": "The model gave nothing back. The server log says why.",
            }
        )
    return web.json_response({"status": "ok", "day": entry})


async def ntfy(request):
    """Pause or resume push notifications, and say whether they are paused.

    POST {"paused": true, "hours": 4} pauses for that long, and without hours
    until resumed; {"paused": false} resumes. The pause holds for everyone,
    since it is the server that sends them.
    """
    monitor = request.app["monitor"]
    if request.method == "POST":
        body = await _json_object(request)
        if body.get("paused"):
            hours = body.get("hours")
            if hours is not None:
                if isinstance(hours, bool) or not isinstance(hours, (int, float)):
                    raise web.HTTPBadRequest(reason="hours must be a number")
                limit = config.NTFY_MAX_PAUSE_HOURS
                if not 0 < hours <= limit:
                    reason = f"hours must be over 0 and at most {limit}"
                    raise web.HTTPBadRequest(reason=reason)
            await notify.pause(hours)
        else:
            await notify.resume()
        monitor.broadcast_ntfy()
    return web.json_response(notify.status())


async def notify_rules(request):
    """Return each camera's notification rules, or change some of them.

    POST {"cameras": [slug, ...], "snooze_hours": 4, "quiet": "22:00-06:00",
    "only": "unknown"}; any of the last three may be left out.
    """
    monitor = request.app["monitor"]
    if request.method == "POST":
        body = await _json_object(request)
        changes = {
            key: body[key] for key in ("snooze_hours", "quiet", "only") if key in body
        }
        try:
            await rules.update(body.get("cameras"), changes)
        except ValueError as error:
            return web.json_response({"status": "error", "message": str(error)})
    return web.json_response(
        {
            "status": "ok",
            "configured": notify.configured(),
            "cameras": rules.view(monitor.rule_cameras()),
        }
    )


async def service_worker(request):
    """Serve the Web Push service worker from the root scope."""
    del request
    path = STATIC_DIR / "sw.js"
    return web.FileResponse(
        path,
        headers={
            "Content-Type": "application/javascript",
            "Service-Worker-Allowed": "/",
        },
    )


async def push_key(request):
    """Return the server's VAPID public key when Web Push is configured."""
    del request
    return web.json_response(
        {
            "configured": webpush.configured(),
            "publicKey": config.VAPID_PUBLIC_KEY if webpush.configured() else "",
        }
    )


async def push_subscribe(request):
    """Save or remove a browser Web Push subscription."""
    if not webpush.configured():
        return web.json_response(
            {"status": "error", "message": "Web Push is not configured."},
            status=404,
        )
    body = await _json_object(request)
    if request.method == "DELETE":
        await webpush.unsubscribe(body.get("endpoint"))
        return web.json_response({"status": "ok"})
    try:
        await webpush.subscribe(body)
    except ValueError as error:
        raise web.HTTPBadRequest(reason=str(error)) from error
    return web.json_response({"status": "ok"})


async def email_settings(request):
    """Get or set the shared recipient address(es).

    POST {"to": "a@example.com, b@example.com"} sets them, and "" clears them.
    """
    if request.method == "POST":
        body = await _json_object(request)
        if "to" not in body or not isinstance(body["to"], str):
            raise web.HTTPBadRequest(reason="to must be a string")
        try:
            addresses = email.parse_recipients(body["to"])
        except ValueError:
            raise web.HTTPBadRequest(reason="to must be email address(es)") from None
        status = await email.set_recipient(addresses)
        request.app["monitor"].broadcast_email()
        return web.json_response(status)
    return web.json_response(email.status())


async def settings_screen(request):
    """Return every setting the UI manages, or save changes to them.

    POST {"set": {"KEY": "value"}, "reset": ["KEY"]} saves to settings.env
    after checking Blynky would still start with the result. "providers":
    [...] replaces the ordered list of vision providers, and
    "reset_providers": true forgets it. Nothing changes
    in the running app until it restarts.
    """
    if request.method == "POST":
        if not settings.editable():
            raise web.HTTPForbidden(reason="settings are read-only (SETTINGS_UI=0)")
        body = await _json_object(request)
        changes = body.get("set") or {}
        reset = body.get("reset") or []
        if not isinstance(changes, dict) or not isinstance(reset, list):
            raise web.HTTPBadRequest(reason="set must be an object, reset a list")
        if not all(isinstance(key, str) for key in reset):
            raise web.HTTPBadRequest(reason="reset must list setting names")
        provider_list = body.get("providers")
        reset_providers = body.get("reset_providers") is True
        try:
            view = await settings.update(changes, reset, provider_list, reset_providers)
        except ValueError as error:
            return web.json_response({"status": "error", "message": str(error)})
        return web.json_response({"status": "ok", **view})
    return web.json_response(settings.view())


def _settings_editable():
    if not settings.editable():
        raise web.HTTPForbidden(reason="settings are read-only (SETTINGS_UI=0)")


async def settings_history(request):
    """List earlier versions of the settings file."""
    return web.json_response({"versions": settings.history()})


async def settings_restore(request):
    """Put an earlier version of the settings file back."""
    _settings_editable()
    body = await _json_object(request)
    try:
        view = await settings.restore(body.get("id"))
    except ValueError as error:
        return web.json_response({"status": "error", "message": str(error)})
    return web.json_response({"status": "ok", **view})


async def settings_export(request):
    """Download the saved settings, without secrets."""
    return web.Response(
        text=settings.export_text(),
        content_type="text/plain",
        charset="utf-8",
        headers={"Content-Disposition": 'attachment; filename="blynky-settings.env"'},
    )


async def settings_import(request):
    """Replace the saved settings with an exported file's: {"text": "..."}."""
    _settings_editable()
    body = await _json_object(request)
    try:
        view, skipped = await settings.import_text(body.get("text"))
    except ValueError as error:
        return web.json_response({"status": "error", "message": str(error)})
    return web.json_response({"status": "ok", "skipped": skipped, **view})


async def provider_status(request):
    """Say how each vision provider has been doing since start-up."""
    return web.json_response({"providers": vision.status()})


async def provider_test(request):
    """Send one provider one small request, with the newest camera still."""
    body = await _json_object(request)
    try:
        entry = settings.test_entry(body)
    except ValueError as error:
        return web.json_response({"ok": False, "error": str(error)})
    monitor = request.app["monitor"]
    image = None
    recent = monitor.library.recent(1)
    if recent:
        image = await monitor.reference_frame(recent[0])
    result = await vision.test(monitor.session, entry, image)
    return web.json_response(result)


async def prometheus(request):
    """Serve the Prometheus metrics."""
    text = metrics.render(request.app["monitor"])
    return web.Response(text=text, content_type="text/plain", charset="utf-8")


async def restart(request):
    """Restart Blynky, so saved settings take effect.

    The answer goes out first; run.py does the restart once the server has
    shut down cleanly.
    """
    if not settings.editable():
        raise web.HTTPForbidden(reason="settings are read-only (SETTINGS_UI=0)")
    asyncio.get_running_loop().call_later(0.5, request.app["restart"].set)
    return web.json_response({"status": "ok"})


async def websocket(request):
    """Stream state and events to one browser."""
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)

    monitor = request.app["monitor"]
    queue = monitor.subscribe()
    await ws.send_json(monitor.snapshot())

    async def pump():
        while True:
            message = await queue.get()
            await ws.send_json(message)

    task = asyncio.create_task(pump())
    try:
        async for msg in ws:
            # The client never sends anything meaningful; this loop exists to
            # notice disconnects.
            if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                break
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        monitor.unsubscribe(queue)

    return ws


async def revalidate_ui(request, response):
    """Make the browser check the page and its assets for a newer copy.

    aiohttp sends static files with Last-Modified and nothing else, which lets
    a browser reuse its copy for days on a guess. After an upgrade that pairs
    the new page with the old script, and the UI breaks in ways a reload does
    not obviously fix. no-cache still keeps the copy; it only has to be
    confirmed, which costs a 304. Media is left alone: a capture never changes.
    """
    if request.path in ("/", "/login") or request.path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "no-cache")


def create_app(monitor, gate=None):
    """Build the aiohttp application.

    gate is the Auth to use, for tests; by default it follows AUTH_USER and
    AUTH_PASSWORD.
    """
    config.LATEST_DIR.mkdir(parents=True, exist_ok=True)
    config.EVENT_DIR.mkdir(parents=True, exist_ok=True)
    config.STILL_DIR.mkdir(parents=True, exist_ok=True)
    config.PEOPLE_DIR.mkdir(parents=True, exist_ok=True)

    # The guard first: a request for a name this server is not known by, or
    # from another site, is refused before the session is even looked at.
    gate = gate or auth.Auth()
    app = web.Application(middlewares=[guard.Guard().middleware, gate.middleware])
    app["monitor"] = monitor
    app["auth"] = gate
    # Set to ask run.py to shut down and start again.
    app["restart"] = asyncio.Event()
    gate.setup(app)
    app.on_response_prepare.append(revalidate_ui)
    app.on_response_prepare.append(guard.security_headers)
    app.router.add_get("/", index)
    app.router.add_get("/api/state", state)
    app.router.add_get("/api/diagnostics", diagnostics)
    app.router.add_post("/api/login", login)
    app.router.add_post("/api/2fa", submit_2fa)
    app.router.add_post("/api/snap", snap)
    app.router.add_get("/api/library", archive)
    app.router.add_get("/api/library/stats", archive_stats)
    app.router.add_post("/api/library/ask", ask_library)
    app.router.add_get("/api/library/event/{event_id}", archive_event)
    app.router.add_post("/api/library/event/{event_id}/star", star_event)
    app.router.add_get("/api/people", known_people)
    app.router.add_post("/api/people", enroll)
    app.router.add_delete("/api/people/{slug}", forget_person)
    app.router.add_post("/api/people/{slug}", update_person)
    app.router.add_post("/api/library/event/{event_id}/who", reject_person)
    app.router.add_get("/api/scenes/{slug}", scene)
    app.router.add_post("/api/scenes/{slug}", scene)
    app.router.add_get("/api/backfill", backfill)
    app.router.add_post("/api/backfill", backfill)
    app.router.add_get("/api/sync", sync)
    app.router.add_post("/api/sync", sync)
    app.router.add_get("/api/daily", daily_summaries)
    app.router.add_post("/api/daily", daily_summaries)
    app.router.add_post("/api/daily/backfill", daily_backfill)
    app.router.add_delete("/api/daily/backfill", daily_backfill)
    app.router.add_get("/api/daily/{slug}", camera_days)
    app.router.add_get("/api/daily/{slug}/{day}", camera_day)
    app.router.add_post("/api/daily/{slug}/{day}", summarize_day)
    app.router.add_get("/api/ntfy", ntfy)
    app.router.add_post("/api/ntfy", ntfy)
    app.router.add_get("/api/notify/rules", notify_rules)
    app.router.add_post("/api/notify/rules", notify_rules)
    app.router.add_get("/api/push/key", push_key)
    app.router.add_post("/api/push/subscribe", push_subscribe)
    app.router.add_delete("/api/push/subscribe", push_subscribe)
    app.router.add_get("/sw.js", service_worker)
    app.router.add_get("/api/email", email_settings)
    app.router.add_post("/api/email", email_settings)
    app.router.add_get("/api/settings", settings_screen)
    app.router.add_post("/api/settings", settings_screen)
    app.router.add_post("/api/restart", restart)
    app.router.add_get("/api/settings/history", settings_history)
    app.router.add_post("/api/settings/restore", settings_restore)
    app.router.add_get("/api/settings/export", settings_export)
    app.router.add_post("/api/settings/import", settings_import)
    app.router.add_get("/api/providers/status", provider_status)
    app.router.add_get("/metrics", prometheus)
    app.router.add_post("/api/providers/test", provider_test)
    app.router.add_get("/ws", websocket)
    # Only the folders that hold pictures and clips. DATA_DIR itself also holds
    # the settings files and, under Docker, the Blink credentials, none of
    # which a browser has any business fetching.
    for name, folder in (
        ("events", config.EVENT_DIR),
        ("latest", config.LATEST_DIR),
        ("stills", config.STILL_DIR),
        ("people", config.PEOPLE_DIR),
    ):
        app.router.add_static(f"/media/{name}/", folder)
    app.router.add_static("/static/", STATIC_DIR)
    return app
