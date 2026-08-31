"""URL predicates shared by every layer that handles upstream links."""

from __future__ import annotations

from urllib.parse import urlparse, urlunparse


def is_http_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = urlparse(value)
        return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)
    except ValueError:
        return False


def rewrite_internal_url(value: str, manifest_url: str) -> str:
    parsed = urlparse(value)
    if (parsed.hostname or "").lower() != "aiostreams":
        return value
    origin = urlparse(manifest_url)
    netloc = origin.netloc
    return urlunparse((origin.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment))
