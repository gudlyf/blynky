"""Runtime configuration, all overridable by environment variable."""

import os
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from slugify import slugify

from . import providers, settings

ROOT = Path(__file__).resolve().parent.parent

# Values already in the real environment win; .env only fills the gaps.
load_dotenv(ROOT / ".env")

# Then what the settings screen saved, over both: see settings.py for why it
# has to win. DATA_DIR itself cannot be set there, since it says where to look.
settings.apply(os.environ.get("DATA_DIR") or ROOT / "data")

# Python reads TZ once, at startup, so a TZ that only .env supplied - running
# outside Docker - would otherwise be ignored. Windows has no tzset.
if os.environ.get("TZ", "").strip() and hasattr(time, "tzset"):
    time.tzset()


def _number(name, default, kind, noun):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return kind(raw)
    except ValueError:
        # One line naming the setting, not a traceback from deep in import.
        raise SystemExit(f"{name} must be {noun}, not {raw!r}.") from None


def _int(name, default):
    return _number(name, default, int, "a whole number")


def _float(name, default):
    return _number(name, default, float, "a number")


CREDFILE = os.environ.get("CREDFILE", str(ROOT / ".blink_creds.json"))
DATA_DIR = Path(os.environ.get("DATA_DIR", str(ROOT / "data")))
EVENT_DIR = DATA_DIR / "events"
LATEST_DIR = DATA_DIR / "latest"
# Every still the refresh button produces is kept here. LATEST_DIR only
# ever holds the current picture, so without this the older ones are lost.
STILL_DIR = DATA_DIR / "stills"
# The text of every sidecar in one file, so a restart need not open them all.
# Only a cache: it is checked against the files, and can be deleted any time.
LIBRARY_INDEX = DATA_DIR / ".library-index.json"

# blinkpy's README warns that calls faster than 60s can overwhelm Blink's
# servers, so this is floored rather than merely defaulted.
POLL_SECONDS = max(60, _int("POLL_SECONDS", 60))

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = _int("PORT", 8080)


# The vision models to ask, in order: when one fails - unreachable, an error,
# or a reply that cannot be used - the next is tried. VISION_PROVIDERS lists
# them as JSON; without it, VISION_PROVIDER and its OLLAMA_*, GEMINI_* or
# OPENAI_COMPAT_* settings name one, as before. See providers.py.
VISION_PAUSE = _float("PROVIDER_PAUSE", 0)
try:
    VISION_PROVIDERS = providers.resolve(os.environ, VISION_PAUSE)
except ValueError as error:
    raise SystemExit(str(error)) from None

# The first choice, for what reports a single provider and model.
VISION_PROVIDER = VISION_PROVIDERS[0]["provider"]
VISION_URL = VISION_PROVIDERS[0]["url"]
VISION_MODEL = VISION_PROVIDERS[0]["model"]
VISION_API_KEY = VISION_PROVIDERS[0]["api_key"]
VISION_PAUSE = VISION_PROVIDERS[0]["pause"]

# Seconds a provider that has just failed is passed over, while a later one
# answers. Without this, a model whose machine is off would cost every clip
# a full timeout before the next one is asked. When every provider is in its
# cooldown they are all tried anyway, in order.
VISION_FAILOVER_COOLDOWN = _int("VISION_FAILOVER_COOLDOWN", 300)

# Seconds to wait for a provider to accept the connection. Separate from the
# timeouts below, which allow for a slow model: a machine that is off can
# otherwise hold a connection attempt for over a minute before it fails.
VISION_CONNECT_TIMEOUT = _int("VISION_CONNECT_TIMEOUT", 10)

MAX_FRAMES = _int("MAX_FRAMES", 4)
# Reasoning models spend tokens thinking before they answer, so this needs
# headroom well beyond the length of the description itself.
MAX_TOKENS = _int("MAX_TOKENS", 1500)
VISION_TIMEOUT = _int("VISION_TIMEOUT", 180)

# Max retries on transient errors (429 Rate Limit, 503 High Demand). With a
# later provider to fall back on, a timeout is not retried: the next one is
# asked instead.
VISION_MAX_RETRIES = _int("VISION_MAX_RETRIES", 4)
VISION_RETRY_DELAY = _float("VISION_RETRY_DELAY", 5.0)

