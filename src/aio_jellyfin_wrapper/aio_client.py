from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
from collections import OrderedDict
from urllib.parse import quote, urljoin, urlparse

import aiohttp

from .config import Config

LOG = logging.getLogger("aio_jellyfin_wrapper.upstream")

# An AIOStreams manifest URL carries the encrypted configuration — debrid keys
# included — in its path. Logged URLs keep the origin and the resource, which is
# what tells an operator what was asked for, and mask the prefix in between.
MANIFEST_PLACEHOLDER = "<manifest>"
DEBUG_PAYLOAD_LIMIT = 20_000


class AIOError(RuntimeError):
    pass


class AIOClient:
    def __init__(self, config: Config, session: aiohttp.ClientSession, *, manifest_url: str | None = None, user_agent: str = "AIOStreams/1.0", role: str = "streams"):
        self.config = config
        self.session = session
        self.manifest_url = manifest_url or config.manifest_url
        self.user_agent = user_agent
        self.role = role
        parsed = urlparse(self.manifest_url)
        path = parsed.path.rsplit("/", 1)[0] + "/"
        self.base_url = parsed._replace(path=path, params="", query="", fragment="").geturl()
        self._responses: OrderedDict[str, tuple[float, dict]] = OrderedDict()
        self._inflight: dict[str, asyncio.Task[dict]] = {}

    async def _json(self, url: str, resource: str) -> dict:
        now = time.monotonic()
        cached = self._responses.get(url)
        if cached and cached[0] > now:
            self._responses.move_to_end(url)
            self._log_reuse("Upstream RAM reuse", resource, url)
            return copy.deepcopy(cached[1])
        if cached:
            self._responses.pop(url, None)

        task = self._inflight.get(url)
        if task is not None:
            self._log_reuse("Upstream request coalesced", resource, url)
            return copy.deepcopy(await task)

        task = asyncio.create_task(self._fetch_json(url, resource))
        self._inflight[url] = task
        try:
            value = await task
            if self.config.ram_response_ttl > 0:
                self._responses[url] = (time.monotonic() + self.config.ram_response_ttl, copy.deepcopy(value))
                self._responses.move_to_end(url)
                while len(self._responses) > self.config.ram_response_max_entries:
                    self._responses.popitem(last=False)
            return value
        finally:
            if self._inflight.get(url) is task:
                self._inflight.pop(url, None)

    def _safe_url(self, url: str) -> str:
        """A loggable form of an upstream URL: origin and resource, no configuration."""
        if not url.startswith(self.base_url):
            return url
        origin = self.base_url[:len(self.base_url) - len(urlparse(self.base_url).path)]
        return f"{origin}/{MANIFEST_PLACEHOLDER}/{url[len(self.base_url):]}"

    def _log_reuse(self, event: str, resource: str, url: str) -> None:
        """The same line at both levels; DEBUG also says which URL was reused."""
        if LOG.isEnabledFor(logging.DEBUG):
            LOG.debug("%s: role=%s resource=%s url=%s", event, self.role, resource, self._safe_url(url))
        else:
            LOG.info("%s: role=%s resource=%s", event, self.role, resource)

    async def _fetch_json(self, url: str, resource: str) -> dict:
        started = time.monotonic()
        LOG.debug("Upstream request: role=%s resource=%s url=%s user_agent=%s", self.role, resource, self._safe_url(url), self.user_agent)
        try:
            async with self.session.get(url, headers={"User-Agent": self.user_agent}) as response:
                if response.status != 200:
                    LOG.warning("Upstream response: role=%s resource=%s status=%s elapsed_ms=%d", self.role, resource, response.status, (time.monotonic() - started) * 1000)
                    if LOG.isEnabledFor(logging.DEBUG):
                        LOG.debug("Upstream response: role=%s resource=%s url=%s status=%s body=%s", self.role, resource, self._safe_url(url), response.status, self._excerpt(await response.text()))
                    raise AIOError(f"Upstream provider returned HTTP {response.status}")
                value = await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as exc:
            LOG.warning("Upstream failure: role=%s resource=%s error=%s elapsed_ms=%d", self.role, resource, type(exc).__name__, (time.monotonic() - started) * 1000)
            LOG.debug("Upstream failure: role=%s resource=%s url=%s error=%r", self.role, resource, self._safe_url(url), exc)
            raise AIOError("Upstream provider request failed") from exc
        if not isinstance(value, dict):
            raise AIOError("Upstream provider returned an invalid JSON object")
        LOG.info("Upstream response: role=%s resource=%s status=200 elapsed_ms=%d", self.role, resource, (time.monotonic() - started) * 1000)
        if LOG.isEnabledFor(logging.DEBUG):
            LOG.debug("Upstream payload: role=%s resource=%s url=%s body=%s", self.role, resource, self._safe_url(url), self._excerpt(json.dumps(value, ensure_ascii=False)))
        return value

    @staticmethod
    def _excerpt(text: str) -> str:
        if len(text) <= DEBUG_PAYLOAD_LIMIT:
            return text
        return f"{text[:DEBUG_PAYLOAD_LIMIT]}… <truncated, {len(text)} chars total>"

    async def manifest(self) -> dict:
        value = await self._json(self.manifest_url, "manifest")
        LOG.info("Manifest capabilities: role=%s catalogs=%d resources=%d", self.role, len(value.get("catalogs") or []), len(value.get("resources") or []))
        return value

    async def search(self, term: str, kinds: tuple[str, ...] = ("movie", "series")) -> list[dict]:
        manifest = await self.manifest()
        catalogs = manifest.get("catalogs") or []
        calls = []
        for kind in kinds:
            catalog = next((c for c in catalogs if c.get("type") == kind and self._supports_search(c)), None)
            if not catalog:
                continue
            encoded = quote(term, safe="")
            url = urljoin(self.base_url, f"catalog/{quote(kind, safe='')}/{quote(str(catalog['id']), safe='')}/search={encoded}.json")
            calls.append((kind, self._json(url, f"catalog:{kind}:search")))
        if not calls:
            # Both the stream and the metadata manifest run through this client, so name
            # the variable the operator actually has to fix.
            source = "AIOSTREAMS_MANIFEST_URL" if self.role == "streams" else "METADATA_MANIFEST_URL"
            raise AIOError(f"The manifest configured in {source} has no searchable movie or series catalog")
        responses = await asyncio.gather(*(call for _, call in calls))
        result = []
        for (kind, _), response in zip(calls, responses):
            for meta in response.get("metas") or []:
                if isinstance(meta, dict) and meta.get("id"):
                    entry = dict(meta)
                    entry.setdefault("type", kind)
                    result.append(entry)
        LOG.info("Search conversion: role=%s kinds=%s results=%d", self.role, ",".join(kinds), len(result))
        LOG.debug("Search conversion: role=%s term=%r ids=%s", self.role, term, [entry.get("id") for entry in result])
        return result

    @staticmethod
    def _supports_search(catalog: dict) -> bool:
        extra = catalog.get("extra") or []
        return any((isinstance(e, dict) and e.get("name") == "search") or e == "search" for e in extra)

    async def meta(self, kind: str, upstream_id: str) -> dict:
        url = urljoin(self.base_url, f"meta/{quote(kind, safe='')}/{quote(upstream_id, safe='')}.json")
        response = await self._json(url, f"meta:{kind}")
        meta = response.get("meta")
        if not isinstance(meta, dict):
            raise AIOError(f"Upstream {self.role} response has no meta object")
        return meta

    async def streams(self, kind: str, upstream_id: str) -> list[dict]:
        url = urljoin(self.base_url, f"stream/{quote(kind, safe='')}/{quote(upstream_id, safe='')}.json")
        response = await self._json(url, f"stream:{kind}")
        raw = [x for x in (response.get("streams") or []) if isinstance(x, dict)]
        result = [
            x for x in raw
            if not (x.get("streamData") or {}).get("error")
            and str((x.get("streamData") or {}).get("type") or "").casefold() not in {"error", "statistic"}
        ]
        LOG.info("Stream filtering: raw=%d usable=%d informational=%d", len(raw), len(result), len(raw) - len(result))
        LOG.debug("Stream filtering: url=%s dropped=%s", self._safe_url(url), [(x.get("streamData") or {}).get("type") or x.get("name") for x in raw if x not in result])
        return result

    async def subtitles(self, kind: str, upstream_id: str) -> list[dict]:
        url = urljoin(self.base_url, f"subtitles/{quote(kind, safe='')}/{quote(upstream_id, safe='')}.json")
        try:
            response = await self._json(url, f"subtitles:{kind}")
        except AIOError:
            return []
        raw = [x for x in (response.get("subtitles") or []) if isinstance(x, dict)]
        result = [
            x for x in raw
            if not str(x.get("id") or "").casefold().startswith(("error.", "aiostreamserror"))
            and not str(x.get("lang") or x.get("language") or "").startswith("[❌]")
        ]
        LOG.info("Subtitle filtering: raw=%d usable=%d informational=%d", len(raw), len(result), len(raw) - len(result))
        LOG.debug("Subtitle filtering: url=%s usable=%s", self._safe_url(url), [self._safe_url(str(x.get("url") or x.get("externalUrl") or "")) for x in result])
        return result
