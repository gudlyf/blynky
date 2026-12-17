"""Vision model client, speaking OpenAI-compatible APIs (Ollama, Gemini, etc.)."""

import asyncio
import base64
import json
import logging
import random
import re
import time

from aiohttp import ClientTimeout, ConnectionTimeoutError

from . import config

_LOGGER = logging.getLogger(__name__)

# When each provider was last asked, by id, to pace calls across the process.
_last_request = {}
_pacer_lock = asyncio.Lock()

# Providers that failed recently, by id, and when they may be asked again.
_down_until = {}

# The model behind the last answer, for whatever records who wrote what.
_last_model = None


def last_model():
    """Return the model that gave the most recent usable answer."""
    return _last_model or config.VISION_MODEL


async def _pace(provider):
    """Ensure at least the provider's pause has passed since it was last asked."""
    pause = provider["pause"]
    if pause <= 0:
        return
    async with _pacer_lock:
        now = time.monotonic()
        elapsed = now - _last_request.get(provider["id"], 0.0)
        if elapsed < pause:
            await asyncio.sleep(pause - elapsed)
        _last_request[provider["id"]] = time.monotonic()


def _retry_delay(response_headers, attempt):
    """Calculate wait seconds for a retry, checking Retry-After first."""
    retry_after = response_headers.get("Retry-After")
    if retry_after:
        try:
            return float(retry_after)
        except ValueError:
            pass
    base = config.VISION_RETRY_DELAY * (2**attempt)
    # Add random jitter between 0 and 1 second to desynchronize calls
    jitter = random.uniform(0.0, 1.0)
    return base + jitter


def _label(provider):
    return f"{provider['provider']} {provider['model']}"


async def _post_chat(session, provider, messages, timeout, retry):
    """Post one chat request to one provider. Returns (status, text).

    status is None when the provider could not be reached at all. Rate limits
    (429), busy (503) and timeouts are retried, with backoff, only when
    `retry` is set: with a later provider to fall back on, asking that one
    beats waiting on this one.
    """
    endpoint = f"{provider['url'].rstrip('/')}/chat/completions"
    headers = (
        {"Authorization": f"Bearer {provider['api_key']}"}
        if provider["api_key"]
        else {}
    )
    body = {
        "model": provider["model"],
        "max_tokens": config.MAX_TOKENS,
        "messages": messages,
    }
    if provider.get("reasoning"):
        body["reasoning_effort"] = provider["reasoning"]
    max_retries = config.VISION_MAX_RETRIES if retry else 0
    name = _label(provider)

    for attempt in range(max_retries + 1):
        await _pace(provider)
        try:
            response = await session.post(
                endpoint,
                headers=headers,
                json=body,
                timeout=ClientTimeout(
                    total=timeout, connect=config.VISION_CONNECT_TIMEOUT
                ),
            )
            text = await response.text()
            if response.status == 200:
                return response.status, text

            # Transient rate-limit (429) or high demand / unavailable (503)
            if response.status in (429, 503) and attempt < max_retries:
                delay = _retry_delay(response.headers, attempt)
                _LOGGER.warning(
                    "%s returned %s (attempt %d/%d), retrying in %.1fs: %s",
                    name,
                    response.status,
                    attempt + 1,
                    max_retries,
                    delay,
                    text[:200],
                )
                await asyncio.sleep(delay)
                continue

            _LOGGER.error("%s returned %s: %s", name, response.status, text[:300])
            return response.status, text
        except ConnectionTimeoutError:
            # The machine is off or unreachable: retrying will not help soon.
            _LOGGER.error(
                "%s did not accept a connection within %ss",
                name,
                config.VISION_CONNECT_TIMEOUT,
            )
            return None, None
        except (TimeoutError, asyncio.TimeoutError):
            if attempt < max_retries:
                delay = _retry_delay({}, attempt)
                _LOGGER.warning(
                    "%s timed out (attempt %d/%d), retrying in %.1fs",
                    name,
                    attempt + 1,
                    max_retries,
                    delay,
                )
                await asyncio.sleep(delay)
                continue
            _LOGGER.error("%s timed out after %ss", name, timeout)
            return None, None
        except Exception as error:  # noqa: BLE001
            _LOGGER.error("%s request failed: %s", name, error)
            return None, None
    return None, None