# Describe events already on the server when the app starts.
CATCH_UP = os.environ.get("CATCH_UP") == "1"

# How many past events to keep in the in-memory feed. The archive on disk
# keeps everything regardless; this only bounds what a fresh page load gets.
HISTORY = _int("HISTORY", 50)

# How many captures one page of the library view asks for at a time.
PAGE_SIZE = _int("PAGE_SIZE", 60)

# How many motion events the timeline lists: the one under the camera grid,
# and the per-camera one in the detail view.
TIMELINE = _int("TIMELINE", 25)

# How many times a saved clip may be sent to the model before the archive
# stops offering it. Without a cap, a clip the model can never handle would be
# retried on every restart for as long as it is kept.
DESCRIBE_ATTEMPTS = _int("DESCRIBE_ATTEMPTS", 3)

# Describe saved clips that have no description at start-up. Unlike CATCH_UP
# this never touches Blink - the media is already on disk.
BACKFILL = os.environ.get("BACKFILL", "1") != "0"

# Seconds to wait between clips while working through that backlog. Live
# motion and the refresh button share the one model, so a long backlog has to
# leave gaps rather than hold the lock end to end.
BACKFILL_PAUSE = _float("BACKFILL_PAUSE", 2)

# How many recent clips per camera the "Sync now" button pulls. Blink records
# a burst of clips when something moves, so this is a handful rather than one.
SYNC_LIMIT = _int("SYNC_LIMIT", 5)

# How far back that button asks Blink's cloud feed for clips. The sync
# module's own storage is read whole, so this only bounds the cloud query.
SYNC_DAYS = _int("SYNC_DAYS", 2)

# Delete archived captures older than this many days. 0 keeps everything,
# which is the default: an existing install must not start deleting footage
# because it was upgraded. Age is read from the capture's own timestamp.
RETAIN_DAYS = _int("RETAIN_DAYS", 0)

# Log what would be deleted and delete nothing. Worth one run before trusting
# a new RETAIN_DAYS with a month of footage.
RETAIN_DRY_RUN = os.environ.get("RETAIN_DRY_RUN") == "1"

# What the model is allowed to report seeing. The vocabulary is closed on
# purpose: a filter or an alert rule can be written against these, which is
# not true of free prose. Anything outside the list belongs in the summary.
SUBJECTS = ("person", "animal", "vehicle", "package")

# Finer tags the model may add on top of SUBJECTS, closed for the same reason.
# Kept short and capped per clip: a tag that is on everything finds nothing.
# Each subject, and each recognised person's name, is a tag as well, and so
# are a few derived from what is already known: "group" for two or more
# people, "night" for dark or infrared footage, and "unknown" for a person
# nobody was recognised as.
DETAILS = ("dog", "cat", "deer", "bird", "bicycle", "delivery")
MAX_DETAILS = 3

# Reference frames for the people the model is asked to recognise.
PEOPLE_DIR = DATA_DIR / "people"

# Every name each camera has gone by, keyed by Blink's id for it. Clips on a
# sync module's card keep the name the camera had when they were recorded, so
# without this a renamed camera's clips belong to nobody.
CAMERA_NAMES = DATA_DIR / "cameras.json"

# Renames made before the app was recording names, as Old Name=New Name pairs
# separated by commas. Only needed once: renames seen while it runs, or between
# one run and the next, are picked up on their own.
CAMERA_RENAMES = dict(
    (old.strip(), new.strip())
    for old, sep, new in (
        pair.partition("=") for pair in os.environ.get("CAMERA_RENAMES", "").split(",")
    )
    if sep and old.strip() and new.strip()
)

# Call each camera "System:Camera" - "Cabin:Driveway", "Home:Driveway" -
# rather than by its name alone. Blink only keeps names unique within one
# system, so an account with two systems can have two cameras of the same name,
# and without this only one of them is seen. Off by default. Turning it on is
# a rename of every camera, handled as any rename is: see the guide.
SYSTEM_PREFIX = os.environ.get("SYSTEM_PREFIX") == "1"

