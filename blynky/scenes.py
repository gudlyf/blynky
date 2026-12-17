"""What each camera's view normally looks like, so descriptions can skip it.

Experimental, and off unless SCENE_MEMORY=1. A camera facing a driveway sees
the same two parked cars in nearly every clip, and a description that opens
with them on every clip buries whatever actually moved. Two things fix that:

- notes somebody wrote about the camera ("the silver SUV is Deb's"), which
  are only ever changed by a person, and
- a "usually here" list the model keeps for itself. Every clip's reply names
  the things that stayed still in it; every SCENE_LEARN_EVERY clips the last
  SCENE_OBSERVATIONS of those lists are folded into a short list of what
  recurs. Anything removed from that list by hand is remembered, so the next
  relearning does not put it straight back.

Both go out with each clip from that camera. The per-clip lists are kept here
rather than on the captures: they are only working material for the next
relearning, and the summary on the capture is still the record of what
happened. One file per camera, keyed by its slug like the archive is.
"""

import asyncio
import json
import logging
from datetime import datetime, timezone

from . import config
from .files import write_atomic

_LOGGER = logging.getLogger(__name__)

# The longest one phrase may be, from the model or a person.
_ITEM_MAX = 80


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_items(items, limit=None):
    """Return short, distinct phrases from whatever a model or request sent.

    The model is asked for a list of strings, but this goes back into every
    prompt for the camera, so it is held to that rather than trusted.
    """
    if isinstance(items, str):
        items = [items]
    if not isinstance(items, list):
        return []
    out, seen = [], set()
    for item in items:
        if not isinstance(item, str):
            continue
        text = " ".join(item.split()).strip(" .,;")[:_ITEM_MAX]
        key = text.lower()
        if text and key not in seen:
            seen.add(key)
            out.append(text)
    return out[:limit] if limit else out


def _empty(slug):
    return {
        "slug": slug,
        "camera": None,
        "notes": "",
        "usual": [],
        "ignored": [],
        "observations": [],
        "since_learn": 0,
        "learned_at": None,
    }