# What each request is for, by the name the log uses for it. A provider can
# be limited to some of these; one that names none takes them all.
TASKS = {
    "description": "describe",
    "identification": "identify",
    "daily summary": "summarize",
    "scene relearning": "scenes",
    # A question about the archive is text in, text out: the same kind of
    # work as a daily summary, so the same providers.
    "search question": "summarize",
}

# How each provider has been doing since start-up, by id, for the settings
# screen and /metrics. Counters only ever go up.
_stats = {}

# Set when a request found no provider able to answer, cleared by the next
# answer. take_recovery() reports that turnaround once, so whatever went
# undescribed in between can be caught up.
_outage = False
_recovered = False


def _stat(provider):
    return _stats.setdefault(
        provider["id"],
        {
            "requests": 0,
            "answered": 0,
            "failed": 0,
            "unusable": 0,
            "seconds": 0.0,
            "last_ok": None,
            "last_error": None,
            "last_error_at": None,
            "by_task": {},
        },
    )


def _note(provider, task, outcome, seconds, error=None):
    """Count one request to one provider."""
    stat = _stat(provider)
    stat["requests"] += 1
    stat[outcome] += 1
    stat["seconds"] += seconds
    key = f"{task}:{outcome}"
    stat["by_task"][key] = stat["by_task"].get(key, 0) + 1
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if outcome == "answered":
        stat["last_ok"] = stamp
    else:
        stat["last_error"] = error
        stat["last_error_at"] = stamp


def status():
    """Describe how every configured provider has been doing, in order."""
    now = time.monotonic()
    out = []
    for provider in config.VISION_PROVIDERS:
        stat = _stat(provider)
        done = stat["answered"] + stat["failed"] + stat["unusable"]
        out.append(
            {
                "id": provider["id"],
                "label": _label(provider),
                "requests": stat["requests"],
                "answered": stat["answered"],
                "failed": stat["failed"],
                "unusable": stat["unusable"],
                "average_seconds": round(stat["seconds"] / done, 2) if done else None,
                "last_ok": stat["last_ok"],
                "last_error": stat["last_error"],
                "last_error_at": stat["last_error_at"],
                "cooling_down": max(0, round(_down_until.get(provider["id"], 0) - now)),
                "tasks": provider.get("tasks") or [],
            }
        )
    return out


def stats():
    """Return the raw counters by provider id, for /metrics."""
    return {
        provider["id"]: (provider, _stat(provider))
        for provider in config.VISION_PROVIDERS
    }


def take_recovery():
    """Say, once, whether answers started coming back after an outage."""
    global _recovered
    recovered, _recovered = _recovered, False
    return recovered


def _for_task(task):
    """Return the providers allowed to do this task, in order."""
    listed = config.VISION_PROVIDERS
    chosen = [p for p in listed if not p.get("tasks") or task in p["tasks"]]
    # Nobody left for it would mean never asking at all: fall back to everyone.
    return chosen or list(listed)


def _in_order(task=None):
    """Return the providers to try, first choice first, skipping any cooling down.

    When every one of them is cooling down, all are tried anyway: something
    may have come back, and the alternative is not asking at all.
    """
    listed = _for_task(task) if task else list(config.VISION_PROVIDERS)
    now = time.monotonic()
    ready = [p for p in listed if _down_until.get(p["id"], 0) <= now]
    return ready or listed