# Guess who a person is, when any have been enrolled. No people enrolled means
# this never runs, so it costs nothing until it is used.
IDENTIFY = os.environ.get("IDENTIFY", "1") != "0"

# References kept per person. Spread them over several days rather than one
# event: testing showed the model matches build and posture across a change of
# clothes, but only when it has seen more than one day's worth.
MAX_REFERENCES = _int("MAX_REFERENCES", 5)

# Total reference images sent in one identification. Every one costs prompt
# space on every person event, so the gallery is capped and filled round-robin
# rather than letting one well-photographed person crowd out the rest.
IDENTIFY_MAX_IMAGES = _int("IDENTIFY_MAX_IMAGES", 12)

# A gallery plus the clip's frames is a much bigger request than a plain
# description, so it gets its own, longer, ceiling.
IDENTIFY_TIMEOUT = _int("IDENTIFY_TIMEOUT", 240)

# The least confidence that counts as a match. Deliberately strict, because
# the two mistakes do not cost the same: failing to recognise someone just
# means the normal alert arrives, while a wrong match quietly downgrades the
# alert about a stranger - which is the one you wanted. Testing produced a
# medium-confidence match on evidence as thin as "lean build and dark hair".
IDENTIFY_MIN_CONFIDENCE = os.environ.get("IDENTIFY_MIN_CONFIDENCE", "high")

# Per-camera overrides of IDENTIFY_MIN_CONFIDENCE, such as
# "Front Door=medium, Garage=high". A person's own setting (in the people
# dialog) wins over both.
IDENTIFY_CAMERA_CONFIDENCE = os.environ.get("IDENTIFY_CAMERA_CONFIDENCE", "")

IDENTIFY_SYSTEM_PROMPT = (
    "You identify whether a person in security camera footage is someone "
    "already known. You are shown labeled reference images of known people, "
    "then frames from one new clip. These are low-resolution wide-angle "
    "frames and faces are rarely legible, so judge on build, posture, hair, "
    "gait and context. Clothing changes from day to day and is weak evidence "
    "on its own. Answering unknown is correct and expected whenever you are "
    "not confident, and is far better than a wrong name."
)

IDENTIFY_PROMPT = (
    "Reply with JSON and nothing else:\n"
    '{"who": [], "confidence": "low|medium|high", "why": "..."}\n'
    "who: the names of people from the references above that you recognise in "
    "the new frames. Use an empty list when you recognise nobody, including "
    "when the people present are strangers. Name everyone you do recognise; "
    "there may be more than one, or none.\n"
    "confidence: how sure you are.\n"
    "why: a few words on what you matched on."
)

# Experimental. Teach each camera what its scene normally looks like, so the
# descriptions stop announcing the two cars that are always in the driveway.
# The model lists what stayed still in every clip; every so often those lists
# are folded into a short "usually here" list for that camera, which is sent
# with each later clip alongside any notes written for it ("the silver SUV is
# Deb's"). Off unless set: it changes what the descriptions say, and the
# learning is one more text-only model call per SCENE_LEARN_EVERY clips.
SCENE_MEMORY = os.environ.get("SCENE_MEMORY") == "1"
SCENE_DIR = DATA_DIR / "scenes"

# Clips described between one relearning of a camera's scene and the next,
# and before the first.
SCENE_LEARN_EVERY = max(3, _int("SCENE_LEARN_EVERY", 15))

# How many clips' worth of "what stayed still" each camera remembers, and so
# how far back a relearning looks. A car sold last month drops out on its own.
SCENE_OBSERVATIONS = max(SCENE_LEARN_EVERY, _int("SCENE_OBSERVATIONS", 40))

# The most things one camera's "usually here" list may hold. Each is sent
# with every clip from that camera.
SCENE_MAX_ITEMS = _int("SCENE_MAX_ITEMS", 8)

# The longest a camera's notes may be, in characters.
SCENE_NOTES_MAX = 1000

SCENE_LEARN_SYSTEM_PROMPT = (
    "You maintain a short list of what is normally visible in one security "
    "camera's view, so that its clip descriptions can leave those things out. "
    "You are given lists of the stationary things seen in recent clips, one "
    "line per clip. Be conservative: an item belongs on the list only if it "
    "appears in roughly half the clips or more. Never list people or animals."
)

