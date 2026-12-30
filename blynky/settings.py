"""Settings edited from the web UI, kept in DATA_DIR/settings.env.

The file holds only what was changed in the UI, as KEY="value" lines, and it
wins over the real environment and .env. It has to: under Docker compose
passes .env in as the environment, so if the environment won, nothing saved
here would ever take effect. Resetting a setting in the UI takes it out of
the file, and whatever the environment or .env says applies again.

config reads everything once, at import, so a change takes effect on the next
start; the UI offers a restart. A change is checked first by importing config
in a separate process with the new values, so anything config would refuse
at start-up is refused here instead, before the file is touched. A file that
config cannot start with would otherwise lock the owner out of the UI that
could fix it.

Nothing here imports config: config imports this, before it reads a single
setting.
"""

import asyncio
import io
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import dotenv_values

from . import providers

ROOT = Path(__file__).resolve().parent.parent

# Set to a path to read settings from there instead, or to "" for none. Used
# by the check below; not something to set by hand.
FILE_OVERRIDE = "BLYNKY_SETTINGS_FILE"

# The environment as it was before this file was applied, .env included. A
# restart hands this on, not the environment as changed, or a setting reset
# in the UI would come back from the old process's copy of it.
ORIGINAL_ENV = {}

# What the file said when this process started, so the UI can tell whether a
# restart is needed.
LOADED = {}

PATH = None