async def _ask(session, messages, timeout, read, what):
    """Ask each provider in turn until one gives a usable answer.

    `read` turns the reply's first choice into the result, or None if there
    is nothing usable in it (and says why in the log). Returns the result, or
    None if every provider failed. A provider that could not be reached, or
    answered with an error, is passed over for VISION_FAILOVER_COOLDOWN
    seconds; one that answered but unusably is not, since that is as often
    the one request as the model.
    """
    global _last_model, _outage, _recovered
    task = TASKS.get(what, what)
    order = _in_order(task)
    reached = False
    for index, provider in enumerate(order):
        later = index < len(order) - 1
        started = time.monotonic()
        status_code, text = await _post_chat(
            session, provider, messages, timeout, retry=not later
        )
        took = time.monotonic() - started
        if status_code != 200 or not text:
            _down_until[provider["id"]] = (
                time.monotonic() + config.VISION_FAILOVER_COOLDOWN
            )
            error = (
                "unreachable or timed out"
                if status_code is None
                else f"HTTP {status_code}"
            )
            _note(provider, task, "failed", took, error)
        else:
            reached = True
            _down_until.pop(provider["id"], None)
            try:
                result = read(json.loads(text)["choices"][0])
            except (KeyError, IndexError, TypeError, ValueError) as error:
                _LOGGER.error("could not parse %s response: %s", what, error)
                result = None
            except Exception as error:  # noqa: BLE001 - never kill the caller
                _LOGGER.error("%s request failed: %s", what, error)
                result = None
            if result is not None:
                _note(provider, task, "answered", took)
                _last_model = provider["model"]
                if _outage:
                    _outage, _recovered = False, True
                if provider is not config.VISION_PROVIDERS[0]:
                    _LOGGER.info("%s answered by %s", what, _label(provider))
                return result
            _note(provider, task, "unusable", took, f"no usable {what}")
        if later:
            _LOGGER.warning(
                "%s: %s failed, trying %s",
                what,
                _label(provider),
                _label(order[index + 1]),
            )
    if not reached:
        # Nothing answered at all, as against answering badly: the clips that
        # go undescribed now are worth another try once something is back.
        _outage = True
    return None


async def test(session, provider, image=None):
    """Ask one provider one small question, outside the failover order.

    Returns {"ok", "seconds", "reply"} or {"ok": False, "seconds", "error"}.
    Nothing is counted towards its statistics or its cooldown.
    """
    content = [
        {
            "type": "text",
            "text": "This is a connection test. In one short sentence, "
            + ("say what is in this picture." if image else "say hello."),
        }
    ]
    if image:
        content.append(_encode(image))
    messages = [{"role": "user", "content": content}]
    started = time.monotonic()
    status_code, text = await _post_chat(
        session, provider, messages, config.VISION_TIMEOUT, retry=False
    )
    took = round(time.monotonic() - started, 2)
    if status_code is None:
        return {"ok": False, "seconds": took, "error": "Unreachable, or timed out."}
    if status_code != 200:
        return {
            "ok": False,
            "seconds": took,
            "error": f"HTTP {status_code}: {(text or '')[:300]}",
        }
    try:
        choice = json.loads(text)["choices"][0]
    except (KeyError, IndexError, TypeError, ValueError):
        return {"ok": False, "seconds": took, "error": "The reply was not JSON."}
    reply = (choice["message"].get("content") or "").strip()
    if not reply:
        finish = choice.get("finish_reason")
        hint = (
            " It ran out of tokens: set Thinking to Off, or raise MAX_TOKENS."
            if finish == "length"
            else ""
        )
        return {
            "ok": False,
            "seconds": took,
            "error": f"Empty reply (finish_reason={finish}).{hint}",
        }
    return {"ok": True, "seconds": took, "reply": reply[:400]}


def _empty_reply(choice, what):
    """Log why a reply held nothing usable."""
    finish = choice.get("finish_reason")
    if finish == "length":
        # A reasoning model that spends its whole budget thinking returns
        # an empty content field rather than an error.
        _LOGGER.error(
            "%s ran out of tokens - raise MAX_TOKENS, or set the provider's"
            " thinking to none",
            what,
        )
    else:
        _LOGGER.error(
            "%s: no usable reply (finish_reason=%s): %r",
            what,
            finish,
            (choice["message"].get("content") or "")[:200],
        )


# A model that ignores "JSON and nothing else" usually still wraps the JSON in
# a markdown fence, or pads it with a sentence either side. Both are recovered
# rather than thrown away.
_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)

# Models paraphrase a closed vocabulary. Asked for "animal" one will answer
# "dog", and dropping that would file a dog as an empty scene - the opposite
# of what it saw. Anything still unrecognised after this is dropped, which is
# why the summary remains the record of what actually happened.
_SYNONYMS = {
    "person": "person",
    "people": "person",
    "human": "person",
    "man": "person",
    "men": "person",
    "woman": "person",
    "women": "person",
    "child": "person",
    "children": "person",
    "kid": "person",
    "animal": "animal",
    "dog": "animal",
    "cat": "animal",
    "deer": "animal",
    "bird": "animal",
    "squirrel": "animal",
    "wildlife": "animal",
    "pet": "animal",
    "vehicle": "vehicle",
    "car": "vehicle",
    "truck": "vehicle",
    "van": "vehicle",
    "suv": "vehicle",
    "motorcycle": "vehicle",
    "bicycle": "vehicle",
    "package": "package",
    "parcel": "package",
    "box": "package",
    "delivery": "package",
}


