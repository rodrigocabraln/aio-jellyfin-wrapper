"""Search, item details and the series tree, all backed by the metadata addon."""

from __future__ import annotations

import logging
import re

from aiohttp import web

from .aio_client import AIOClient
from .config import Config
from .db import Database
from .ids import stable_id
from .items import VIEW_ID, base_item, image_tags, year
from .urls import is_http_url, rewrite_internal_url
from .web_utils import query_value, request_id, to_int

LOG = logging.getLogger("aio_jellyfin_wrapper")

# Season items have no upstream id of their own, so they are keyed by
# "{series id}\x1f{season number}" — a separator no Stremio id contains.
SEASON_SEPARATOR = "\x1f"


async def series_meta(metadata_client: AIOClient, stored: dict) -> dict:
    """Resolve the series a stored season or episode belongs to."""
    series_id = stored["payload"].get("series_id") or stored["upstream_id"].split(SEASON_SEPARATOR, 1)[0]
    return await metadata_client.meta("series", str(series_id))


class Library:
    def __init__(self, config: Config, db: Database, metadata_client: AIOClient):
        self.config = config
        self.db = db
        self.metadata_client = metadata_client

    def remember_preview(self, meta: dict) -> tuple[str, str]:
        kind = "series" if str(meta.get("type", "")).lower() == "series" else "movie"
        item_id = stable_id(kind, str(meta["id"]))
        self.db.put_item(item_id, kind, str(meta["id"]), meta)
        LOG.debug("Item remembered: id=%s kind=%s upstream_id=%s name=%r", item_id, kind, meta["id"], meta.get("name"))
        return item_id, kind

    async def search_hints(self, request: web.Request) -> web.Response:
        term = query_value(request, "searchTerm", "") or ""
        kinds = self._requested_search_kinds(request)
        metas = await self.metadata_client.search(term, kinds)
        hints = []
        for meta in metas:
            item_id, kind = self.remember_preview(meta)
            hints.append({"ItemId": item_id, "Id": item_id, "Name": meta.get("name") or "Untitled", "MatchedTerm": term, "ProductionYear": year(meta), "Type": "Series" if kind == "series" else "Movie", "IsFolder": kind == "series", "MediaType": "Video", "PrimaryImageTag": image_tags(meta).get("Primary")})
        start, limit = to_int(query_value(request, "startIndex")), to_int(query_value(request, "limit"), len(hints))
        LOG.debug("Search hints: request_id=%s term=%r kinds=%s results=%d window=%d:%d", request_id(request), term, ",".join(kinds), len(hints), start, start + limit)
        return web.json_response({"SearchHints": hints[start:start + limit], "TotalRecordCount": len(hints)})

    async def items(self, request: web.Request) -> web.Response:
        term = query_value(request, "searchTerm")
        parent = query_value(request, "parentId")
        provider_filter = query_value(request, "anyProviderIdEquals")
        filters = (query_value(request, "filters", "") or "").casefold()
        if term:
            metas = await self.metadata_client.search(term, self._requested_search_kinds(request))
            values = []
            for meta in metas:
                item_id, kind = self.remember_preview(meta)
                values.append(base_item(self.db, item_id, kind, meta, parent_id=VIEW_ID))
        elif provider_filter:
            upstream_id = self._provider_filter_id(provider_filter)
            stored = self.db.find_item_by_upstream_id(upstream_id) if upstream_id else None
            values = [await self._dto(stored, stored["id"])] if stored else []
        elif "isresumable" in filters:
            values = await self.load_items(self.db.resumable_ids())
        elif "isfavorite" in filters:
            values = await self.load_items(self.db.favorite_ids())
        elif not parent or parent == VIEW_ID:
            values = []
        else:
            stored = self.db.get_item(parent)
            values = await self._children(stored) if stored else []
        start, limit = to_int(query_value(request, "startIndex")), to_int(query_value(request, "limit"), len(values))
        LOG.info("Items result: request_id=%s mode=%s include_types=%s total=%d returned=%d", request_id(request), "search" if term else "provider" if provider_filter else "browse", query_value(request, "includeItemTypes") or "default", len(values), len(values[start:start + limit]))
        LOG.debug("Items result: request_id=%s term=%r parent=%s provider_filter=%s filters=%s items=%s", request_id(request), term, parent, provider_filter, filters or "-", [(v.get("Id"), v.get("Type"), v.get("Name")) for v in values])
        return web.json_response({"Items": values[start:start + limit], "TotalRecordCount": len(values), "StartIndex": start})

    @staticmethod
    def _requested_search_kinds(request: web.Request) -> tuple[str, ...]:
        raw = (query_value(request, "includeItemTypes") or "").casefold()
        requested = tuple(kind for kind in ("movie", "series") if not raw or kind in raw)
        return requested or ("movie", "series")

    @staticmethod
    def _provider_filter_id(value: str) -> str | None:
        imdb = re.search(r"tt\d+", value, re.IGNORECASE)
        return imdb.group(0).lower() if imdb else None

    async def load_items(self, item_ids: list[str]) -> list[dict]:
        values = [await self.load_item(item_id) for item_id in item_ids]
        return [value for value in values if value]

    async def load_item(self, item_id: str) -> dict | None:
        stored = self.db.get_item(item_id)
        return await self._dto(stored, item_id) if stored else None

    async def _dto(self, stored: dict, item_id: str) -> dict:
        """Refresh a stored item against the metadata addon before rendering it."""
        kind, payload = stored["kind"], stored["payload"]
        LOG.debug("Item refresh: id=%s kind=%s upstream_id=%s", item_id, kind, stored["upstream_id"])
        if kind in {"movie", "series"}:
            payload = await self.metadata_client.meta(kind, stored["upstream_id"])
            self.db.put_item(item_id, kind, stored["upstream_id"], payload)
        elif kind in {"season", "episode"}:
            meta = await series_meta(self.metadata_client, stored)
            if kind == "episode":
                video = self.find_video(meta, stored["upstream_id"])
                if video:
                    payload = dict(video) | {
                        "name": video.get("title") or video.get("name") or f"Episode {video.get('episode')}",
                        "_parent_id": stable_id("season", f"{meta['id']}{SEASON_SEPARATOR}{to_int(video.get('season'))}"),
                        "series_id": meta["id"], "series_name": meta.get("name"),
                    }
            else:
                number = to_int(stored["upstream_id"].split(SEASON_SEPARATOR, 1)[1])
                payload = self._season_payload(meta, number, stable_id("series", str(meta["id"])))
            self.db.put_item(item_id, kind, stored["upstream_id"], payload)
        return base_item(self.db, item_id, kind, payload, parent_id=payload.get("_parent_id"))

    @staticmethod
    def find_video(meta: dict, upstream_id: str) -> dict | None:
        return next((v for v in (meta.get("videos") or []) if isinstance(v, dict) and str(v.get("id")) == upstream_id), None)

    @staticmethod
    def _season_payload(meta: dict, number: int, series_item_id: str) -> dict:
        return {"name": "Specials" if number == 0 else f"Season {number}", "IndexNumber": number, "season": number, "_parent_id": series_item_id, "series_id": meta["id"]}

    async def item_detail(self, item_id: str) -> web.Response:
        item = await self.load_item(item_id)
        if not item:
            raise web.HTTPNotFound()
        return web.json_response(item)

    async def _children(self, stored: dict) -> list[dict]:
        if stored["kind"] == "series":
            return await self._season_items(stored)
        if stored["kind"] == "season":
            return await self._episode_items(stored)
        return []

    async def _season_items(self, stored: dict) -> list[dict]:
        meta = await series_meta(self.metadata_client, stored)
        series_item_id = stable_id("series", str(meta["id"]))
        numbers = sorted({int(v.get("season", 0)) for v in (meta.get("videos") or []) if isinstance(v, dict) and v.get("season") is not None})
        result = []
        for number in numbers:
            upstream = f"{meta['id']}{SEASON_SEPARATOR}{number}"
            item_id = stable_id("season", upstream)
            payload = self._season_payload(meta, number, series_item_id)
            self.db.put_item(item_id, "season", upstream, payload)
            dto = base_item(self.db, item_id, "season", payload, parent_id=series_item_id)
            dto.update({"IndexNumber": number, "SeriesId": series_item_id, "SeriesName": meta.get("name")})
            result.append(dto)
        return result

    async def _episode_items(self, stored: dict, requested_season: int | None = None) -> list[dict]:
        meta = await series_meta(self.metadata_client, stored)
        series_item_id = stable_id("series", str(meta["id"]))
        season = requested_season if requested_season is not None else to_int(stored["upstream_id"].split(SEASON_SEPARATOR, 1)[1])
        season_id = stable_id("season", f"{meta['id']}{SEASON_SEPARATOR}{season}")
        result = []
        for video in meta.get("videos") or []:
            if not isinstance(video, dict) or to_int(video.get("season"), -1) != season or not video.get("id"):
                continue
            item_id = stable_id("episode", str(video["id"]))
            payload = dict(video) | {"name": video.get("title") or video.get("name") or f"Episode {video.get('episode')}", "season": season, "_parent_id": season_id, "series_id": meta["id"], "series_name": meta.get("name")}
            self.db.put_item(item_id, "episode", str(video["id"]), payload)
            dto = base_item(self.db, item_id, "episode", payload, parent_id=season_id)
            dto.update({"IndexNumber": video.get("episode"), "ParentIndexNumber": season, "SeriesId": series_item_id, "SeasonId": season_id, "SeriesName": meta.get("name")})
            result.append(dto)
        return result

    async def seasons(self, series_id: str) -> web.Response:
        stored = self._stored_series(series_id)
        values = await self._season_items(stored)
        LOG.debug("Seasons: series=%s returned=%s", stored["upstream_id"], [v.get("IndexNumber") for v in values])
        return web.json_response({"Items": values, "TotalRecordCount": len(values), "StartIndex": 0})

    async def episodes(self, series_id: str, request: web.Request) -> web.Response:
        stored = self._stored_series(series_id)
        season = self._requested_season(request)
        values = await self._episode_items(stored, season)
        LOG.debug("Episodes: request_id=%s series=%s season=%d returned=%d", request_id(request), stored["upstream_id"], season, len(values))
        return web.json_response({"Items": values, "TotalRecordCount": len(values), "StartIndex": 0})

    def _requested_season(self, request: web.Request) -> int:
        """Which season the client asked for, however it chose to say it.

        Jellyfin's own parameter is `season`, but clients also send `seasonNumber`
        or only a `seasonId`. Guessing season 1 when none of them is present would
        silently answer a request for season 3 with the wrong episodes.
        """
        for name in ("season", "seasonNumber"):
            value = query_value(request, name)
            if value is not None:
                return to_int(value, 1)
        season_id = query_value(request, "seasonId")
        stored = self.db.get_item(season_id) if season_id else None
        if stored:
            return to_int(stored["upstream_id"].split(SEASON_SEPARATOR, 1)[1], 1)
        return 1

    def _stored_series(self, series_id: str) -> dict:
        stored = self.db.get_item(series_id)
        if not stored or stored["kind"] != "series":
            raise web.HTTPNotFound()
        return stored

    async def image(self, item_id: str, kind: str) -> web.Response:
        stored = self.db.get_item(item_id)
        if not stored:
            raise web.HTTPNotFound()
        if stored["kind"] in {"movie", "series"}:
            meta = await self.metadata_client.meta(stored["kind"], stored["upstream_id"])
        else:
            meta = await series_meta(self.metadata_client, stored)
            if stored["kind"] == "episode":
                meta = dict(meta) | (self.find_video(meta, stored["upstream_id"]) or {})
        url = (meta.get("poster") or meta.get("thumbnail")) if kind == "primary" else meta.get("background")
        if not is_http_url(url):
            LOG.debug("Image missing: item_id=%s kind=%s upstream_id=%s", item_id, kind, stored["upstream_id"])
            raise web.HTTPNotFound()
        target = rewrite_internal_url(url, self.config.manifest_url)
        LOG.debug("Image redirect: item_id=%s kind=%s location=%s", item_id, kind, target)
        raise web.HTTPTemporaryRedirect(location=target)