# Each setting the UI may change. kind is text, secret, int, float, bool or
# choice. default is what config uses when nothing sets it, as the UI should
# show it. provider limits a setting to one VISION_PROVIDER. Left out on
# purpose: DATA_DIR and CREDFILE (where this file itself lives), HOST and
# PORT (Docker fixes them), the Docker-only compose variables, and the daily
# summary switches the settings menu already has.
GROUPS = [
    (
        "Vision model",
        [
            {
                "key": "PROVIDER_PAUSE",
                "label": "Pause between requests (seconds)",
                "kind": "float",
                "default": "0",
                "help": "For each provider that sets no pause of its own.",
            },
            {
                "key": "VISION_FAILOVER_COOLDOWN",
                "label": "Skip a failed provider for (seconds)",
                "kind": "int",
                "default": "300",
                "help": "While a later one answers, so a machine that is off "
                "does not cost every clip a timeout.",
            },
            {
                "key": "VISION_CONNECT_TIMEOUT",
                "label": "Connect timeout (seconds)",
                "kind": "int",
                "default": "10",
                "help": "How long to wait for a provider to accept the "
                "connection before trying the next.",
            },
            {
                "key": "MAX_FRAMES",
                "label": "Frames per clip",
                "kind": "int",
                "default": "4",
            },
            {
                "key": "MAX_TOKENS",
                "label": "Max tokens",
                "kind": "int",
                "default": "1500",
                "help": "Reasoning models spend some of these thinking.",
            },
            {
                "key": "VISION_TIMEOUT",
                "label": "Timeout (seconds)",
                "kind": "int",
                "default": "180",
            },
            {
                "key": "VISION_MAX_RETRIES",
                "label": "Retries on 429/503 or a timeout",
                "kind": "int",
                "default": "4",
                "help": "Only for the last provider tried: any other fails "
                "over to the next instead.",
            },
            {
                "key": "VISION_RETRY_DELAY",
                "label": "First retry delay (seconds)",
                "kind": "float",
                "default": "5.0",
            },
        ],
    ),
    (
        "Blink",
        [
            {
                "key": "POLL_SECONDS",
                "label": "Poll every (seconds)",
                "kind": "int",
                "default": "60",
                "help": "60 at the least: faster can overwhelm Blink's servers.",
            },
            {
                "key": "CATCH_UP",
                "label": "Describe events already on the server at start",
                "kind": "bool",
                "default": "0",
            },
            {
                "key": "SYNC_LIMIT",
                "label": "Sync now: clips per camera",
                "kind": "int",
                "default": "5",
            },
            {
                "key": "SYNC_DAYS",
                "label": "Sync now: days back",
                "kind": "int",
                "default": "2",
            },
            {
                "key": "SYSTEM_PREFIX",
                "label": "Name cameras System:Camera",
                "kind": "bool",
                "default": "0",
                "help": 'Renames every camera. See "Two cameras with the same '
                'name" in the guide before changing this on an archive.',
            },
            {
                "key": "CAMERA_RENAMES",
                "label": "Past renames",
                "kind": "text",
                "help": "Old Name=New Name, comma separated. Only for renames "
                "made before cameras.json existed.",
            },
        ],
    ),
    (
        "Describing",
        [
            {
                "key": "BACKFILL",
                "label": "Describe undescribed clips at start",
                "kind": "bool",
                "default": "1",
            },
            {
                "key": "BACKFILL_PAUSE",
                "label": "Pause between backlog clips (seconds)",
                "kind": "float",
                "default": "2",
            },
            {
                "key": "DESCRIBE_ATTEMPTS",
                "label": "Attempts per clip",
                "kind": "int",
                "default": "3",
            },
        ],
    ),
    (
        "Display",
        [
            {
                "key": "HISTORY",
                "label": "Events in the live feed",
                "kind": "int",
                "default": "50",
            },
            {
                "key": "PAGE_SIZE",
                "label": "Library page size",
                "kind": "int",
                "default": "60",
            },
            {
                "key": "TIMELINE",
                "label": "Timeline rows",
                "kind": "int",
                "default": "25",
            },
        ],
    ),
    (
        "Time",
        [
            {
                "key": "TZ",
                "label": "Time zone",
                "kind": "text",
                "help": "Such as America/New_York. A container is on UTC "
                "unless this is set.",
            },
            {
                "key": "LOCATION_TZ",
                "label": "Per-location time zones",
                "kind": "text",
                "help": "Only for a Blink system whose zone is wrong in the "
                "Blink app: The Cabin=America/Denver, comma separated.",
            },
        ],
    ),
    (
        "Daily summaries",
        [
            {
                "key": "DAILY_HOUR",
                "label": "Summarize yesterday after (hour)",
                "kind": "int",
                "default": "1",
            },
            {
                "key": "DAILY_MAX_CLIPS",
                "label": "Most clips per summary",
                "kind": "int",
                "default": "300",
            },
            {
                "key": "DAILY_PAUSE",
                "label": "Pause between days in a backfill (seconds)",
                "kind": "float",
                "default": "2",
            },
            {
                "key": "NTFY_DAILY_PRIORITY",
                "label": "Notification priority",
                "kind": "int",
                "default": "2",
            },
        ],
    ),
    (
        "Notifications",
        [
            {
                "key": "NTFY_URL",
                "label": "ntfy topic URL",
                "kind": "text",
                "help": "Empty sends nothing. Such as https://ntfy.sh/your-topic",
            },
            {
                "key": "NTFY_TOKEN",
                "label": "ntfy access token",
                "kind": "secret",
            },
            {
                "key": "NTFY_SUBJECTS",
                "label": "Notify for",
                "kind": "text",
                "default": "person",
                "help": "Any of person, animal, vehicle, package, comma separated.",
            },
            {
                "key": "NTFY_PRIORITY",
                "label": "Priority",
                "kind": "int",
                "default": "4",
                "help": "1 min, 3 default, 5 max.",
            },
            {
                "key": "NTFY_COOLDOWN",
                "label": "Per-camera cooldown (seconds)",
                "kind": "int",
                "default": "120",
            },
            {
                "key": "NTFY_INCIDENT_GAP",
                "label": "Group activity at a location (seconds)",
                "kind": "int",
                "default": "300",
                "help": "Activity without a gap this long is one incident, "
                "notified once, then again only for something new in it: a "
                "stranger, a recognised person, another kind of subject. 0 "
                "turns grouping off.",
            },
            {
                "key": "WEBHOOK_URL",
                "label": "Webhook URL",
                "kind": "text",
                "help": "Every described motion event is POSTed here as JSON, "
                "such as a Home Assistant webhook trigger: "
                "http://homeassistant.local:8123/api/webhook/<id>.",
            },
            {
                "key": "WEBHOOK_TOKEN",
                "label": "Webhook token",
                "kind": "secret",
                "help": "Sent as Authorization: Bearer <token>, if set.",
            },
            {
                "key": "NTFY_TIMEOUT",
                "label": "Timeout (seconds)",
                "kind": "int",
                "default": "15",
            },
            {
                "key": "NTFY_SYSTEM_TOPICS",
                "label": "A topic per Blink system",
                "kind": "bool",
                "help": 'Follows "Name cameras System:Camera" unless set.',
            },
            {
                "key": "BLYNKY_URL",
                "label": "This server's address",
                "kind": "text",
                "help": "Where a phone reaches Blynky, so tapping a "
                "notification opens the capture. A LAN, VPN or tailnet "
                "address only.",
            },
            {
                "key": "VAPID_PUBLIC_KEY",
                "label": "Web Push VAPID public key",
                "kind": "text",
                "help": "Optional. Set with the private key to enable "
                "direct browser/PWA push notifications.",
            },
            {
                "key": "VAPID_PRIVATE_KEY",
                "label": "Web Push VAPID private key",
                "kind": "secret",
            },
            {
                "key": "VAPID_SUBJECT",
                "label": "Web Push VAPID subject",
                "kind": "text",
                "help": "Optional contact URI such as mailto:you@example.com.",
            },
        ],
    ),
    (
        "Known people",
        [
            {
                "key": "IDENTIFY",
                "label": "Recognise enrolled people",
                "kind": "bool",
                "default": "1",
            },
            {
                "key": "IDENTIFY_MIN_CONFIDENCE",
                "label": "Least confidence for a match",
                "kind": "choice",
                "choices": ["low", "medium", "high"],
                "default": "high",
            },
            {
                "key": "IDENTIFY_CAMERA_CONFIDENCE",
                "label": "Least confidence, per camera",
                "kind": "text",
                "help": "Overrides the above for some cameras, such as "
                "Front Door=medium, Garage=high. A person's own setting, in "
                "Known people, wins over both.",
            },
            {
                "key": "MAX_REFERENCES",
                "label": "Reference frames per person",
                "kind": "int",
                "default": "5",
            },
            {
                "key": "IDENTIFY_MAX_IMAGES",
                "label": "Most reference frames per request",
                "kind": "int",
                "default": "12",
            },
            {
                "key": "IDENTIFY_TIMEOUT",
                "label": "Timeout (seconds)",
                "kind": "int",
                "default": "240",
            },
            {
                "key": "NTFY_KNOWN_PRIORITY",
                "label": "Notification priority for someone known",
                "kind": "int",
                "default": "2",
            },
            {
                "key": "NTFY_SKIP_KNOWN",
                "label": "No notification when everyone is known",
                "kind": "bool",
                "default": "0",
            },
        ],
    ),
    (
        "Scene memory (experimental)",
        [
            {
                "key": "SCENE_MEMORY",
                "label": "Learn what each camera usually sees",
                "kind": "bool",
                "default": "0",
            },
            {
                "key": "SCENE_LEARN_EVERY",
                "label": "Relearn every (clips)",
                "kind": "int",
                "default": "15",
            },
            {
                "key": "SCENE_OBSERVATIONS",
                "label": "Clips remembered",
                "kind": "int",
                "default": "40",
            },
            {
                "key": "SCENE_MAX_ITEMS",
                "label": "Most things on the list",
                "kind": "int",
                "default": "8",
            },
        ],
    ),
    (
        "Email",
        [
            {"key": "SMTP_HOST", "label": "SMTP server", "kind": "text"},
            {"key": "SMTP_PORT", "label": "Port", "kind": "int", "default": "587"},
            {
                "key": "SMTP_STARTTLS",
                "label": "STARTTLS",
                "kind": "bool",
                "default": "1",
            },
            {
                "key": "SMTP_SSL",
                "label": "SSL from the start (port 465)",
                "kind": "bool",
                "default": "0",
            },
            {"key": "SMTP_USER", "label": "Username", "kind": "text"},
            {"key": "SMTP_PASSWORD", "label": "Password", "kind": "secret"},
            {"key": "SMTP_FROM", "label": "From address", "kind": "text"},
        ],
    ),
    (
        "Retention",
        [
            {
                "key": "RETAIN_DAYS",
                "label": "Delete captures older than (days)",
                "kind": "int",
                "default": "0",
                "help": "0 keeps everything.",
            },
            {
                "key": "RETAIN_DRY_RUN",
                "label": "Dry run: log what would be deleted",
                "kind": "bool",
                "default": "0",
            },
        ],
    ),
    (
        "Access",
        [
            {
                "key": "AUTH_USER",
                "label": "Login username",
                "kind": "text",
                "help": "Set both username and password to require a login. "
                "Changing either signs every device out.",
            },
            {
                "key": "AUTH_PASSWORD",
                "label": "Login password",
                "kind": "secret",
                "help": "At least 8 characters.",
            },
            {
                "key": "AUTH_SESSION_DAYS",
                "label": "Stay signed in for (days)",
                "kind": "int",
                "default": "365",
            },
            {
                "key": "ALLOWED_HOSTS",
                "label": "Other names this server answers to",
                "kind": "text",
                "help": "Comma separated, such as nas.local. * turns the check off.",
            },
            {
                "key": "METRICS_TOKEN",
                "label": "Metrics token",
                "kind": "secret",
                "help": "Lets Prometheus read /metrics without signing in, "
                "sent as Authorization: Bearer <token>.",
            },
        ],
    ),
]

