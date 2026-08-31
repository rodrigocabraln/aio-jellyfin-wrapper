"""Reading a request the way the various Jellyfin clients actually send it."""

from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import parse_qsl

from aiohttp import web

from .config import Config

REQUEST_ID_KEY = web.RequestKey("request_id", str)


def path_and_embedded_query(request: web.Request) -> tuple[str, list[tuple[str, str]]]:
    """Split query data that external players percent-encode into the URL path."""
    path, separator, encoded_query = request.path.partition("?")
    return path, parse_qsl(encoded_query, keep_blank_values=True) if separator else []


def loggable_path(path: str) -> str:
    """Strip the release name that the virtual playback filename carries.

    `PlaybackInfo` builds `/Videos/{itemId}/{descriptive filename}` so the client has
    something to show in its source picker. That filename names what the user is watching, so it is
    replaced before the path reaches a log line.
    """
    return re.sub(r"(?i)^(/(?:emby/)?videos/[^/]+/).+$", r"\1<display>", path)


def query_items(request: web.Request) -> list[tuple[str, str]]:
    _, embedded = path_and_embedded_query(request)
    return list(request.query.items()) + embedded


def query_value(request: web.Request, name: str, default: str | None = None) -> str | None:
    wanted = name.casefold()
    return next((v for k, v in query_items(request) if k.casefold() == wanted), default)


def to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def request_id(request: web.Request) -> str:
    return request.get(REQUEST_ID_KEY, "unknown")


def base_url(config: Config, request: web.Request) -> str:
    if config.public_base_url:
        return config.public_base_url.rstrip("/")
    if config.trust_proxy:
        proto = request.headers.get("X-Forwarded-Proto", request.scheme).split(",")[0].strip()
        host = request.headers.get("X-Forwarded-Host", request.host).split(",")[0].strip()
        return f"{proto}://{host}"
    return f"{request.scheme}://{request.host}"


# --- Debug logging helpers -------------------------------------------------
# INFO stays redacted so a normal log can be shared. DEBUG is the opposite
# trade: it prints the request exactly as it arrived and every URL the wrapper
# derives from it, so a `LOG_LEVEL=DEBUG` log is a secret and must not be
# published. Only the password and the access token are held back, because a
# fingerprint identifies them across lines just as well.
CREDENTIAL_HEADERS = {
    "authorization", "x-emby-authorization", "x-mediabrowser-authorization",
    "x-jellyfin-authorization", "x-emby-token", "x-mediabrowser-token",
    "x-jellyfin-token", "x-api-key", "cookie",
}
CREDENTIAL_QUERY_KEYS = {"api_key", "token", "pw", "password"}
_PASSWORD_FIELDS = re.compile(r'(?i)("(?:pw|password)"\s*:\s*")[^"]*(")')


def token_fingerprint(value: str | None) -> str:
    """Identify a credential across log lines without writing it down."""
    if not value:
        return "none"
    return f"sha256:{hashlib.sha256(value.encode()).hexdigest()[:12]}/len={len(value)}"


def debug_query(request: web.Request) -> str:
    """Every query parameter with its value, credentials fingerprinted."""
    pairs = []
    for key, value in query_items(request):
        pairs.append(f"{key}={token_fingerprint(value) if key.casefold() in CREDENTIAL_QUERY_KEYS else value}")
    return "&".join(pairs) or "-"


def debug_headers(request: web.Request) -> str:
    parts = []
    for name, value in request.headers.items():
        parts.append(f"{name}: {token_fingerprint(value) if name.casefold() in CREDENTIAL_HEADERS else value}")
    return " | ".join(parts)


async def debug_body(request: web.Request) -> str:
    """Read and cache the body so the handler can still parse it afterwards."""
    if not request.can_read_body:
        return "-"
    try:
        text = await request.text()
    except Exception as exc:  # a truncated or non-text body must not break the request
        return f"<unreadable: {type(exc).__name__}>"
    return _PASSWORD_FIELDS.sub(r"\1<redacted>\2", text) or "-"
