"""Routing table for the Jellyfin API surface the client actually calls."""

from __future__ import annotations

import logging
import re
import time
import uuid

import aiohttp
from aiohttp import web

from . import __version__
from .aio_client import AIOClient, AIOError
from .config import Config
from .db import Database
from .library import Library
from .playback import Playback
from .system import AUTH_HEADERS, TOKEN_HEADERS, System
from .web_utils import (
    REQUEST_ID_KEY,
    debug_body,
    debug_headers,
    debug_query,
    loggable_path,
    path_and_embedded_query,
    query_items,
    query_value,
    request_id,
    to_int,
    token_fingerprint,
)

LOG = logging.getLogger("aio_jellyfin_wrapper")

# Endpoints the client calls before it holds a token.
PUBLIC_PATHS = {
    "/system/info/public", "/health", "/users/authenticatebyname", "/users/public",
    "/branding/configuration", "/quickconnect/enabled", "/system/ping",
    "/api/v1/auth/providers", "/identity",
}


class Server:
    def __init__(self, config: Config, db: Database, stream_client: AIOClient, metadata_client: AIOClient):
        self.config = config
        self.db = db
        self.system = System(config, db)
        self.library = Library(config, db, metadata_client)
        self.playback = Playback(config, db, stream_client, metadata_client)

    async def dispatch(self, request: web.Request) -> web.StreamResponse:
        path, _ = path_and_embedded_query(request)
        if path.casefold() == "/emby" or path.casefold().startswith("/emby/"):
            path = path[5:] or "/"
        low = path.casefold().rstrip("/") or "/"
        public = low in PUBLIC_PATHS or bool(re.fullmatch(r"/users/public/[^/]+", low))
        presented = self.system.token(request)
        LOG.debug("Routing: request_id=%s method=%s raw_path=%s normalized=%s public=%s token=%s", request_id(request), request.method, request.path_qs, low, public, token_fingerprint(presented))
        if not public and not self.db.valid_token(presented):
            present = [name for name in AUTH_HEADERS + TOKEN_HEADERS if request.headers.get(name)]
            LOG.warning("Authentication rejected: %s %s; auth_headers=%s; token_query=%s", request.method, loggable_path(path), present, bool(query_value(request, "api_key") or query_value(request, "token")))
            raise web.HTTPUnauthorized()
        try:
            return await self._route(request, path, low)
        except AIOError as exc:
            LOG.warning("Request failed upstream: request_id=%s error=%s", request_id(request), exc)
            return web.json_response({"type": "about:blank", "title": "Upstream provider unavailable", "status": 502}, status=502)

    async def _route(self, request: web.Request, path: str, low: str) -> web.StreamResponse:
        method = request.method
        if low == "/health" and method == "GET":
            return web.json_response({"status": "ok"})
        if low == "/system/ping" and method in {"GET", "POST"}:
            return web.json_response("Jellyfin Server")
        if low == "/system/info/public" and method == "GET":
            return web.json_response(self.system.info(public=True, request=request))
        if low == "/system/info" and method == "GET":
            return web.json_response(self.system.info(public=False, request=request))
        if low == "/system/endpoint" and method == "GET":
            return web.json_response({"IsLocal": False, "IsInNetwork": True})
        if low == "/users/authenticatebyname" and method == "POST":
            return await self.system.authenticate(request)
        if low == "/branding/configuration" and method == "GET":
            return web.json_response({"LoginDisclaimer": "", "CustomCss": "", "SplashscreenEnabled": False})
        if low == "/quickconnect/enabled" and method == "GET":
            return web.json_response(False)
        if low == "/users/public" and method == "GET":
            return web.json_response([self.system.user()])
        if re.fullmatch(r"/users/public/[^/]+", low) and method == "GET":
            return web.json_response(self.system.user())
        if low == "/users/me" and method == "GET":
            return web.json_response(self.system.user())
        if re.fullmatch(r"/users/([^/]+)", low) and method == "GET":
            return web.json_response(self.system.user())
        if low == "/users/logout" and method == "POST":
            if token := self.system.token(request): self.db.revoke_token(token)
            return web.Response(status=204)
        if low in {"/user_views", "/userviews"} or re.fullmatch(r"/users/[^/]+/views", low):
            return web.json_response({"Items": [self.system.view()], "TotalRecordCount": 1, "StartIndex": 0})
        if low == "/sessions/capabilities/full" and method == "POST":
            return web.Response(status=204)
        if low == "/sessions" and method == "GET":
            return web.json_response(self.system.sessions(request))
        if low == "/shows/nextup" and method == "GET":
            return web.json_response({"Items": [], "TotalRecordCount": 0, "StartIndex": to_int(query_value(request, "startIndex"))})
        if low == "/search/hints" and method == "GET":
            return await self.library.search_hints(request)
        if low == "/items" and method == "GET":
            return await self.library.items(request)
        if re.fullmatch(r"/users/[^/]+/items", low) and method == "GET":
            return await self.library.items(request)
        if re.fullmatch(r"/users/[^/]+/items/resume", low) and method == "GET":
            values = await self.library.load_items(self.db.resumable_ids())
            start, limit = to_int(query_value(request, "startIndex")), to_int(query_value(request, "limit"), len(values))
            return web.json_response({"Items": values[start:start + limit], "TotalRecordCount": len(values), "StartIndex": start})
        match = re.fullmatch(r"/(?:users/[^/]+/)?items/([^/]+)", low)
        if match and method == "GET":
            return await self.library.item_detail(match.group(1))
        match = re.fullmatch(r"/shows/([^/]+)/seasons", low)
        if match and method == "GET":
            return await self.library.seasons(match.group(1))
        match = re.fullmatch(r"/shows/([^/]+)/episodes", low)
        if match and method == "GET":
            return await self.library.episodes(match.group(1), request)
        match = re.fullmatch(r"/items/([^/]+)/playbackinfo", low)
        if match and method in {"GET", "POST"}:
            return await self.playback.playback_info(match.group(1), request)
        match = re.fullmatch(r"/videos/([^/]+)/[^/]+", low)
        if match and method in {"GET", "HEAD"}:
            return await self.playback.video_redirect(match.group(1), request)
        match = re.fullmatch(r"/items/([^/]+)/images/(primary|backdrop)(?:/\d+)?", low)
        if match and method == "GET":
            return await self.library.image(match.group(1), match.group(2))
        if low in {"/sessions/playing", "/sessions/playing/progress", "/sessions/playing/stopped"} and method == "POST":
            event = low.rsplit("/", 1)[-1]
            return await self.playback.play_event(request, event)
        match = re.fullmatch(r"/users/[^/]+/playeditems/([^/]+)", low)
        if match and method in {"POST", "DELETE"}:
            state = self.db.update_state(match.group(1), played=method == "POST", position_ticks=0 if method == "DELETE" else None)
            return web.json_response(state)
        match = re.fullmatch(r"/users/[^/]+/favoriteitems/([^/]+)", low)
        if match and method in {"POST", "DELETE"}:
            return web.json_response(self.db.update_state(match.group(1), favorite=method == "POST"))
        LOG.info("Unimplemented Jellyfin endpoint: %s %s", method, path)
        raise web.HTTPNotFound()