FIELDS = {field["key"]: field for _, fields in GROUPS for field in fields}

# The ordered list of vision providers, edited as a list rather than a field.
PROVIDERS_KEY = "VISION_PROVIDERS"

# Every key the file may hold. The single-provider settings are not on the
# screen any more, but a file saved before the list existed may hold them.
KEYS = {*FIELDS, PROVIDERS_KEY, *providers.LEGACY_KEYS}

# Longest value accepted for any one setting. Generous: the longest real one
# is a list of renames or zones.
MAX_LENGTH = 4000


def editable():
    """Whether the UI may change settings. SETTINGS_UI=0 makes it read-only."""
    return ORIGINAL_ENV.get("SETTINGS_UI", "1").strip() != "0"


def _path(data_dir):
    override = os.environ.get(FILE_OVERRIDE)
    if override is not None:
        return Path(override) if override else None
    return Path(data_dir) / "settings.env"


def read():
    """Return what the file holds now, for the keys the UI manages."""
    if PATH is None or not PATH.exists():
        return {}
    values = dotenv_values(PATH)
    return {k: v or "" for k, v in values.items() if k in KEYS}


def apply(data_dir):
    """Put the file's settings into os.environ, over whatever is there.

    Called by config before it reads anything.
    """
    global PATH, LOADED, ORIGINAL_ENV
    ORIGINAL_ENV = dict(os.environ)
    PATH = _path(data_dir)
    LOADED = read()
    os.environ.update(LOADED)


