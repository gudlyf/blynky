"""Which vision models to ask, in order, and how to reach each.

VISION_PROVIDERS holds the list, as JSON, first choice first:

    [{"provider": "openai-compatible", "url": "http://box:1234/v1",
      "model": "qwen/qwen3.8-27b", "reasoning": "none"},
     {"provider": "ollama", "model": "gemma4:e4b"}]

Each entry is one of the three kinds below, with that kind's defaults for
whatever it leaves out. Without VISION_PROVIDERS the older single-provider
settings (VISION_PROVIDER, OLLAMA_URL, GEMINI_API_KEY and the rest) describe a
list of one, exactly as they always have.

Nothing here imports config: config and settings both use this.
"""

import json
import logging
import secrets

_LOGGER = logging.getLogger(__name__)

KINDS = ("ollama", "gemini", "openai-compatible")

DEFAULTS = {
    "ollama": {"url": "http://localhost:11434/v1", "model": "gemma4:e4b"},
    "gemini": {
        "url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-3.5-flash-lite",
    },
    "openai-compatible": {"url": "", "model": ""},
}

# Sent as reasoning_effort when set. Thinking models (Ollama's qwen and glm,
# among others) otherwise reason first, and can spend all of MAX_TOKENS
# doing it and answer nothing. Unset sends nothing, since some servers
# refuse the field for a model that cannot think.
REASONING = ("none", "low", "medium", "high")

# What a provider can be limited to. Leaving them all out means all of them.
TASKS = ("describe", "identify", "summarize", "scenes")

# More than this is a list nobody will wait to the end of.
MAX_PROVIDERS = 8

# The settings that describe a single provider, from before there could be
# more than one. Read only when VISION_PROVIDERS is not set.
LEGACY_KEYS = (
    "VISION_PROVIDER",
    "OLLAMA_URL",
    "OLLAMA_MODEL",
    "GEMINI_URL",
    "GEMINI_MODEL",
    "GEMINI_API_KEY",
    "GEMINI_PAUSE",
    "OPENAI_COMPAT_URL",
    "OPENAI_COMPAT_MODEL",
    "OPENAI_COMPAT_API_KEY",
)


def new_id():
    """Return a short id for an entry, so its API key can follow it around."""
    return secrets.token_hex(4)


def _pause(value, where):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{where}: pause must be a number.")
    try:
        pause = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{where}: pause must be a number.") from None
    if pause < 0:
        raise ValueError(f"{where}: pause cannot be negative.")
    return pause


def entry(raw, number, default_pause):
    """Check one entry and fill in its kind's defaults, or raise ValueError."""
    where = f"Provider {number}"
    if not isinstance(raw, dict):
        raise ValueError(f"{where} must be an object.")
    kind = str(raw.get("provider") or "").strip().lower()
    if kind not in KINDS:
        raise ValueError(
            f"{where}: provider must be one of {', '.join(KINDS)}, not {kind!r}."
        )
    text = {}
    for key in ("url", "model", "api_key", "id"):
        value = raw.get(key)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{where}: {key} must be text.")
        text[key] = (value or "").strip()
    url = text["url"] or DEFAULTS[kind]["url"]
    model = text["model"] or DEFAULTS[kind]["model"]
    if not url:
        raise ValueError(f"{where} ({kind}) needs a URL.")
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"{where}: URL must start with http:// or https://.")
    if not model:
        raise ValueError(f"{where} ({kind}) needs a model.")
    if kind == "gemini" and not text["api_key"]:
        raise ValueError(f"{where} (gemini) needs an API key.")
    if kind == "gemini":
        _LOGGER.warning(
            "%s: the 'gemini' vision provider is deprecated; use"
            " 'openai-compatible' instead with url %s.",
            where,
            DEFAULTS["gemini"]["url"],
        )
    pause = _pause(raw.get("pause"), where)
    reasoning = raw.get("reasoning")
    if reasoning is not None and not isinstance(reasoning, str):
        raise ValueError(f"{where}: reasoning must be text.")
    reasoning = (reasoning or "").strip().lower()
    if reasoning and reasoning not in REASONING:
        raise ValueError(
            f"{where}: reasoning must be one of {', '.join(REASONING)},"
            f" not {reasoning!r}."
        )
    tasks = raw.get("tasks") or []
    if not isinstance(tasks, list) or not all(isinstance(t, str) for t in tasks):
        raise ValueError(f"{where}: tasks must be a list of names.")
    tasks = [t.strip().lower() for t in tasks]
    unknown = [t for t in tasks if t not in TASKS]
    if unknown:
        raise ValueError(
            f"{where}: tasks must be among {', '.join(TASKS)}, not {unknown[0]!r}."
        )
    # Every task, in any order, is the same as none: keep it short.
    tasks = [] if set(tasks) == set(TASKS) else [t for t in TASKS if t in tasks]
    return {
        "id": text["id"] or f"p{number}",
        "provider": kind,
        "url": url,
        "model": model,
        "api_key": text["api_key"],
        "pause": default_pause if pause is None else pause,
        # As entered, so the settings screen can show what was left default.
        "pause_set": pause is not None,
        "reasoning": reasoning,
        "tasks": tasks,
    }


