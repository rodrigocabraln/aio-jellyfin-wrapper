"""Facts read straight out of an AIOStreams stream entry.

Nothing here invents data: a value is published only when the upstream response
carries it, or when it follows arithmetically from values that it does.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from urllib.parse import urlparse

TICKS_PER_MS = 10_000


def stream_values(stream: dict, fallback_runtime_ticks: int | None = None) -> dict:
    data = stream.get("streamData") or {}
    hints = stream.get("behaviorHints") or {}
    size = data.get("size")
    if not isinstance(size, (int, float)) or isinstance(size, bool):
        size = hints.get("videoSize")
    size = int(size) if isinstance(size, (int, float)) and not isinstance(size, bool) and size >= 0 else None

    duration = data.get("duration")
    duration_ms = float(duration) if isinstance(duration, (int, float)) and not isinstance(duration, bool) and duration > 0 else None
    runtime_ticks = int(duration_ms * TICKS_PER_MS) if duration_ms else fallback_runtime_ticks

    bitrate = next(
        (int(v) for v in (
            data.get("bitrate"), data.get("bitRate"), data.get("Bitrate"), data.get("BitRate"),
            stream.get("bitrate"), stream.get("bitRate"), hints.get("bitrate"), hints.get("bitRate"),
        ) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0),
        None,
    )
    if bitrate is None and size is not None and duration_ms:
        bitrate = round(size * 8 * 1000 / duration_ms)
    return {"size": size, "duration_ms": duration_ms, "runtime_ticks": runtime_ticks, "bitrate": bitrate}


def stream_filename(stream: dict) -> str | None:
    data = stream.get("streamData") or {}
    hints = stream.get("behaviorHints") or {}
    return data.get("filename") or hints.get("filename")


def container_for(stream: dict, url: str) -> str | None:
    data = stream.get("streamData") or {}
    parsed = data.get("parsedFile") or {}
    value = parsed.get("container") or parsed.get("extension")
    if value:
        return str(value).lower().lstrip(".")
    for candidate in (stream_filename(stream), PurePosixPath(urlparse(url).path).name):
        if candidate and "." in candidate:
            ext = candidate.rsplit(".", 1)[-1].lower()
            if re.fullmatch(r"[a-z0-9]{1,8}", ext):
                return ext
    return None