# The model's own words for the finer tags in config.DETAILS, and the subject
# each implies: a dog the model tagged is an animal even if it forgot to say so.
_DETAIL_SYNONYMS = {
    "dog": "dog",
    "puppy": "dog",
    "cat": "cat",
    "kitten": "cat",
    "deer": "deer",
    "bird": "bird",
    "bicycle": "bicycle",
    "bike": "bicycle",
    "cyclist": "bicycle",
    "delivery": "delivery",
    "courier": "delivery",
}
_DETAIL_SUBJECT = {
    "dog": "animal",
    "cat": "animal",
    "deer": "animal",
    "bird": "animal",
    "bicycle": "vehicle",
}


def _singulars(word):
    """Yield a word and its plausible singulars, longest form first."""
    yield word
    # rstrip() would take "boxes" down to "boxe"; it strips a character set,
    # not a suffix.
    if word.endswith("es"):
        yield word[:-2]
    if word.endswith("s"):
        yield word[:-1]


def _normalise(name, vocabulary=_SYNONYMS):
    """Map one reported word onto a closed vocabulary, or None."""
    word = str(name).strip().lstrip("#").lower()
    # "delivery person", "parked car": the last word is the head noun, and
    # what the model is actually reporting.
    for part in [word, *reversed(word.split())]:
        for candidate in _singulars(part):
            if candidate in vocabulary:
                return vocabulary[candidate]
    return None


def _details(payload):
    """Read the finer tags out of a reply, capped and in config order."""
    words = []
    for key in ("tags", "subjects"):
        value = payload.get(key)
        if isinstance(value, str):
            value = [value]
        if isinstance(value, list):
            words.extend(value)
    # Subjects are read too: a model asked for "animal" that answers "dog"
    # has told us which animal.
    # Capped in the order the model gave them, which is usually most relevant
    # first, then put in config order so equal tag sets always compare equal.
    picked = []
    for word in words:
        name = _normalise(word, _DETAIL_SYNONYMS)
        if name in config.DETAILS and name not in picked:
            picked.append(name)
    picked = picked[: config.MAX_DETAILS]
    return [name for name in config.DETAILS if name in picked]


def _coerce(payload):
    """Turn a parsed JSON reply into a result, or None if it is not one."""
    if not isinstance(payload, dict):
        return None
    summary = (payload.get("summary") or "").strip()
    if not summary:
        return None

    subjects = payload.get("subjects")
    if isinstance(subjects, str):
        subjects = [subjects]
    if isinstance(subjects, list):
        # Keep the vocabulary closed: a filter should never have to know about
        # a word the model invented. Order comes from SUBJECTS so two events
        # seeing the same things always compare equal.
        seen = {_normalise(item) for item in subjects}
        subjects = [name for name in config.SUBJECTS if name in seen]
    else:
        subjects = None

    details = _details(payload)
    if subjects is not None:
        implied = {_DETAIL_SUBJECT.get(name) for name in details}
        subjects = [name for name in config.SUBJECTS if name in {*subjects, *implied}]

    count = payload.get("people_count")
    if isinstance(count, bool) or not isinstance(count, (int, float)):
        count = None
    else:
        count = max(0, int(count))
    # The two answers have to agree: a count with no "person" in subjects, or
    # the reverse, is the model contradicting itself, and subjects is the one
    # everything downstream reads.
    if subjects is not None and count is not None:
        if count > 0 and "person" not in subjects:
            subjects = [*subjects, "person"]
        elif count == 0 and "person" in subjects:
            count = None

    night = payload.get("night")
    background = payload.get("background")
    return {
        "summary": summary,
        # Only asked for with SCENE_MEMORY on; None means it was not given,
        # which a scene must not learn from as "nothing stood still".
        "background": background if isinstance(background, list) else None,
        "subjects": subjects,
        "details": details,
        "people_count": count,
        # Only a real boolean counts: "no" or 0 is the model not following the
        # shape, and a guess here would mislabel the clip.
        "night": night if isinstance(night, bool) else None,
    }