def _legacy(env, default_pause):
    """Return the one provider the older settings describe."""
    kind = (env.get("VISION_PROVIDER") or "").strip().lower() or "ollama"
    if kind not in KINDS:
        raise ValueError(
            f"VISION_PROVIDER must be one of {', '.join(KINDS)}, not {kind!r}."
        )
    if kind == "ollama":
        raw = {"url": env.get("OLLAMA_URL"), "model": env.get("OLLAMA_MODEL")}
    elif kind == "gemini":
        raw = {
            "url": env.get("GEMINI_URL"),
            "model": env.get("GEMINI_MODEL"),
            "api_key": env.get("GEMINI_API_KEY"),
            "pause": env.get("GEMINI_PAUSE"),
        }
        if not (raw["api_key"] or "").strip():
            raise ValueError(
                "GEMINI_API_KEY is required when VISION_PROVIDER is gemini."
            )
    else:
        raw = {
            "url": env.get("OPENAI_COMPAT_URL"),
            "model": env.get("OPENAI_COMPAT_MODEL"),
            "api_key": env.get("OPENAI_COMPAT_API_KEY"),
        }
        for key in ("url", "model"):
            if not (raw[key] or "").strip():
                name = f"OPENAI_COMPAT_{key.upper()}"
                raise ValueError(
                    f"{name} is required when VISION_PROVIDER is openai-compatible."
                )
    raw = {k: (v or "").strip() if k != "pause" else v for k, v in raw.items()}
    return [entry({**raw, "provider": kind, "id": "legacy"}, 1, default_pause)]


def parse_list(text):
    """Return VISION_PROVIDERS' JSON as a list, or raise ValueError."""
    try:
        raw = json.loads(text)
    except ValueError:
        raise ValueError("VISION_PROVIDERS must be a JSON list.") from None
    if not isinstance(raw, list) or not raw:
        raise ValueError("VISION_PROVIDERS must list at least one provider.")
    if len(raw) > MAX_PROVIDERS:
        raise ValueError(f"VISION_PROVIDERS may list at most {MAX_PROVIDERS}.")
    return raw


def resolve(env, default_pause=0.0):
    """Return the providers to try, in order, from settings like os.environ.

    Raises ValueError, worded for the person who set them, if they are wrong.
    """
    text = (env.get("VISION_PROVIDERS") or "").strip()
    if not text:
        return _legacy(env, default_pause)
    found = [
        entry(raw, number, default_pause)
        for number, raw in enumerate(parse_list(text), start=1)
    ]
    ids = [item["id"] for item in found]
    if len(set(ids)) != len(ids):
        raise ValueError("VISION_PROVIDERS: two entries share an id.")
    return found


def dump(entries):
    """Return entries as VISION_PROVIDERS' JSON, keeping only what was set."""
    out = []
    for item in entries:
        kept = {"id": item["id"], "provider": item["provider"]}
        defaults = DEFAULTS[item["provider"]]
        for key in ("url", "model"):
            if item.get(key) and item[key] != defaults[key]:
                kept[key] = item[key]
        if item.get("api_key"):
            kept["api_key"] = item["api_key"]
        if item.get("pause_set"):
            kept["pause"] = item["pause"]
        if item.get("reasoning"):
            kept["reasoning"] = item["reasoning"]
        if item.get("tasks"):
            kept["tasks"] = item["tasks"]
        out.append(kept)
    return json.dumps(out, separators=(",", ":"))