def _quote(value):
    """Quote a value the way python-dotenv reads it back unchanged."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def _write(values):
    """Replace the file, atomically, readable by this user only."""
    PATH.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Written by Blynky's settings screen. These win over the environment",
        "# and .env. Reset a setting in the UI, or delete its line, to fall back.",
    ]
    lines += [f"{key}={_quote(values[key])}" for key in sorted(values) if key in KEYS]
    _snapshot()
    tmp = PATH.with_name(PATH.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write("\n".join(lines) + "\n")
    os.replace(tmp, PATH)


# -- history, export and import ---------------------------------------------

# How many earlier versions of the file are kept, newest first.
HISTORY_KEEP = 20

_VERSION = re.compile(r"^settings-(\d{8}T\d{6}\d{6}Z)$")


def _history_dir():
    return PATH.parent / "settings-history"


def _snapshot():
    """Keep a copy of the file as it is now, before it is replaced."""
    if not PATH.exists():
        return
    folder = _history_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = folder / f"settings-{stamp}.env"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(PATH.read_bytes())
    for old in _versions()[HISTORY_KEEP:]:
        old.unlink(missing_ok=True)


def _versions():
    """Return the kept versions, newest first."""
    folder = _history_dir() if PATH else None
    if folder is None or not folder.is_dir():
        return []
    found = [p for p in folder.glob("settings-*.env") if _VERSION.match(p.stem)]
    return sorted(found, key=lambda p: p.stem, reverse=True)


def _values(path):
    return {k: v or "" for k, v in dotenv_values(path).items() if k in KEYS}


def history():
    """List earlier versions, newest first, with the keys each change touched.

    A version is the file as it was before a save; "changed" names what that
    save changed, by key only - a secret's value is never shown.
    """
    out = []
    after = read()
    for path in _versions():
        before = _values(path)
        changed = sorted(
            key
            for key in before.keys() | after.keys()
            if before.get(key) != after.get(key)
        )
        stamp = _VERSION.match(path.stem).group(1)
        when = datetime.strptime(stamp, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
        out.append(
            {
                "id": path.stem,
                "time": when.isoformat(timespec="seconds"),
                "changed": changed,
                "settings": len(before),
            }
        )
        after = before
    return out


async def restore(version):
    """Put an earlier version back, or raise ValueError.

    Restoring can itself be undone: the file as it is now becomes a version.
    """
    if not isinstance(version, str) or not _VERSION.match(version):
        raise ValueError("No such version.")
    # Pick from the files actually kept rather than building a path from
    # the request, so nothing outside the history folder can be named.
    path = next((kept for kept in _versions() if kept.stem == version), None)
    if path is None:
        raise ValueError("No such version.")
    values = _values(path)
    problem = await _starts_with(values)
    if problem:
        raise ValueError(f"That version would stop Blynky from starting: {problem}")
    _write(values)
    return view()


def _strip_keys(text):
    """Return VISION_PROVIDERS' JSON with every api_key left out."""
    try:
        entries = json.loads(text)
    except ValueError:
        return text
    if not isinstance(entries, list):
        return text
    for item in entries:
        if isinstance(item, dict):
            item.pop("api_key", None)
    return json.dumps(entries, separators=(",", ":"))


