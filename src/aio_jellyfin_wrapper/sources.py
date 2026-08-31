"""Conversion of an AIOStreams entry into a Jellyfin `MediaSourceInfo`."""

from __future__ import annotations

from .ids import stream_id
from .presentation import source_display_filename, source_label, source_label_parts
from .streams import container_for, stream_values
from .subtitles import subtitle_codec
from .urls import is_http_url, rewrite_internal_url


def remux_provider_info(stream: dict, url: str, values: dict, headers: dict) -> dict:
    """Expose the metadata-only Remux extension the client understands."""
    data = stream.get("streamData") or {}
    service = data.get("service") or {}
    if not isinstance(service, dict):
        service = {"id": service}
    torrent = data.get("torrent") or {}
    line1, line2 = source_label_parts(stream, values.get("bitrate"))
    provider_info = {
        "descriptor": {
            "Http": {
                "url": url,
                "request_headers": headers,
                "response_headers": {},
            }
        },
        # The client may surface this instead of Path's last segment, so it carries
        # the same display string. Remux only uses it for probe-time matching.
        "filename": source_display_filename(stream, url, values.get("bitrate")),
        "name": line1 or None,
        "description": line2 or None,
        "source": data.get("addon"),
        "service_id": service.get("id"),
        "seeders": torrent.get("seeders") if isinstance(torrent, dict) else None,
        "size": values.get("size"),
        "duration": int(values["duration_ms"]) if values.get("duration_ms") else None,
        "stream_addon": data.get("addon"),
    }
    return {key: value for key, value in provider_info.items() if value is not None}


def _media_streams(stream: dict, subtitles: list[dict]) -> list[dict]:
    """Publish only track facts the upstream response actually reported."""
    data = stream.get("streamData") or {}
    result: list[dict] = []
    media_info = data.get("mediaInfo") or (stream.get("behaviorHints") or {}).get("mediaInfo") or {}
    if isinstance(media_info, dict):
        for idx, track in enumerate(media_info.get("streams") or media_info.get("mediaStreams") or []):
            if not isinstance(track, dict):
                continue
            kind = str(track.get("type") or track.get("codec_type") or "").lower()
            if kind not in {"video", "audio", "subtitle"}:
                continue
            out = {"Index": idx, "Type": kind.title()}
            for source, target in (("codec", "Codec"), ("language", "Language"), ("width", "Width"), ("height", "Height"), ("channels", "Channels"), ("bitrate", "BitRate")):
                if track.get(source) is not None:
                    out[target] = track[source]
            result.append(out)
    for idx, sub in enumerate(subtitles, start=len(result)):
        result.append({
            "Index": idx, "Type": "Subtitle", "Codec": subtitle_codec(sub["url"], sub.get("mime")),
            "Language": sub["language"], "Title": sub.get("title"), "Path": sub["url"],
            "DeliveryUrl": sub["url"], "DeliveryMethod": "External", "IsExternal": True,
            "IsExternalUrl": True, "IsTextSubtitleStream": True, "SupportsExternalStream": True,
        })
    return result


def media_source(stream: dict, position: int, manifest_url: str, fallback_runtime_ticks: int | None, subtitles: list[dict]) -> dict | None:
    data = stream.get("streamData") or {}
    if data.get("error") or str(data.get("type") or "").casefold() in {"error", "statistic"}:
        return None
    raw_url = stream.get("url") or stream.get("externalUrl")
    if not is_http_url(raw_url):
        return None
    url = rewrite_internal_url(raw_url, manifest_url)
    values = stream_values(stream, fallback_runtime_ticks)
    hints = stream.get("behaviorHints") or {}
    headers = ((hints.get("proxyHeaders") or {}).get("request") or {})
    return {
        "Protocol": "Http", "Id": stream_id(stream, position), "Path": url, "Type": "Default",
        "Container": container_for(stream, url), "Size": values["size"],
        "Name": source_label(stream, values["bitrate"]), "IsRemote": True,
        "RunTimeTicks": values["runtime_ticks"], "SupportsTranscoding": False,
        "SupportsDirectStream": False, "SupportsDirectPlay": True, "SupportsProbing": False,
        "VideoType": "VideoFile", "MediaStreams": _media_streams(stream, subtitles), "Bitrate": values["bitrate"],
        "RequiredHttpHeaders": headers, "TranscodingUrl": None,
        "Remux": {"ProviderInfo": remux_provider_info(stream, url, values, headers)},
    }