SCENE_LEARN_PROMPT = (
    "Reply with JSON and nothing else, in exactly this shape:\n"
    '{"usual": ["...", "..."]}\n'
    "usual: at most " + str(SCENE_MAX_ITEMS) + " short phrases, each naming "
    'one thing normally in view, such as "silver SUV parked on the left". '
    "Merge different wordings of the same thing into one phrase. Where the "
    "owner's notes name a thing, use their name for it. Use an empty list if "
    "nothing recurs."
)

# Where to push a notification when a camera sees something worth knowing.
# Empty means the feature is inert, which is the default: nothing leaves this
# machine until a topic is named.
NTFY_URL = os.environ.get("NTFY_URL", "").strip()

# Optional Web Push (VAPID) keys for pushing directly to browsers/PWAs (for
# example an installed Android app) without ntfy. Empty means disabled.
VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "").strip()
WEBPUSH_STATE = DATA_DIR / "webpush.json"

# Where this server is reached from a phone, such as https://blynky.home.lan
# or http://192.168.1.20:8080. Set, tapping a notification opens the capture it
# is about. Without AUTH_USER Blynky has no login, so this should be an address
# only you can reach - a LAN, a VPN or a tailnet - and never a port open to the
# internet. It also travels inside every notification, so anyone subscribed to
# the topic sees it.
BLYNKY_URL = os.environ.get("BLYNKY_URL", "").strip().rstrip("/")
if BLYNKY_URL and not BLYNKY_URL.startswith(("http://", "https://")):
    raise SystemExit("BLYNKY_URL must start with http:// or https://.")

# Names, beside BLYNKY_URL's, that this server answers to, comma separated:
# nas.local, blynky.home.lan. An IP address and localhost always work. Any
# other name is refused, which is what stops a web page from reaching this
# server through a DNS name it controls (DNS rebinding). * turns the check off.
ALLOWED_HOSTS = {
    part.strip().lower().rstrip(".")
    for part in os.environ.get("ALLOWED_HOSTS", "").split(",")
    if part.strip()
}

# An optional login in front of the whole UI: one username and password, set
# here, nothing to do with the Blink account. Off unless both are set, so an
# existing install behaves as before. It keeps a stranger who reaches the
# port from the cameras; it does not make plain HTTP private, so the advice
# to stay behind tailscale serve or another HTTPS proxy stands.
AUTH_USER = os.environ.get("AUTH_USER", "").strip()
AUTH_PASSWORD = os.environ.get("AUTH_PASSWORD", "")
if bool(AUTH_USER) != bool(AUTH_PASSWORD):
    raise SystemExit("Set both AUTH_USER and AUTH_PASSWORD, or neither.")
if AUTH_PASSWORD and len(AUTH_PASSWORD) < 8:
    raise SystemExit("AUTH_PASSWORD must be at least 8 characters.")
AUTH_ENABLED = bool(AUTH_USER and AUTH_PASSWORD)

# How long one sign-in lasts, in days. Long on purpose: a phone signs in once.
# Each use in the second half of that time starts it over, so a device used
# now and then never has to sign in again.
AUTH_SESSION_DAYS = max(1, _int("AUTH_SESSION_DAYS", 365))

# Lets a Prometheus scraper read /metrics without signing in, by sending
# "Authorization: Bearer <token>". Unset, /metrics needs a login like
# everything else (or nothing, with no login set up).
METRICS_TOKEN = os.environ.get("METRICS_TOKEN", "").strip()

# The key sessions are signed with, made on first use. Deleting it signs out
# every device; so does changing AUTH_USER or AUTH_PASSWORD.
SESSION_SECRET = DATA_DIR / ".session_secret"

# Send each system's notifications to a topic of its own: <system>-<topic>
# beside NTFY_URL's, such as https://ntfy.sh/cabin-mytopic, so a phone can
# subscribe to one place and not another. ntfy allows only letters, digits,
# - and _ in a topic name, so the system's name is slugified. Anything not tied
# to one system, such as a summary of every camera, still goes to NTFY_URL.
# Follows SYSTEM_PREFIX unless set.
NTFY_SYSTEM_TOPICS = (
    os.environ.get("NTFY_SYSTEM_TOPICS", "1" if SYSTEM_PREFIX else "0") == "1"
)

