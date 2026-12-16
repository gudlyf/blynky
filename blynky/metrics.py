"""Prometheus text for /metrics: how the vision models and the archive are doing.

Counters start at zero with the process, as Prometheus expects. Everything is
worked out when scraped, from state the app already keeps.
"""

from datetime import datetime

from . import config, notify, vision, webhook


def _escape(value):
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _labels(**labels):
    inner = ",".join(f'{key}="{_escape(value)}"' for key, value in labels.items())
    return "{" + inner + "}" if inner else ""


class _Writer:
    def __init__(self):
        self.lines = []

    def metric(self, name, kind, help_text, samples):
        """Add one metric: samples are (labels dict, value) pairs."""
        self.lines.append(f"# HELP {name} {help_text}")
        self.lines.append(f"# TYPE {name} {kind}")
        for labels, value in samples:
            self.lines.append(f"{name}{_labels(**labels)} {value}")

    def text(self):
        return "\n".join(self.lines) + "\n"


def _timestamp(stamp):
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def render(monitor):
    """Return every metric as Prometheus' text format."""
    out = _Writer()

    requests, seconds, cooling, last_ok = [], [], [], []
    for position, (provider, stat) in enumerate(vision.stats().values(), start=1):
        base = {
            "provider": provider["provider"],
            "model": provider["model"],
            "position": position,
        }
        for key, count in sorted(stat["by_task"].items()):
            task, outcome = key.split(":", 1)
            requests.append(({**base, "task": task, "outcome": outcome}, count))
        seconds.append((base, round(stat["seconds"], 3)))
        remaining = vision.status()[position - 1]["cooling_down"]
        cooling.append((base, remaining))
        when = _timestamp(stat["last_ok"])
        if when is not None:
            last_ok.append((base, when))
    out.metric(
        "blynky_vision_requests_total",
        "counter",
        "Requests to each vision provider, by task and outcome.",
        requests,
    )
    out.metric(
        "blynky_vision_request_seconds_total",
        "counter",
        "Time spent waiting on each vision provider.",
        seconds,
    )
    out.metric(
        "blynky_vision_cooldown_seconds",
        "gauge",
        "Seconds until a provider that failed is asked again.",
        cooling,
    )
    out.metric(
        "blynky_vision_last_answer_timestamp_seconds",
        "gauge",
        "When each provider last gave a usable answer.",
        last_ok,
    )

    stats = monitor.library.stats()
    out.metric(
        "blynky_archive_captures",
        "gauge",
        "Captures in the archive, by kind.",
        [({"kind": "motion"}, stats["motion"]), ({"kind": "still"}, stats["stills"])],
    )
    out.metric(
        "blynky_archive_bytes", "gauge", "Size of the archive.", [({}, stats["bytes"])]
    )
    out.metric(
        "blynky_archive_camera_captures",
        "gauge",
        "Captures in the archive, by camera.",
        [({"camera": c["camera"] or c["slug"]}, c["count"]) for c in stats["cameras"]],
    )
    out.metric(
        "blynky_undescribed_clips",
        "gauge",
        "Saved clips still waiting for a description.",
        [({}, monitor.backfill_status()["pending"])],
    )

    out.metric(
        "blynky_notifications_total",
        "counter",
        "Push notifications, by outcome.",
        [({"outcome": key}, value) for key, value in sorted(notify.counts().items())],
    )

    out.metric(
        "blynky_webhooks_total",
        "counter",
        "Webhook calls, by outcome.",
        [({"outcome": key}, value) for key, value in sorted(webhook.counts().items())],
    )

    polled = _timestamp(monitor.last_poll)
    out.metric(
        "blynky_last_poll_timestamp_seconds",
        "gauge",
        "When Blink was last checked successfully.",
        [({}, polled)] if polled is not None else [],
    )
    out.metric(
        "blynky_cameras",
        "gauge",
        "Cameras being watched.",
        [({}, len(monitor.cameras))],
    )
    out.metric(
        "blynky_info",
        "gauge",
        "Always 1; the labels say how Blynky is set up.",
        [
            (
                {
                    "first_provider": config.VISION_PROVIDER,
                    "first_model": config.VISION_MODEL,
                },
                1,
            )
        ],
    )
    return out.text()