async def create_app(config: Config) -> web.Application:
    db = Database(config.data_dir, config.username)
    session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30), connector=aiohttp.TCPConnector(use_dns_cache=False))
    stream_client = AIOClient(config, session, role="streams")
    metadata_client = AIOClient(config, session, manifest_url=config.metadata_manifest_url, user_agent=f"AIO-Jellyfin-Wrapper/{__version__}", role="metadata")
    server = Server(config, db, stream_client, metadata_client)

    @web.middleware
    async def request_logging(request: web.Request, handler):
        identifier = uuid.uuid4().hex[:12]
        request[REQUEST_ID_KEY] = identifier
        verbose = LOG.isEnabledFor(logging.DEBUG)
        started = time.monotonic()
        status = 500
        location = None
        if verbose:
            # Reading here caches the body, so the handler still parses it normally.
            LOG.debug("HTTP in: request_id=%s method=%s url=%s query=%s headers=%s body=%s", identifier, request.method, request.path_qs, debug_query(request), debug_headers(request), await debug_body(request))
        try:
            response = await handler(request)
            status = response.status
            location = response.headers.get("Location")
            response.headers["X-Request-Id"] = identifier
            return response
        except web.HTTPException as exc:
            status = exc.status
            location = exc.headers.get("Location")
            exc.headers["X-Request-Id"] = identifier
            raise
        finally:
            elapsed_ms = (time.monotonic() - started) * 1000
            if verbose:
                LOG.debug("HTTP out: request_id=%s method=%s url=%s status=%d location=%s elapsed_ms=%d", identifier, request.method, request.path_qs, status, location or "-", elapsed_ms)
            else:
                level = logging.DEBUG if request.path.casefold() == "/health" else logging.INFO
                safe_path, _ = path_and_embedded_query(request)
                query_keys = sorted({key for key, _ in query_items(request)})
                LOG.log(level, "HTTP request: request_id=%s method=%s path=%s query_keys=%s status=%d elapsed_ms=%d", identifier, request.method, loggable_path(safe_path), query_keys, status, elapsed_ms)

    app = web.Application(middlewares=[request_logging])
    app[web.AppKey("db", Database)] = db
    app[web.AppKey("aio_session", aiohttp.ClientSession)] = session
    app[web.AppKey("server", Server)] = server
    app.router.add_route("*", "/{tail:.*}", server.dispatch)

    async def cleanup(_: web.Application) -> None:
        await session.close()
        server.playback.progress.flush_all()
        db.close()
    app.on_cleanup.append(cleanup)
    return app