def export_text():
    """Return the settings file for download, without any secret in it.

    Secrets never leave the server: an export restored elsewhere keeps that
    server's own, and they are typed in again where there are none.
    """
    values = read()
    lines = [
        "# Blynky settings, exported "
        + datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "# Secrets are left out. Import this from Server settings, or copy it",
        "# to settings.env in the data folder.",
    ]
    for key in sorted(values):
        field = FIELDS.get(key)
        if field and field["kind"] == "secret":
            lines.append(f"# {key} is set, but not exported")
            continue
        value = _strip_keys(values[key]) if key == PROVIDERS_KEY else values[key]
        lines.append(f"{key}={_quote(value)}")
    return "\n".join(lines) + "\n"


async def import_text(text):
    """Replace the saved settings with an exported file's, or raise ValueError.

    Secrets the file leaves out keep their current values, as do the API keys
    of vision providers it names by the same id. Unknown names are skipped.
    Returns (view, skipped names).
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("That file is empty.")
    if len(text) > 200_000:
        raise ValueError("That file is too big to be a settings file.")
    parsed = dotenv_values(stream=io.StringIO(text))
    skipped = sorted(k for k in parsed if k not in KEYS)
    incoming = {k: v or "" for k, v in parsed.items() if k in KEYS}
    if not incoming:
        raise ValueError("That file has no Blynky settings in it.")
    current = read()
    for key, value in incoming.items():
        field = FIELDS.get(key)
        if field:
            problem = _check_value(field, value)
            if problem:
                raise ValueError(f"{field['label']} {problem}.")
    for key, field in FIELDS.items():
        if field["kind"] == "secret" and key not in incoming and current.get(key):
            incoming[key] = current[key]
    if incoming.get(PROVIDERS_KEY):
        try:
            entries = providers.parse_list(incoming[PROVIDERS_KEY])
        except ValueError as error:
            raise ValueError(str(error)) from None
        keys = {item["id"]: item["api_key"] for item in _current_providers(current)}
        for item in entries:
            if (
                isinstance(item, dict)
                and not item.get("api_key")
                and keys.get(item.get("id"))
            ):
                item["api_key"] = keys[item["id"]]
        incoming[PROVIDERS_KEY] = json.dumps(entries, separators=(",", ":"))
    problem = await _starts_with(incoming)
    if problem:
        raise ValueError(problem)
    _write(incoming)
    return view(), skipped


def _check_value(field, value):
    """Return why a value cannot be right for this field, or None."""
    if len(value) > MAX_LENGTH:
        return "is too long"
    if "\0" in value:
        return "contains a null character"
    kind = field["kind"]
    if kind == "int":
        try:
            int(value)
        except ValueError:
            return "must be a whole number"
    elif kind == "float":
        try:
            float(value)
        except ValueError:
            return "must be a number"
    elif kind == "bool":
        if value not in ("0", "1"):
            return "must be on or off"
    elif kind == "choice":
        if value not in field["choices"]:
            return "must be one of " + ", ".join(field["choices"])
    if "\n" in value or "\r" in value:
        return "must be one line"
    return None


async def _starts_with(values):
    """Return config's complaint about these settings, or None if it starts."""
    env = {**ORIGINAL_ENV, **values, FILE_OVERRIDE: ""}
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import blynky.config",
        cwd=ROOT,
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=30)
    except TimeoutError:
        process.kill()
        return "Checking the new settings took too long."
    if process.returncode == 0:
        return None
    lines = [line for line in stderr.decode(errors="replace").splitlines() if line]
    return lines[-1] if lines else "These settings stop Blynky from starting."