def _json_in(text):
    """Yield each JSON value a reply might be carrying: fenced, then bare."""
    candidates = []
    fenced = _FENCE.search(text)
    if fenced:
        candidates.append(fenced.group(1))
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            yield json.loads(candidate)
        except ValueError:
            continue


def parse_reply(text):
    """Read a model reply, however it chose to answer. Returns a result dict.

    A model that honours the schema gives structured subjects. One that
    ignores it and writes a plain sentence still yields a usable summary, with
    subjects left unset to mean "not known" rather than "nothing was there" -
    the archive can infer those from the text later.
    """
    text = (text or "").strip()
    if not text:
        return None

    # "Nothing of note" is an answer like any other - the prompt asks for it
    # when the clip is empty - and is kept, with no subjects, so the capture
    # does not look undescribed and get sent to the model again.
    for parsed in _json_in(text):
        result = _coerce(parsed)
        if result:
            return result

    # Prose, or JSON that carried no summary. Either way the sentence itself
    # is still the description, which is exactly what this used to return.
    _LOGGER.debug("vision reply was not the requested JSON; using it as prose")
    return {
        "summary": text,
        "subjects": None,
        "details": [],
        "people_count": None,
        "night": None,
        "background": None,
    }


def _encode(payload):
    """Wrap one JPEG as the data URL the chat API takes."""
    encoded = base64.b64encode(payload).decode()
    return {
        "type": "image_url",
        "image_url": {"url": f"data:image/jpeg;base64,{encoded}"},
    }


def parse_identity(text):
    """Read an identification reply into names and a confidence."""
    text = (text or "").strip()
    if not text:
        return None
    candidates = []
    fenced = _FENCE.search(text)
    if fenced:
        candidates.append(fenced.group(1))
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        candidates.append(text[start : end + 1])

    for candidate in candidates:
        try:
            payload = json.loads(candidate)
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        who = payload.get("who")
        if isinstance(who, str):
            who = [] if who.strip().lower() in ("", "unknown", "none") else [who]
        if not isinstance(who, list):
            who = []
        confidence = str(payload.get("confidence") or "").strip().lower()
        if confidence not in ("low", "medium", "high"):
            confidence = None
        return {
            "who": [str(name).strip() for name in who if str(name).strip()],
            "confidence": confidence,
            "why": str(payload.get("why") or "").strip()[:200],
        }
    # No JSON at all. Naming somebody on the strength of a sentence we could
    # not parse is exactly the false positive this must never produce.
    _LOGGER.warning("identification reply was not JSON; treating as unknown")
    return None