# Which subjects are worth a notification. People, by default: animals,
# vehicles and weather are most of what these cameras see, and alerting on
# them is how notifications end up muted.
NTFY_SUBJECTS = tuple(
    name.strip()
    for name in os.environ.get("NTFY_SUBJECTS", "person").split(",")
    if name.strip()
)

# ntfy's own scale: 1 min, 3 default, 5 max.
NTFY_PRIORITY = _int("NTFY_PRIORITY", 4)
NTFY_TIMEOUT = _int("NTFY_TIMEOUT", 15)

# An access token for an ntfy server that requires one (ntfy token add, on
# the server), sent as a Bearer token. Better than a user:password in
# NTFY_URL, which ends up anywhere the URL is shown.
NTFY_TOKEN = os.environ.get("NTFY_TOKEN", "").strip()

# Priority for someone the model recognised. The default keeps them but drops
# them below a stranger, which is the whole point of enrolling anyone.
NTFY_KNOWN_PRIORITY = _int("NTFY_KNOWN_PRIORITY", 2)

# Say nothing at all when everyone seen is a known face.
NTFY_SKIP_KNOWN = os.environ.get("NTFY_SKIP_KNOWN") == "1"

# Seconds one camera must wait before it may notify again. A camera stuck
# facing a swaying branch would otherwise spend the daily quota by morning.
NTFY_COOLDOWN = _int("NTFY_COOLDOWN", 120)

# Seconds without activity at a location (a Blink system) that end an
# incident. Within one, a push goes out only for something new: a kind of
# subject, a person recognised, or somebody unrecognised, not yet pushed
# about. 0 turns grouping off, leaving only NTFY_COOLDOWN per camera.
NTFY_INCIDENT_GAP = _int("NTFY_INCIDENT_GAP", 300)

# Where to POST every described motion event as JSON, such as a Home
# Assistant webhook trigger: http://homeassistant.local:8123/api/webhook/<id>.
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "").strip()
if WEBHOOK_URL and not WEBHOOK_URL.startswith(("http://", "https://")):
    raise SystemExit("WEBHOOK_URL must start with http:// or https://.")
# Sent as "Authorization: Bearer <token>", for receivers that want one.
WEBHOOK_TOKEN = os.environ.get("WEBHOOK_TOKEN", "").strip()
WEBHOOK_TIMEOUT = _int("WEBHOOK_TIMEOUT", 10)

# Where a pause set from the settings menu is kept, so a restart does not
# quietly turn notifications back on before the time someone asked for.
NTFY_STATE = DATA_DIR / "ntfy.json"

# The longest pause the settings menu may ask for, in hours. "Until turned
# back on" is separate and has no limit.
NTFY_MAX_PAUSE_HOURS = 24 * 7

# One short account of each camera's day, written by the model from that day's
# descriptions. Off unless switched on, from the settings menu or here: it is
# one more model call per camera per day, and a backfill is one per day held.
# A day runs midnight to midnight in the server's time zone, so set TZ (for
# example TZ=America/New_York) when the server does not run on local time -
# a container runs on UTC unless told otherwise.
DAILY_SUMMARIES = os.environ.get("DAILY_SUMMARIES") == "1"
DAILY_DIR = DATA_DIR / "daily"
# The switch in the settings menu, kept so a restart remembers it. Once it has
# been used it wins over DAILY_SUMMARIES.
DAILY_STATE = DATA_DIR / "daily.json"

# What gets a summary: "camera" (each camera), "location" (each Blink system,
# all its cameras together) and "all" (every camera together), comma separated,
# in any combination. The settings menu has these too, and wins once used.
DAILY_SCOPES = [
    scope
    for scope in (
        part.strip().lower()
        for part in os.environ.get("DAILY_SCOPES", "camera").split(",")
    )
    if scope in ("camera", "location", "all")
] or ["camera"]

