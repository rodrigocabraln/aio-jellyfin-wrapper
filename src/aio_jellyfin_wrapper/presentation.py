"""Every string the client shows in its source picker.

The client builds a picker row from the source's filename and appends the size
itself; it never renders `MediaSourceInfo.Name`. The exact field it reads is not
known, so `sources.py` puts the same display string in every candidate it owns.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from urllib.parse import urlparse

from .streams import stream_filename, stream_values
from .urls import is_http_url

SERVICE_NAMES = {
    "real-debrid": "Real-Debrid",
    "realdebrid": "Real-Debrid",
    "alldebrid": "AllDebrid",
    "premiumize": "Premiumize",
    "torbox": "TorBox",
    "debrid-link": "Debrid-Link",
    "easydebrid": "EasyDebrid",
    "offcloud": "Offcloud",
    "pikpak": "PikPak",
}
# AIOStreams omits `streamData.service` entirely for sources that never touch a
# debrid (schemas.ts makes it optional, and `cached` required when present), so
# these have no cache state to report rather than an unknown one.
DIRECT_SOURCE_LABELS = {
    "usenet": "Usenet",
    "stremio_usenet": "Usenet",
    "live": "Live",
    "youtube": "YouTube",
    "external": "External",
    "archive": "Archive",
}
DIRECT_SOURCE_DEFAULT = "Direct"

# The client renders a single row per source and appends the size itself, so the
# prefix stays short enough that the original AIO filename survives truncation.
DISPLAY_PREFIX_LIMIT = 100


def human_size(size: int | float | None) -> str | None:
    if not isinstance(size, (int, float)) or isinstance(size, bool) or size < 0:
        return None
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(size)
    unit = units[0]
    for unit in units:
        if value < 1000 or unit == units[-1]:
            break
        value /= 1000
    return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"


def human_bitrate(value: int | None) -> str | None:
    if not value or value < 0:
        return None
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f} Mbps"
    if value >= 1_000:
        return f"{value / 1_000:.0f} Kbps"
    return f"{value} bps"


def _text_values(value: object) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if item is not None and str(item).strip()]
    if value is not None and str(value).strip():
        return [str(value).strip()]
    return []


def _headline(stream: dict, bitrate: int | None = None, *, include_size: bool = True) -> str:
    """Compact technical summary: icon, debrid service, media attributes, bitrate."""
    data = stream.get("streamData") or {}
    parsed = data.get("parsedFile") or {}
    service = data.get("service") or {}
    if not isinstance(service, dict):
        service = {"id": service}
    service_id = service.get("id")
    if service_id:
        cached = service.get("cached")
        icon = "⚡" if cached is True else "⏳" if cached is False else ""
        provider = SERVICE_NAMES.get(str(service_id).lower(), service_id)
    else:
        icon = "🌐"
        provider = DIRECT_SOURCE_LABELS.get(str(data.get("type") or "").lower(), DIRECT_SOURCE_DEFAULT)

    technical: list[str] = []
    for key in ("resolution", "quality", "visualTags", "encode", "audioTags", "audioChannels", "languages"):
        technical.extend(_text_values(parsed.get(key)))

    values = stream_values(stream)
    parts = [str(provider) if provider else None, " ".join(technical) or None]
    if include_size:
        parts.append(human_size(values["size"]))
    parts.append(human_bitrate(bitrate if bitrate is not None else values["bitrate"]))
    line = " · ".join(x for x in parts if x)
    if icon:
        line = f"{icon} {line}" if line else icon
    return line


def source_label_parts(stream: dict, bitrate: int | None = None) -> tuple[str, str]:
    data = stream.get("streamData") or {}
    line1 = _headline(stream, bitrate)

    fallback = stream_filename(stream) or stream.get("name") or stream.get("description")
    provenance = " / ".join(str(x) for x in (data.get("addon"), data.get("indexer")) if x)
    torrent = data.get("torrent") or {}
    applicable = is_http_url(stream.get("url") or stream.get("externalUrl"))
    seeders = torrent.get("seeders") if isinstance(torrent, dict) else None
    availability = []
    if applicable and isinstance(seeders, (int, float)) and not isinstance(seeders, bool):
        availability.append(f"{int(seeders)} seeders")
    if applicable and data.get("age") is not None:
        availability.append(str(data["age"]))
    line2 = " · ".join(x for x in (fallback, provenance, " · ".join(availability)) if x)
    return line1, line2


def source_label(stream: dict, bitrate: int | None = None) -> str:
    line1, line2 = source_label_parts(stream, bitrate)
    return "\n".join(x for x in (line1, line2) if x) or "AIOStreams source"


def source_display_filename(stream: dict, url: str, bitrate: int | None = None) -> str:
    """Build the client's display filename while keeping AIO's filename at the end."""
    data = stream.get("streamData") or {}
    # Size is omitted: the client already appends MediaSourceInfo.Size to the row.
    headline = _headline(stream, bitrate, include_size=False)
    provenance = " - ".join(str(x) for x in (data.get("addon"), data.get("indexer")) if x)

    original = stream_filename(stream) or PurePosixPath(urlparse(url).path).name or "stream"
    # A provider filename is untrusted and may contain path/control characters.
    # Keep its visible text and extension, but force it to remain one URL segment.
    original = re.sub(r"[\\/?#\x00-\x1f\x7f]+", "_", str(original)).strip() or "stream"
    # Bound only our descriptive prefix; the original AIO filename remains intact.
    # Whole components are dropped rather than cut, so no word ends up truncated.
    prefix = ""
    for part in (headline, provenance):
        if not part:
            continue
        candidate = f"{prefix} · {part}" if prefix else part
        if len(candidate) <= DISPLAY_PREFIX_LIMIT:
            prefix = candidate
    display = f"{prefix} · {original}" if prefix else original
    return re.sub(r"[\\/?#\x00-\x1f\x7f]+", "_", display)
