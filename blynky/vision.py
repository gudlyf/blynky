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


def _in_order():
    """Return the providers to try, first choice first, skipping any cooling down.

    When every one of them is cooling down, all are tried anyway: something
    may have come back, and the alternative is not asking at all.
    """
    now = time.monotonic()
    ready = [p for p in config.VISION_PROVIDERS if _down_until.get(p["id"], 0) <= now]
    return ready or list(config.VISION_PROVIDERS)


async def _ask(session, messages, timeout, read, what):
    """Ask each provider in turn until one gives a usable answer.

    `read` turns the reply's first choice into the result, or None if there
    is nothing usable in it (and says why in the log). Returns the result, or
    None if every provider failed. A provider that could not be reached, or
    answered with an error, is passed over for VISION_FAILOVER_COOLDOWN
    seconds; one that answered but unusably is not, since that is as often
    the one request as the model.
    """
    global _last_model
    order = _in_order()
    for index, provider in enumerate(order):
        later = index < len(order) - 1
        status, text = await _post_chat(
            session, provider, messages, timeout, retry=not later
        )
        if status != 200 or not text:
            _down_until[provider["id"]] = (
                time.monotonic() + config.VISION_FAILOVER_COOLDOWN
            )
        else:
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
                _last_model = provider["model"]
                if provider is not config.VISION_PROVIDERS[0]:
                    _LOGGER.info("%s answered by %s", what, _label(provider))
                return result
        if later:
            _LOGGER.warning(
                "%s: %s failed, trying %s",
                what,
                _label(provider),
                _label(order[index + 1]),
            )
    return None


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