async def identify(session, images, gallery):
    """Ask which of the known people, if any, is in these frames.

    `gallery` is (name, jpeg bytes) pairs. Returns `{"who", "confidence",
    "why"}` with an empty `who` for nobody recognised, or None if the model
    could not be reached. The frames are the ones sampled from the clip, not
    the single saved still: the still is the last frame of the clip and often
    no longer has the person in it - a probe that answered "no person is
    visible" from the still identified them with high confidence from four.
    """
    if not images or not gallery:
        return None

    content = []
    for name, payload in gallery:
        content.append({"type": "text", "text": f"Reference - this is {name}:"})
        content.append(_encode(payload))
    heading = f"Now {len(images)} frames from one new clip, in order:"
    content.append({"type": "text", "text": heading})
    content.extend(_encode(payload) for payload in images)
    content.append({"type": "text", "text": config.IDENTIFY_PROMPT})

    messages = [
        {"role": "system", "content": config.IDENTIFY_SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]

    def read(choice):
        if not (choice["message"].get("content") or "").strip():
            _empty_reply(choice, "identification")
            return None
        return parse_identity(choice["message"].get("content"))

    return await _ask(
        session, messages, config.IDENTIFY_TIMEOUT, read, "identification"
    )


async def describe(session, images, scene=""):
    """Ask the vision model what is in the frames.

    Returns `{"summary", "subjects", "details", "people_count", "night",
    "background"}`, or None if the model could not be reached or gave nothing
    back at all. `subjects` is None when the model did not report any, which
    is not the same as reporting none. `scene` is what the camera's scene
    memory has to say about it, already worded for the prompt; with
    SCENE_MEMORY on, the reply also lists what stayed still, in `background`.
    """
    if not images:
        return None

    prompt = config.PROMPT
    if config.SCENE_MEMORY:
        prompt += config.SCENE_PROMPT + (scene or "")
    content = [{"type": "text", "text": prompt}]
    content.extend(_encode(payload) for payload in images)

    messages = [
        {"role": "system", "content": config.SYSTEM_PROMPT},
        {"role": "user", "content": content},
    ]

    def read(choice):
        reply = parse_reply(choice["message"].get("content"))
        if reply:
            return reply
        _empty_reply(choice, "description")
        return None

    return await _ask(session, messages, config.VISION_TIMEOUT, read, "description")


def parse_digest(text):
    """Read a daily summary reply into plain text, or None if it is empty.

    Asked for prose, a model will still sometimes fence it, quote it, or
    answer in the JSON shape the clip descriptions use. All of those are the
    summary with packaging around it.
    """
    text = (text or "").strip()
    fenced = _FENCE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    for parsed in _json_in(text):
        if isinstance(parsed, dict) and isinstance(parsed.get("summary"), str):
            text = parsed["summary"].strip()
            break
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text or None


async def summarize_day(session, camera, day, lines, group=None, scene=""):
    """Ask the model for a short account of one camera or a group of cameras.

    `day` is a date, `lines` the day's descriptions as "HH:MM text", oldest
    first. With `group` - a heading such as "Location: Home" - the lines come
    from several cameras, as "HH:MM Camera: text", and `camera` is ignored.
    Returns the summary text, or None if the model could not be reached or
    gave nothing back. Text only: no frames are sent. `scene` is what scene
    memory knows about the cameras, already worded for the prompt.
    """
    if not lines:
        return None

    heading = (
        f"{group or f'Camera: {camera}'}\n"
        f"Date: {day.strftime('%A, %B')} {day.day}, {day.year}\n"
        f"Descriptions of the {len(lines)} motion clips "
        f"{'they' if group else 'it'} recorded, in order:\n"
    )
    prompt = config.DAILY_GROUP_PROMPT if group else config.DAILY_PROMPT
    messages = [
        {"role": "system", "content": config.DAILY_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": heading + "\n".join(lines) + (scene or "") + "\n\n" + prompt,
        },
    ]

    def read(choice):
        digest = parse_digest(choice["message"].get("content"))
        if digest:
            return digest
        _empty_reply(choice, "daily summary")
        return None

    return await _ask(session, messages, config.VISION_TIMEOUT, read, "daily summary")


def parse_usual(text):
    """Read a scene relearning reply into a list of phrases, or None."""
    for parsed in _json_in((text or "").strip()):
        if isinstance(parsed, dict) and isinstance(parsed.get("usual"), list):
            return [item for item in parsed["usual"] if isinstance(item, str)]
    return None


async def learn_scene(session, scene):
    """Ask what is normally in one camera's view, from its recent clips.

    `scene` is what Scenes.learning_input() returns. Text only: no frames are
    sent, just the lists of what stayed still in each clip. Returns a list of
    phrases, possibly empty, or None if the model could not be reached or did
    not answer in the shape asked for - which must leave the old list alone,
    not wipe it.
    """
    lines = [
        f"{n}. {'; '.join(seen) if seen else '(nothing stationary)'}"
        for n, seen in enumerate(scene["observations"], 1)
    ]
    if not lines:
        return None
    parts = []
    if scene.get("camera"):
        parts.append(f"Camera: {scene['camera']}")
    if scene.get("notes"):
        parts.append(f"Owner's notes: {' '.join(scene['notes'].split())}")
    if scene.get("usual"):
        parts.append("Current list: " + "; ".join(scene["usual"]))
    if scene.get("ignored"):
        parts.append(
            "The owner removed these; never list them: " + "; ".join(scene["ignored"])
        )
    parts.append(
        f"Stationary things in the last {len(lines)} clips:\n" + "\n".join(lines)
    )
    messages = [
        {"role": "system", "content": config.SCENE_LEARN_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": "\n\n".join(parts) + "\n\n" + config.SCENE_LEARN_PROMPT,
        },
    ]

    def read(choice):
        usual = parse_usual(choice["message"].get("content"))
        if usual is None:
            _empty_reply(choice, "scene relearning")
        return usual

    return await _ask(
        session, messages, config.VISION_TIMEOUT, read, "scene relearning"
    )


_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SEARCH_PROMPT = (
    "You turn a question about home security camera footage into search "
    "filters. Today is {today} ({weekday}), time zone {zone}.\n"
    "Cameras, as slug: name:\n{cameras}\n"
    "Subjects: {subjects}\n"
    "Tags in use, most used first: {tags}\n\n"
    "Reply with only a JSON object with these keys, leaving out any that the "
    "question does not ask for:\n"
    '  "camera": one camera slug from the list\n'
    '  "subject": one of the subjects\n'
    '  "tags": a list of tags from the list (all must apply)\n'
    '  "words": one or two words likely to appear literally in a description '
    "of a matching clip, only if no tag covers it\n"
    '  "since": first day, YYYY-MM-DD\n'
    '  "until": last day, YYYY-MM-DD\n'
    '  "starred": true, only if the question asks for starred or saved clips\n'
    "Prefer a tag or subject to words. Use since/until for any time the "
    'question mentions, such as "last week" or "yesterday".\n\n'
    "Question: {question}"
)


def parse_search(text, context):
    """Read the model's filters, keeping only what the library can use."""
    text = (text or "").strip()
    fenced = _FENCE.search(text)
    if fenced:
        text = fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        raw = json.loads(text[start : end + 1])
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    out = {
        "camera": "",
        "subject": "",
        "q": "",
        "since": "",
        "until": "",
        "starred": "",
    }
    camera = raw.get("camera")
    if isinstance(camera, str):
        cameras = context["cameras"]
        lowered = camera.strip().lower()
        out["camera"] = next(
            (
                slug
                for slug, name in cameras.items()
                if lowered in (slug.lower(), str(name).lower())
            ),
            "",
        )
    subject = raw.get("subject")
    if isinstance(subject, str) and subject.strip().lower() in context["subjects"]:
        out["subject"] = subject.strip().lower()
    known = {tag.lower() for tag in context["tags"]}
    tags = raw.get("tags") if isinstance(raw.get("tags"), list) else []
    tags = [
        str(tag).strip().lstrip("#").lower()
        for tag in tags
        if str(tag).strip().lstrip("#").lower() in known
    ]
    words = raw.get("words")
    words = " ".join(words) if isinstance(words, list) else words
    words = words.strip().lower()[:40] if isinstance(words, str) else ""
    out["q"] = " ".join([*(f"#{tag}" for tag in dict.fromkeys(tags)), words]).strip()
    for key in ("since", "until"):
        value = raw.get(key)
        if isinstance(value, str) and _DATE.match(value.strip()):
            out[key] = value.strip()
    if out["since"] and out["until"] and out["since"] > out["until"]:
        out["since"], out["until"] = out["until"], out["since"]
    if raw.get("starred") is True:
        out["starred"] = "1"
    return out


async def interpret_search(session, question, context):
    """Ask the model to turn a question into library filters, or None."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    try:
        where = ZoneInfo(context.get("zone")) if context.get("zone") else None
    except (KeyError, ValueError, OSError):
        where = None
    now = datetime.now(where).astimezone(where)
    cameras = "\n".join(
        f"  {slug}: {name}" for slug, name in context["cameras"].items()
    )
    prompt = SEARCH_PROMPT.format(
        today=now.date().isoformat(),
        weekday=now.strftime("%A"),
        zone=context.get("zone") or now.tzname() or "local",
        cameras=cameras or "  (none)",
        subjects=", ".join(context["subjects"]),
        tags=", ".join(context["tags"]) or "(none)",
        question=question,
    )
    messages = [{"role": "user", "content": prompt}]

    def read(choice):
        filters = parse_search(choice["message"].get("content"), context)
        if filters is None:
            _empty_reply(choice, "search question")
        return filters

    return await _ask(session, messages, config.VISION_TIMEOUT, read, "search question")
