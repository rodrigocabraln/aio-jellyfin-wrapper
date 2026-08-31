"""Jellyfin `BaseItemDto` construction from Stremio metadata objects."""

from __future__ import annotations

import re

from .db import Database
from .ids import stable_id
from .streams import TICKS_PER_MS
from .urls import is_http_url

VIEW_ID = stable_id("view", "AIOStreams")

JELLYFIN_TYPES = {"movie": "Movie", "series": "Series", "season": "Season", "episode": "Episode", "view": "CollectionFolder"}


def runtime_ticks(meta: dict) -> int | None:
    runtime = meta.get("runtime")
    if isinstance(runtime, (int, float)) and runtime > 0:
        return int(runtime * 60 * 1000 * TICKS_PER_MS)
    if isinstance(runtime, str):
        hours = re.search(r"(\d+(?:\.\d+)?)\s*h", runtime, re.IGNORECASE)
        minute_part = re.search(r"(\d+(?:\.\d+)?)\s*m", runtime, re.IGNORECASE)
        if hours:
            minutes = float(hours.group(1)) * 60 + (float(minute_part.group(1)) if minute_part else 0)
            return int(minutes * 60 * 1000 * TICKS_PER_MS)
        match = re.search(r"(\d+(?:\.\d+)?)", runtime)
        if match:
            return int(float(match.group(1)) * 60 * 1000 * TICKS_PER_MS)
    return None


def year(meta: dict) -> int | None:
    for key in ("releaseInfo", "released", "year"):
        match = re.search(r"\b(19|20)\d{2}\b", str(meta.get(key) or ""))
        if match:
            return int(match.group())
    return None


def image_tags(meta: dict) -> dict:
    result = {}
    primary = meta.get("poster") or meta.get("thumbnail")
    if is_http_url(primary):
        result["Primary"] = stable_id("image", primary)[:8]
    if is_http_url(meta.get("background")):
        result["Backdrop"] = stable_id("image", meta["background"])[:8]
    return result


def _provider_ids(meta: dict, kind: str, upstream_id: str) -> dict:
    imdb = meta.get("imdb_id") or meta.get("imdbId")
    candidate = meta.get("id") or upstream_id
    if not imdb and re.fullmatch(r"tt\d+", str(candidate)):
        imdb = candidate
    if not imdb and kind in {"season", "episode"}:
        series_id = meta.get("series_id")
        if re.fullmatch(r"tt\d+", str(series_id or "")):
            imdb = series_id
    result = {
        "Imdb": str(imdb) if imdb else None,
        "Tmdb": str(meta.get("moviedb_id") or meta.get("tmdb_id") or meta.get("tmdbId") or "") or None,
        "Tvdb": str(meta.get("tvdb_id") or meta.get("tvdbId") or "") or None,
    }
    return {k: v for k, v in result.items() if v}


def _genres(meta: dict) -> list[str]:
    value = meta.get("genres") or meta.get("genre") or []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, list):
        return [str(part) for part in value if part]
    return []


def _user_data(db: Database, item_id: str) -> dict:
    state = db.state(item_id)
    state.update({"Key": item_id, "PlayedPercentage": None, "UnplayedItemCount": None, "Likes": None})
    return state


def base_item(db: Database, item_id: str, kind: str, meta: dict, *, parent_id: str | None = None) -> dict:
    tags = image_tags(meta)
    item = {
        "Name": meta.get("name") or meta.get("title") or "Untitled", "SortName": meta.get("name") or meta.get("title") or "Untitled",
        "ServerId": db.identity("server_id"), "Id": item_id, "Etag": item_id,
        "Type": JELLYFIN_TYPES[kind], "MediaType": "Video" if kind in {"movie", "episode"} else "Other",
        "IsFolder": kind in {"series", "season", "view"}, "Overview": meta.get("description") or meta.get("overview"),
        "ProductionYear": year(meta), "RunTimeTicks": runtime_ticks(meta), "ImageTags": tags,
        "BackdropImageTags": [tags["Backdrop"]] if "Backdrop" in tags else [],
        "ParentId": parent_id, "UserData": _user_data(db, item_id), "LocationType": "FileSystem",
        "ProviderIds": _provider_ids(meta, kind, meta.get("id") or ""),
        "Genres": _genres(meta),
        "CommunityRating": float(meta["imdbRating"]) if str(meta.get("imdbRating") or "").replace(".", "", 1).isdigit() else None,
        "PremiereDate": meta.get("released"), "Status": meta.get("status"),
        "IsMovie": True if kind == "movie" else None, "IsSeries": True if kind == "series" else None,
        "PrimaryImageAspectRatio": 2 / 3 if tags.get("Primary") else None,
        "PlayAccess": "Full", "CanDelete": False, "CanDownload": False, "LockData": False,
        "SupportsSync": False, "EnableMediaSourceDisplay": True,
    }
    return {k: v for k, v in item.items() if v is not None}
