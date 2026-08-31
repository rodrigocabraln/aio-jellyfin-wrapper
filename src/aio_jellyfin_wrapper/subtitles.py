"""External subtitle tracks offered alongside a source."""

from __future__ import annotations

import mimetypes
from pathlib import PurePosixPath
from urllib.parse import urlparse

from .urls import is_http_url, rewrite_internal_url


def subtitle_codec(url: str, mime: str | None = None) -> str | None:
    ext = PurePosixPath(urlparse(url).path).suffix.lower().lstrip(".")
    if ext in {"srt", "vtt", "ass", "ssa"}:
        return ext
    guessed = mime or mimetypes.guess_type(url)[0]
    return {"text/vtt": "vtt", "application/x-subrip": "srt", "text/srt": "srt", "text/x-ssa": "ass"}.get(guessed or "")


def normalize_subtitles(*groups: object, manifest_url: str) -> list[dict]:
    result: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for group in groups:
        entries = group if isinstance(group, list) else []
        for sub in entries:
            if not isinstance(sub, dict):
                continue
            subtitle_id = str(sub.get("id") or "").casefold()
            language_value = str(sub.get("lang") or sub.get("language") or "")
            if subtitle_id.startswith(("error.", "aiostreamserror")) or language_value.startswith("[❌]"):
                continue
            raw_url = sub.get("url") or sub.get("externalUrl")
            if not is_http_url(raw_url):
                continue
            url = rewrite_internal_url(raw_url, manifest_url)
            language = language_value or "und"
            key = (url, language)
            if key in seen:
                continue
            seen.add(key)
            result.append({"url": url, "language": language, "title": sub.get("title"), "mime": sub.get("mimeType") or sub.get("mime")})
    return result