def _effective(saved):
    """Return the settings as the next start would see them."""
    return {**ORIGINAL_ENV, **saved}


def _current_providers(saved):
    """Return the providers the next start would use, or [] if it cannot start."""
    env = _effective(saved)
    try:
        pause = float(env.get("PROVIDER_PAUSE") or 0)
    except ValueError:
        pause = 0.0
    try:
        return providers.resolve(env, pause)
    except ValueError:
        return []


def _providers_source(saved):
    keys = (PROVIDERS_KEY, *providers.LEGACY_KEYS)
    if any(key in saved for key in keys):
        return "settings"
    if any(ORIGINAL_ENV.get(key, "") != "" for key in keys):
        return "environment"
    return "default"


def _new_providers(submitted, saved):
    """Turn the list the browser sent into VISION_PROVIDERS' JSON.

    The browser never has an API key to send back, so an entry sent without
    one keeps the key its id had, unless it asks for "clear_key". Raises
    ValueError for anything wrong.
    """
    if not isinstance(submitted, list) or not submitted:
        raise ValueError("List at least one vision provider.")
    if len(submitted) > providers.MAX_PROVIDERS:
        raise ValueError(f"At most {providers.MAX_PROVIDERS} vision providers.")
    known = {item["id"]: item for item in _current_providers(saved)}
    entries, ids = [], set()
    for number, raw in enumerate(submitted, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"Provider {number} must be an object.")
        raw = dict(raw)
        if not isinstance(raw.get("id"), str) or not raw["id"] or raw["id"] in ids:
            raw["id"] = providers.new_id()
        if raw.pop("clear_key", False) is True:
            raw["api_key"] = ""
        elif not raw.get("api_key") and raw["id"] in known:
            raw["api_key"] = known[raw["id"]]["api_key"]
        for key in ("url", "model", "api_key"):
            value = raw.get(key)
            if isinstance(value, str) and ("\n" in value or "\r" in value):
                raise ValueError(f"Provider {number}: {key} must be one line.")
        item = providers.entry(raw, number, 0.0)
        # "legacy" names the single-provider settings, which this replaces.
        if item["id"] == "legacy":
            item["id"] = providers.new_id()
        ids.add(item["id"])
        entries.append(item)
    return providers.dump(entries)