class Scenes:
    """Each camera's notes and learned scene, read and written as one."""

    def __init__(self):
        """Start empty; call load() before use."""
        self._scenes = {}
        # A relearning per camera at most: a backfill can reach the threshold
        # again before the last one has answered.
        self._learning = set()

    async def load(self):
        """Read every camera's scene off disk."""
        self._scenes = await asyncio.to_thread(self._scan)
        return self._scenes

    def _scan(self):
        found = {}
        root = config.SCENE_DIR
        if not root.is_dir():
            return found
        for path in sorted(root.glob("*.json")):
            try:
                stored = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                _LOGGER.warning("ignoring unreadable %s: %s", path, error)
                continue
            if not isinstance(stored, dict):
                continue
            scene = _empty(path.stem)
            scene.update(
                {
                    "camera": stored.get("camera"),
                    "notes": str(stored.get("notes") or ""),
                    "usual": clean_items(stored.get("usual")),
                    "ignored": clean_items(stored.get("ignored")),
                    "observations": [
                        clean_items(seen)
                        for seen in stored.get("observations") or []
                        if isinstance(seen, list)
                    ][-config.SCENE_OBSERVATIONS :],
                    "since_learn": int(stored.get("since_learn") or 0),
                    "learned_at": stored.get("learned_at"),
                }
            )
            found[path.stem] = scene
        return found

    def _get(self, slug):
        return self._scenes.setdefault(slug, _empty(slug))

    def view(self, slug):
        """Return one camera's scene as the browser shows it."""
        scene = self._scenes.get(slug) or _empty(slug)
        return {
            "slug": slug,
            "camera": scene["camera"],
            "notes": scene["notes"],
            "usual": list(scene["usual"]),
            "ignored": list(scene["ignored"]),
            "clips": len(scene["observations"]),
            "since_learn": scene["since_learn"],
            "learn_every": config.SCENE_LEARN_EVERY,
            "learned_at": scene["learned_at"],
            "learning": slug in self._learning,
        }

    def context(self, slug):
        """Return what to tell the model about this camera, or "" for nothing."""
        scene = self._scenes.get(slug)
        if not scene or not (scene["notes"] or scene["usual"]):
            return ""
        text = config.SCENE_CONTEXT_HEAD
        if scene["notes"]:
            notes = " ".join(scene["notes"].split())
            text += config.SCENE_CONTEXT_NOTES.format(notes=notes)
        if scene["usual"]:
            usual = "; ".join(scene["usual"])
            text += config.SCENE_CONTEXT_USUAL.format(usual=usual)
        return text + config.SCENE_CONTEXT_RULES

    def digest_context(self, cameras):
        """Return what to tell a daily summary about these cameras, or "".

        `cameras` is (slug, name) pairs: one for a camera's own summary,
        several for a location's or every camera's.
        """
        lines = ""
        for slug, name in cameras:
            scene = self._scenes.get(slug)
            if not scene or not (scene["notes"] or scene["usual"]):
                continue
            notes = " ".join(scene["notes"].split())
            lines += config.SCENE_DAILY_LINE.format(
                camera=name,
                notes=f" {notes}" if notes else "",
                usual=(
                    f" Usually in view: {'; '.join(scene['usual'])}."
                    if scene["usual"]
                    else ""
                ),
            )
        if not lines:
            return ""
        return config.SCENE_DAILY_HEAD + lines + config.SCENE_DAILY_RULES

    async def observe(self, slug, camera, background):
        """Remember what stayed still in one clip. True when a relearning is due."""
        scene = self._get(slug)
        scene["camera"] = camera
        scene["observations"].append(clean_items(background, config.SCENE_MAX_ITEMS))
        del scene["observations"][: -config.SCENE_OBSERVATIONS]
        scene["since_learn"] += 1
        await self._save(slug)
        return self.due(slug)

    def due(self, slug):
        """Whether this camera has seen enough clips since it last learned."""
        scene = self._scenes.get(slug)
        return bool(
            scene
            and slug not in self._learning
            and scene["since_learn"] >= config.SCENE_LEARN_EVERY
        )

    def learning_input(self, slug):
        """Return what a relearning is given: the camera's lists and notes."""
        scene = self._scenes.get(slug) or _empty(slug)
        return {
            "camera": scene["camera"],
            "notes": scene["notes"],
            "usual": list(scene["usual"]),
            "ignored": list(scene["ignored"]),
            # A clip where nothing stood still is still a clip: it is
            # evidence that something is not always there.
            "observations": [list(seen) for seen in scene["observations"]],
        }

    def begin_learning(self, slug):
        """Mark a relearning as running. False if one already is."""
        if slug in self._learning:
            return False
        self._learning.add(slug)
        return True

    def end_learning(self, slug):
        """Mark a relearning as finished, however it went."""
        self._learning.discard(slug)

    async def learned(self, slug, usual):
        """Store the model's new "usually here" list for this camera."""
        scene = self._get(slug)
        ignored = {item.lower() for item in scene["ignored"]}
        scene["usual"] = [
            item for item in clean_items(usual) if item.lower() not in ignored
        ][: config.SCENE_MAX_ITEMS]
        scene["since_learn"] = 0
        scene["learned_at"] = _now()
        await self._save(slug)
        return self.view(slug)

    async def postpone(self, slug):
        """Put off the next relearning by a full round, after one failed."""
        scene = self._get(slug)
        scene["since_learn"] = 0
        await self._save(slug)

    async def set_notes(self, slug, notes):
        """Replace this camera's notes."""
        scene = self._get(slug)
        scene["notes"] = notes.strip()[: config.SCENE_NOTES_MAX]
        await self._save(slug)
        return self.view(slug)

    async def forget(self, slug, item):
        """Take one thing off the "usually here" list, and keep it off."""
        scene = self._get(slug)
        key = item.strip().lower()
        scene["usual"] = [u for u in scene["usual"] if u.lower() != key]
        if key and key not in {i.lower() for i in scene["ignored"]}:
            scene["ignored"].append(item.strip()[:_ITEM_MAX])
        await self._save(slug)
        return self.view(slug)

    async def restore(self, slug, item):
        """Let a relearning list something that was taken off by hand."""
        scene = self._get(slug)
        key = item.strip().lower()
        scene["ignored"] = [i for i in scene["ignored"] if i.lower() != key]
        await self._save(slug)
        return self.view(slug)

    async def reset(self, slug):
        """Forget everything learned about this camera. Its notes are kept."""
        scene = self._get(slug)
        notes, camera = scene["notes"], scene["camera"]
        self._scenes[slug] = scene = _empty(slug)
        scene["notes"], scene["camera"] = notes, camera
        await self._save(slug)
        return self.view(slug)

    async def _save(self, slug):
        scene = self._scenes[slug]
        payload = json.dumps(scene, indent=1)
        path = config.SCENE_DIR / f"{slug}.json"
        try:
            await asyncio.to_thread(write_atomic, path, payload)
        except OSError as error:  # noqa: BLE001 - descriptions go on regardless
            _LOGGER.warning("could not write %s: %s", path, error)