# Push each camera's summary of yesterday to ntfy as it is written. The
# settings menu has a switch for this too, which wins once used. Only the
# summary written unasked each night is sent - never a backfill, which would
# be a notification for every day in the archive.
NTFY_DAILY = os.environ.get("NTFY_DAILY") == "1"
# Low by default: it lands in the small hours, and is reading, not an alert.
NTFY_DAILY_PRIORITY = _int("NTFY_DAILY_PRIORITY", 2)

# Email yesterday's summaries, all in one message once they are written,
# using standard SMTP. The settings menu has a switch for this and the
# recipient address(es), which are set there rather than here.
SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = _int("SMTP_PORT", 587)
SMTP_STARTTLS = os.environ.get("SMTP_STARTTLS", "1") == "1"
SMTP_SSL = os.environ.get("SMTP_SSL") == "1"
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "").strip()
SMTP_FROM = os.environ.get("SMTP_FROM", "").strip()
EMAIL_STATE = DATA_DIR / "email.json"
EMAIL_DAILY = os.environ.get("EMAIL_DAILY") == "1"

# Hour of the day, local time, after which yesterday is summarized. An hour's
# grace lets the last clips before midnight finish being described first.
DAILY_HOUR = _int("DAILY_HOUR", 1)

# The most clip descriptions one summary is written from. A camera facing a
# road can log hundreds a day, and past a point more lines add tokens, not
# insight; a day over the limit is sampled evenly across its hours.
DAILY_MAX_CLIPS = _int("DAILY_MAX_CLIPS", 300)


def _time_zone():
    """Name the zone TZ puts this process in, for the browser, or None.

    Days - summaries, the library's headings - run midnight to midnight in
    one zone, and the browser has to split them where the server does. Only
    a TZ someone set counts: a container left alone is on UTC, and its
    viewers are better served by their own clocks than by that. Nor is a TZ
    trusted unless it agrees with the clock this process actually keeps, in
    winter and in summer, since one the system cannot load (no tzdata, a
    POSIX rule) quietly leaves it on UTC instead.
    """
    name = os.environ.get("TZ", "").strip().removeprefix(":")
    return name if name and keeps_local_clock(name) else None


def keeps_local_clock(name):
    """Whether a named zone keeps this process's clock, in winter and summer."""
    try:
        zone = ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        return False
    year = datetime.now().year
    instants = [datetime(year, month, 1, 12).astimezone() for month in (1, 7)]
    return all(t.astimezone(zone).utcoffset() == t.utcoffset() for t in instants)


TIME_ZONE = _time_zone()


def _location_zones():
    """Parse LOCATION_TZ into {slug of a location's name: IANA zone}.

    Each Blink system (a location) already says which zone it is in, and its
    cameras' days follow that. These override it, for a system whose zone is
    set wrong in the Blink app.
    """
    found = {}
    for item in os.environ.get("LOCATION_TZ", "").split(","):
        if not item.strip():
            continue
        name, sep, zone = item.rpartition("=")
        name, zone = name.strip(), zone.strip()
        if not sep or not name or not zone:
            raise SystemExit(
                f"LOCATION_TZ entries must be Location=Zone, not {item.strip()!r}."
            )
        try:
            ZoneInfo(zone)
        except (KeyError, ValueError, OSError):
            raise SystemExit(f"LOCATION_TZ: {zone!r} is not a time zone.") from None
        found[slugify(name)] = zone
    return found


LOCATION_TZ = _location_zones()

# Seconds between days while a backfill works through them, for the same
# reason as BACKFILL_PAUSE: live motion shares the model.
DAILY_PAUSE = _float("DAILY_PAUSE", 2)

# A digest, not a log: the clips themselves are a click away in the library,
# so this should read as the gist of the day rather than a list of times.
DAILY_SYSTEM_PROMPT = (
    "You write a short daily digest for a home security system - one camera, "
    "or several cameras together - from the descriptions of each motion clip "
    "recorded that day. Give the general picture of the day - what kinds of "
    "activity there were and roughly when, in broad terms like morning, "
    "afternoon or evening - not a timeline of individual clips. Do not give "
    "exact times, and do not list every event: fold routine, repeated "
    "activity such as passing cars, wildlife or nothing of note into a "
    "phrase, and mention people, deliveries or anything unusual only in "
    "general terms. With several cameras, describe the day as a whole and "
    "name a camera only where it matters. Use only what the descriptions "
    "say; do not guess at intent or identity. Plain prose: no preamble, "
    "headings, lists or closing commentary."
)