def test_entry(raw):
    """Turn one provider card, saved or not, into an entry to test, or raise.

    The browser never has an API key to send, so a card that sends none uses
    the key its id has, in the settings file or else in the running config.
    """
    if not isinstance(raw, dict):
        raise ValueError("Send one provider to test.")
    raw = dict(raw)
    raw.pop("clear_key", None)
    if not raw.get("api_key") and isinstance(raw.get("id"), str):
        try:
            known = _current_providers(read())
        except ValueError:
            known = []
        from . import config

        for item in [*known, *config.VISION_PROVIDERS]:
            if item["id"] == raw["id"]:
                raw["api_key"] = item["api_key"]
                break
    return providers.entry(raw, 1, 0.0)


async def update(changes, reset, provider_list=None, reset_providers=False):
    """Save changes ({key: value}) and resets ([key]), or raise ValueError.

    A secret sent as "" is left as it was: the browser never has its value to
    send back. provider_list replaces the ordered list of vision providers;
    reset_providers forgets it, so the environment's applies again.
    """
    if PATH is None:
        raise ValueError("No settings file is in use.")
    for key in [*changes, *reset]:
        if key not in FIELDS:
            raise ValueError(f"{key} is not a setting this screen can change.")
    values = read()
    if reset_providers or provider_list is not None:
        new = None if reset_providers else _new_providers(provider_list, values)
        for key in (PROVIDERS_KEY, *providers.LEGACY_KEYS):
            values.pop(key, None)
        if new:
            values[PROVIDERS_KEY] = new
    for key, value in changes.items():
        if not isinstance(value, str):
            raise ValueError(f"{key} must be text.")
        field = FIELDS[key]
        if field["kind"] == "secret" and value == "":
            continue
        problem = _check_value(field, value)
        if problem:
            raise ValueError(f"{field['label']} {problem}.")
        values[key] = value
    for key in reset:
        values.pop(key, None)
    problem = await _starts_with(values)
    if problem:
        raise ValueError(problem)
    _write(values)
    return view()


def view():
    """Describe every setting for the UI. Secrets say only whether they're set."""
    saved = read()
    groups = []
    for title, fields in GROUPS:
        items = []
        for field in fields:
            key = field["key"]
            if key in saved:
                source, value = "settings", saved[key]
            elif ORIGINAL_ENV.get(key, "") != "":
                source, value = "environment", ORIGINAL_ENV[key]
            else:
                source, value = "default", None
            item = {**field, "source": source}
            if field["kind"] == "secret":
                item["set"] = bool(value)
            else:
                item["value"] = value
            items.append(item)
        groups.append({"title": title, "fields": items})
    listed = [
        {
            "id": item["id"],
            "provider": item["provider"],
            "url": item["url"],
            "model": item["model"],
            "key_set": bool(item["api_key"]),
            "pause": item["pause"] if item["pause_set"] else None,
            "reasoning": item["reasoning"],
            "tasks": item["tasks"],
        }
        for item in _current_providers(saved)
    ]
    return {
        "groups": groups,
        "providers": {
            "list": listed,
            "source": _providers_source(saved),
            "kinds": list(providers.KINDS),
            "reasoning": list(providers.REASONING),
            "tasks": list(providers.TASKS),
            "defaults": providers.DEFAULTS,
        },
        "editable": editable(),
        "file": str(PATH) if PATH else None,
        "restart": saved != LOADED,
    }


def restart():
    """Replace this process with a fresh copy of itself, on the original env.

    Run after the server has shut down. Under Docker this is PID 1 replacing
    itself, so the container never stops.
    """
    os.execve(sys.executable, [sys.executable, *sys.argv], ORIGINAL_ENV)
