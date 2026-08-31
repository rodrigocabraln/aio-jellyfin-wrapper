"""Playback handoff: describe the sources, then redirect to the chosen one.

No handler here ever opens the selected URL. The wrapper answers `PlaybackInfo`
from the AIOStreams response and hands the client a `302` to the provider.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable
from urllib.parse import quote

from aiohttp import web

from .aio_client import AIOClient, AIOError
from .config import Config
from .db import Database
from .items import runtime_ticks
from .library import series_meta
from .presentation import source_display_filename
from .sources import media_source
from .subtitles import normalize_subtitles
from .web_utils import base_url, query_value, request_id, to_int

LOG = logging.getLogger("aio_jellyfin_wrapper")

PROGRESS_WRITE_INTERVAL_SECONDS = 30.0
PROGRESS_TRACKER_MAX_ENTRIES = 256


@dataclass(slots=True)
class _PendingProgress:
    position_ticks: int | None
    last_persisted_at: float | None


class ProgressWriter:
    """Bound progress writes while retaining the newest position for a final flush."""

    def __init__(
        self,
        db: Database,
        *,
        interval: float = PROGRESS_WRITE_INTERVAL_SECONDS,
        max_entries: int = PROGRESS_TRACKER_MAX_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.db = db
        self.interval = max(0.0, interval)
        self.max_entries = max(1, max_entries)
        self.clock = clock
        self._pending: OrderedDict[str, _PendingProgress] = OrderedDict()

    def _remember(self, item_id: str, position_ticks: int | None) -> _PendingProgress:
        pending = self._pending.get(item_id)
        if pending is None:
            pending = _PendingProgress(position_ticks, None)
            self._pending[item_id] = pending
        else:
            if position_ticks is not None:
                pending.position_ticks = position_ticks
            self._pending.move_to_end(item_id)
        while len(self._pending) > self.max_entries:
            self._pending.popitem(last=False)
        return pending

    def record(
        self,
        item_id: str,
        event: str,
        *,
        position_ticks: int | None,
        completed: bool,
    ) -> bool:
        """Return whether this event asked the database to persist user state."""
        now = self.clock()

        if completed:
            self._pending.pop(item_id, None)
            self.db.update_state(item_id, played=True, position_ticks=0, stopped=event == "stopped")
            return True

        if event == "playing":
            # A new playback session must not inherit the throttle window of an
            # abandoned session for the same item.
            self._pending.pop(item_id, None)
            self._remember(item_id, position_ticks)
            return False

        pending = self._remember(item_id, position_ticks)

        if event == "stopped":
            self._pending.pop(item_id, None)
            self.db.update_state(item_id, position_ticks=pending.position_ticks, stopped=True)
            return True

        if event != "progress" or pending.position_ticks is None:
            return False

        if pending.last_persisted_at is None or now - pending.last_persisted_at >= self.interval:
            self.db.update_state(item_id, position_ticks=pending.position_ticks)
            pending.last_persisted_at = now
            return True
        return False

    def flush_all(self) -> None:
        """Persist the newest positions during a graceful application shutdown."""
        pending, self._pending = self._pending, OrderedDict()
        for item_id, value in pending.items():
            if value.position_ticks is not None:
                self.db.update_state(item_id, position_ticks=value.position_ticks)


class Playback:
    def __init__(self, config: Config, db: Database, stream_client: AIOClient, metadata_client: AIOClient):
        self.config = config
        self.db = db
        self.stream_client = stream_client
        self.metadata_client = metadata_client
        self.progress = ProgressWriter(db)

    def _playable(self, item_id: str) -> tuple[dict, str]:
        stored = self.db.get_item(item_id)
        if not stored or stored["kind"] not in {"movie", "episode"}:
            raise web.HTTPNotFound()
        return stored, "movie" if stored["kind"] == "movie" else "series"

    async def _runtime_fallback(self, stored: dict) -> int | None:
        """Runtime is the only metadata playback needs, and it is optional."""
        try:
            if stored["kind"] == "movie":
                meta = await self.metadata_client.meta("movie", stored["upstream_id"])
            else:
                series = await series_meta(self.metadata_client, stored)
                video = next((v for v in (series.get("videos") or []) if isinstance(v, dict) and str(v.get("id")) == stored["upstream_id"]), {})
                meta = dict(series) | video
        except AIOError:
            # AIOStreams can expose stream resources without a metadata addon.
            return None
        return runtime_ticks(meta)

    async def playback_info(self, item_id: str, request: web.Request) -> web.Response:
        stored, kind = self._playable(item_id)
        fallback = await self._runtime_fallback(stored)
        streams = await self.stream_client.streams(kind, stored["upstream_id"])
        extra_subs = await self.stream_client.subtitles(kind, stored["upstream_id"])
        sources = []
        for position, stream in enumerate(streams):
            subs = normalize_subtitles(stream.get("subtitles"), extra_subs, manifest_url=self.config.manifest_url)
            source = media_source(stream, position, self.config.manifest_url, fallback, subs)
            if source is None:
                LOG.debug("Source skipped: request_id=%s position=%d reason=no_http_url stream=%s", request_id(request), position, stream.get("name") or stream.get("description"))
                continue
            upstream_url = source["Path"]
            display_filename = source_display_filename(stream, upstream_url, source["Bitrate"])
            source["Path"] = (
                f"{base_url(self.config, request)}/Videos/{item_id}/{quote(display_filename, safe='')}"
                f"?mediaSourceId={quote(source['Id'], safe='')}"
            )
            sources.append(source)
            LOG.debug(
                "Source offered: request_id=%s position=%d id=%s container=%s size=%s bitrate=%s subtitles=%d display=%r virtual_path=%s upstream_url=%s headers=%s",
                request_id(request), position, source["Id"], source["Container"], source["Size"], source["Bitrate"],
                len(subs), display_filename, source["Path"], upstream_url, source["RequiredHttpHeaders"],
            )
        LOG.info("Playback conversion: request_id=%s item_kind=%s upstream_streams=%d media_sources=%d", request_id(request), stored["kind"], len(streams), len(sources))
        return web.json_response({"MediaSources": sources, "PlaySessionId": uuid.uuid4().hex})

    async def video_redirect(self, item_id: str, request: web.Request) -> web.Response:
        """Hand the client the selected upstream URL without opening the video."""
        stored, kind = self._playable(item_id)
        streams = await self.stream_client.streams(kind, stored["upstream_id"])
        requested_source_id = query_value(request, "mediaSourceId")
        LOG.debug("Handoff requested: request_id=%s item_id=%s upstream_id=%s requested_source=%s", request_id(request), item_id, stored["upstream_id"], requested_source_id)
        selected = None
        for position, stream in enumerate(streams):
            source = media_source(stream, position, self.config.manifest_url, None, [])
            if source and (source["Id"] == requested_source_id or (not requested_source_id and selected is None)):
                selected = source
                if requested_source_id:
                    break
        # Some Jellyfin clients send the parent item ID for the first source.
        if selected is None and requested_source_id == item_id:
            selected = next(
                (source for position, stream in enumerate(streams)
                 if (source := media_source(stream, position, self.config.manifest_url, None, []))),
                None,
            )
        if selected is None:
            LOG.warning(
                "Playback source not found: request_id=%s item_kind=%s requested_source=%s upstream_streams=%d",
                request_id(request), stored["kind"], bool(requested_source_id), len(streams),
            )
            LOG.debug(
                "Playback source not found: request_id=%s requested_source=%s candidates=%s",
                request_id(request), requested_source_id, self._candidate_ids(streams),
            )
            raise web.HTTPNotFound()
        LOG.info(
            "Playback URL handoff: request_id=%s item_kind=%s selected_source=%s status=302",
            request_id(request), stored["kind"], bool(requested_source_id),
        )
        LOG.debug(
            "Playback URL handoff: request_id=%s selected_id=%s location=%s",
            request_id(request), selected["Id"], selected["Path"],
        )
        raise web.HTTPFound(location=selected["Path"])

    def _candidate_ids(self, streams: list[dict]) -> list[str]:
        """The IDs the client could have asked for, to compare against the one it sent."""
        sources = (media_source(stream, position, self.config.manifest_url, None, []) for position, stream in enumerate(streams))
        return [source["Id"] for source in sources if source]

    async def play_event(self, request: web.Request, event: str) -> web.Response:
        try: body = await request.json()
        except Exception: body = {}
        item_id = body.get("ItemId") or body.get("itemId")
        if item_id:
            position = body.get("PositionTicks", body.get("positionTicks"))
            completed = body.get("PlayedToCompletion", body.get("playedToCompletion")) is True
            persisted = self.progress.record(
                str(item_id), event,
                position_ticks=to_int(position) if position is not None else None,
                completed=completed,
            )
            LOG.debug(
                "Play event: request_id=%s item_id=%s event=%s completed=%s position_ticks=%s persisted=%s",
                request_id(request), item_id, event, completed, position, persisted,
            )
        return web.Response(status=204)