DAILY_PROMPT = (
    "Summarize this camera's day in two or three sentences. Reply with the "
    "summary and nothing else."
)

DAILY_GROUP_PROMPT = (
    "Summarize the day across these cameras in two or three sentences. Reply "
    "with the summary and nothing else."
)

SYSTEM_PROMPT = (
    "You summarize home security camera footage. Be brief and factual. "
    "Lead with whatever triggered the motion - people, animals, vehicles, "
    "packages - and skip scenery, weather, and architectural detail unless "
    "it is what moved. State only what you can actually see; do not guess at "
    "intent or identity. The 'blink' watermark and any timestamp overlay are "
    "camera UI, not part of the scene: never mention them. No preamble, no "
    "restating the question, no closing commentary."
)

PROMPT = (
    "These frames are from one motion clip, in time order.\n"
    "Reply with JSON and nothing else, in exactly this shape:\n"
    '{"summary": "...", "subjects": [...], "tags": [...], "people_count": 0, '
    '"night": false}\n'
    "summary: in two sentences or fewer, what is happening. If nothing of "
    "note is present, say so plainly.\n"
    "subjects: which of " + ", ".join(SUBJECTS) + " you can actually see. "
    "Use an empty list when the scene is empty.\n"
    "tags: at most " + str(MAX_DETAILS) + " of " + ", ".join(DETAILS) + ", "
    "only those that clearly apply - delivery means a courier dropping off or "
    "collecting something. Most clips need none: use an empty list.\n"
    "people_count: how many distinct people are visible, 0 if none.\n"
    "night: true if the footage is dark or in black-and-white infrared night "
    "vision, false if it is daylight or lit in colour."
)

# Added to PROMPT with SCENE_MEMORY on. Asked of every clip whether or not the
# camera has learned anything yet: these lists are what it learns from, and
# they have to keep naming the parked cars even once the summary stops.
SCENE_PROMPT = (
    '\nAlso add "background": [...] to the JSON: at most '
    + str(SCENE_MAX_ITEMS)
    + " short phrases for things that are visible but stayed still for the "
    "whole clip - parked vehicles, bins, furniture, decorations. List them "
    "even if the notes below tell you not to mention them in the summary. "
    "Never people or animals. Use an empty list if there are none."
)

# What a camera's scene memory adds to each clip's prompt. {notes} and {usual}
# are filled in, and a line with nothing to say is left out.
SCENE_CONTEXT_HEAD = "\n\nAbout this camera, from its owner and from past clips:"
SCENE_CONTEXT_NOTES = "\nOwner's notes: {notes}"
SCENE_CONTEXT_USUAL = "\nUsually in view, and normally stationary: {usual}."
SCENE_CONTEXT_RULES = (
    "\nThe summary should be about what changed. Do not mention anything "
    "usually in view unless it arrives, leaves, moves or is being used - and "
    "then say so, using the owner's name for it (\"Deb's SUV pulls out\"). "
    "The notes may name vehicles, objects and places; never use them to name "
    "a person you can see. subjects and people_count are unchanged by any of "
    "this: they still list everything you can see."
)

# What scene memory adds to a daily summary's prompt: the same notes and
# "usually in view" lists, one line per camera the day covers. Many of the
# day's descriptions may predate the list, and still mention the parked cars.
SCENE_DAILY_HEAD = (
    "\n\nWhat the owner has noted about these cameras, and what is usually "
    "in view on each:"
)
SCENE_DAILY_LINE = "\n- {camera}:{notes}{usual}"
SCENE_DAILY_RULES = (
    "\nThings usually in view are not activity: mention them only where the "
    "descriptions say they arrived, left or moved. Use the owner's names for "
    "vehicles and things where they fit. Never use these notes to name a "
    "person."
)
