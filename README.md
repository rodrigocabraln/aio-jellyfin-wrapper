# AIO Jellyfin Wrapper

A lightweight wrapper that presents AIOStreams to a Jellyfin client as a server speaking the
subset of Jellyfin 10.11.8 that the client actually needs. It handles authentication, search,
metadata, source selection and playback handoff — and never touches a byte of video.

> **This is a personal project.** It scratches one specific itch on one specific setup, it
> comes with no support and no warranty, and it is published only because someone else might
> find it useful. If it does not fit your setup, fork it or move on — please do not open
> issues asking for it to become something else.
>
> **Written with AI assistance.** The implementation and this documentation were produced
> with heavy use of AI tooling, reviewed against the Remux, AIOStreams and Jellyfin API
> sources. Read the code before trusting it with anything you care about.

## Quick start

You need Docker, and an AIOStreams instance whose private manifest URL you can copy.

```sh
cp .env.example .env
mkdir -p data
id -u && id -g
```

Edit `.env` and set four things:

- `AIOSTREAMS_MANIFEST_URL` — your full private AIOStreams manifest URL;
- `JELLYFIN_USERNAME` and `JELLYFIN_PASSWORD` — the single account the wrapper will accept;
- `PUID` / `PGID` — the values `id -u` and `id -g` just printed, so the container writes
  `./data` as your host user.

On a LAN you can leave everything else alone: `PUBLIC_BASE_URL` empty and `TRUST_PROXY=false`
are the right defaults, and metadata falls back to Cinemeta with no setup.

```sh
docker compose up -d --build
docker compose logs -f aio-jellyfin-wrapper
```

Then add the wrapper in your Jellyfin client as a server — `http://<host>:8098`, for example
`http://192.168.1.10:8098` — with the credentials you just set. Search for a title, open it,
and press play.

Two things worth knowing before you dig further: catalog browsing is not implemented, so the
library view is empty on purpose and titles are reached through search
([Scope](#scope)); and if titles open but no sources ever appear, the metadata provider is
emitting IDs your AIOStreams addons cannot resolve
([Choosing a metadata provider](#choosing-a-metadata-provider)).

## Why this exists

Remux already exposes AIOStreams to Jellyfin clients, but it is a full media server and far
heavier than this use case needs. Running `Jellyfin client → Remux → AIOStreams` surfaced a
handful of concrete problems, and this project targets exactly those:

- `Size` was dropped when `ffprobe` data was unavailable, which made external players refuse
  a source with "Server didn't report the size of the file";
- duration and bitrate went missing even though AIOStreams knew them or they could be derived;
- cached status, debrid service, addon, indexer, quality and filename were lost on the way
  through;
- hash-based deduplication removed results that came from different debrid providers;
- a full media-processing stack sat in the path of a task that only needs a URL handoff.

So the goals here are: keep `Size` even without probe data, publish duration and bitrate
whenever AIOStreams allows it, preserve every detail AIOStreams provides, keep its exact
ordering, never deduplicate, and never transcode, probe, download or proxy video.

## Scope

Search → title detail → source selection → playback handoff. That is the whole product.

Catalog browsing is **not implemented** and is not currently planned: the library view is
intentionally empty, and titles are reached through search. Everything under
[Deliberate limitations](#deliberate-limitations) is a decision, not a backlog.

## Core contract: the wrapper never touches video

The wrapper is forbidden from:

- downloading or reading the video body;
- proxying or retransmitting its bytes;
- running `ffmpeg`, `ffprobe`, or any media analyzer;
- transcoding, remuxing, or converting containers;
- downloading torrents, NZBs, or P2P content;
- probing a URL with `GET`, `HEAD`, or range requests;
- storing signed playback URLs in SQLite or writing them to logs.

Only sources that already carry a final `http://` or `https://` URL are accepted. An
`infoHash`, magnet, `ytId`, or any other descriptor without a playable HTTP(S) URL is
discarded.

### Why there is a `302`

`PlaybackInfo` publishes a wrapper-owned virtual path in `MediaSources[].Path`, whose filename
starts with the compact source summary and ends with the original AIOStreams filename. The
client uses that path to present the source, and comes back to the wrapper on play.

The wrapper resolves the `mediaSourceId` against the item's current AIOStreams source list and
answers:

```http
HTTP/1.1 302 Found
Location: https://provider.example/path/video.mkv?signature=...
```

The client follows `Location` and connects directly to the provider. The wrapper never opens
the URL and never sees a single video byte. The `302` is the URL-handoff mechanism the client
was empirically found to require; it is not a proxy.

`TranscodingUrl` is not used to carry the absolute URL: the client interprets it as a path
relative to the server and would produce `/https://...`. It stays `null`.

When the client opens Infuse as an external player, it encodes the whole Jellyfin URL as a
parameter of the `infuse://` scheme. Infuse can hand back the `?` and `&` separators
percent-encoded inside the HTTP path. The wrapper recognises that representation, recovers
`api_key` and `mediaSourceId`, and normalises it before authenticating and selecting the
source. Those values never reach the logs.

## Request flow

```text
Jellyfin client ──Jellyfin API──> Wrapper ──Stremio API──> AIOStreams
        │
        └──────────── HTTP(S) video ──────────> provider / debrid
```

The wrapper lives entirely in the control plane: authentication, search, metadata, source
selection, playback state, and URL handoff. It is never in the video data path.

1. The client authenticates against the simulated Jellyfin API.
2. A search arrives at `/Search/Hints` or `/Items?SearchTerm=...`.
3. The wrapper queries the search catalog of the metadata manifest.
4. Opening a result fetches `/meta/{type}/{id}.json` and builds series, seasons and episodes
   locally.
5. On play, the wrapper queries AIOStreams for `/stream/{type}/{id}.json` and
   `/subtitles/{type}/{id}.json`.
6. Every HTTP(S) result becomes its own `MediaSourceInfo`, preserving order and duplicates.
7. The client picks a source and requests `/Videos/{itemId}/stream[.ext]?mediaSourceId=...`.
8. The wrapper answers `302` with that source's exact URL.
9. The client plays directly from AIOStreams, the debrid, or the final provider.

## Source conversion

Every playable source is published with:

- `Path`: the wrapper's virtual HTTP(S) path carrying the `mediaSourceId` and a descriptive
  filename;
- `Protocol: "Http"` and `IsRemote: true`;
- `SupportsDirectPlay: true`;
- `SupportsDirectStream: false`;
- `SupportsTranscoding: false`;
- `SupportsProbing: false`;
- `TranscodingUrl: null`;
- `RequiredHttpHeaders`: `behaviorHints.proxyHeaders.request`, when present;
- `Size`: `streamData.size`, falling back to `behaviorHints.videoSize`;
- `RunTimeTicks`: `streamData.duration` converted from milliseconds to ticks, falling back to
  the movie or episode runtime;
- `Bitrate`: the explicit value when available, otherwise `size × 8 × 1000 / duration_ms`;
- `Container`: `parsedFile.container`, `parsedFile.extension`, the filename extension, or the
  URL extension;
- `MediaStreams`: only tracks actually known from `mediaInfo`, plus external subtitles. No
  codecs are invented.

The real final URL is preserved byte for byte — parameters and signatures included — inside
the validated descriptor, and is handed over only as the `302` `Location`. The one rewrite
allowed happens when the hostname is literally `aiostreams`, the internal Docker name. In that
case the scheme, host and port are replaced with the manifest origin, keeping path, query and
fragment intact.

### Identity, ordering and duplicates

- `MediaSources` order is exactly the order received from AIOStreams.
- Nothing is deduplicated — not by hash, URL, filename, addon, or provider.
- `streamData.id` provides stable identity when available.
- Otherwise the ID derives from URL, service, addon and position. The position guarantees that
  two equivalent results stay separately selectable.
- The `mediaSourceId` received at `/Videos/.../stream` must match a valid source of that item.
  An arbitrary client-supplied URL is never accepted.

### Presentation

Each source is summarised as a single compact line, for example:

```text
⚡ Real-Debrid · 4K REMUX DV · 54.2 Mbps · Comet - TorrentGalaxy · Movie.Release.mkv
```

The leading icon reports availability:

- `⚡` — confirmed cached on the debrid service.
- `⏳` — debrid result explicitly not cached.
- `🌐` — no debrid involved. AIOStreams omits `streamData.service` entirely for these (direct
  links such as WebStreamr, usenet, live), so there is no cache state to report. The label
  that follows comes from `streamData.type`: `Direct`, `Usenet`, `Live`, `YouTube`,
  `External`, `Archive`.

Resolution, quality, HDR/DV, encode, audio, channels, languages, addon and indexer are
included when known. Seeders and age are shown only when applicable.

The client does not render `MediaSourceInfo.Name` in its source picker — it builds the row from
the source's filename and appends the size itself. Which field it reads is not known, so every
candidate the wrapper controls carries the same string: the last segment of the virtual
`Path`, `Remux.ProviderInfo.filename`, and the `.name` / `.description` pair. Only
`Remux.ProviderInfo.descriptor.Http.url` is left alone, because it holds the real URL.

Size is deliberately absent from that string, since the client already appends
`MediaSourceInfo.Size` to the row. The descriptive prefix is bounded and drops whole
components rather than cutting mid-word, so the original AIOStreams filename always closes
the string.

The client does read the `Remux.ProviderInfo` extension: publishing it made per-debrid-provider
filter chips appear in its picker. The block is metadata only and enables no proxying,
probing, or processing. `/System/Info` and `/System/Info/Public` also advertise
`RemuxVersion` as a compatibility marker so the client activates that reader. The server is still
this wrapper; the marker enables no endpoint and no data plane.

## Subtitles

Inline source subtitles and the AIOStreams subtitle resource are merged.

- Only entries with an identical URL and language are deduplicated.
- Informational and error entries are dropped.
- They are published as external `MediaStream` entries with a direct URL.
- SRT, VTT, ASS and SSA are detected by extension or MIME type.
- The wrapper never downloads, converts, stores, or serves subtitles.

## Simulated Jellyfin API

This is not a full Jellyfin server. It implements only what the client currently asks for:

- public info, ping, and single-user authentication;
- current user, views, and session capabilities;
- item search and lookup;
- movie, series, season and episode detail;
- seasons and episodes;
- `GET` and `POST /Items/{id}/PlaybackInfo`;
- `/Videos/{id}/stream` and `/Videos/{id}/stream.{container}` as the `302` handoff;
- images by redirect to poster or backdrop;
- `playing`, `progress` and `stopped` events;
- watched, favorites and resume.

Routes are case-insensitive and accept the optional `/emby` prefix. Unimplemented endpoints
return `404` and are logged without query strings or sensitive data.

## State and caching

SQLite under `DATA_DIR` stores only:

- stable server and user identity;
- references between Jellyfin IDs and upstream IDs;
- authentication token hashes;
- progress, watched state and favorites.

It stores no AIOStreams responses, no full metadata, and no playback URLs.

Upstream responses may be reused briefly in RAM, and concurrent requests for the same URL are
coalesced into a single call. That cache is bounded, expires, and disappears on restart.

## Configuration

Required:

- `AIOSTREAMS_MANIFEST_URL` — the full private manifest URL used for streams and subtitles.
- `JELLYFIN_USERNAME` — the only user the simulated API accepts.
- `JELLYFIN_PASSWORD` — that user's password.

Optional:

| Variable | Default | Purpose |
|---|---:|---|
| `METADATA_MANIFEST_URL` | Cinemeta | Stremio manifest used for search, metadata and artwork. |
| `PUBLIC_BASE_URL` | empty | Public origin advertised to the client. |
| `TRUST_PROXY` | `false` | Trust `X-Forwarded-Proto` and `X-Forwarded-Host`. |
| `PORT` | `8098` | Wrapper HTTP port. |
| `DATA_DIR` | `/data` | SQLite directory. |
| `LOG_LEVEL` | `INFO` | `DEBUG` traces every request and URL; see [Logging](#logging). |
| `RAM_RESPONSE_TTL` | `60` | Seconds an upstream response may be reused in RAM; `0` disables reuse. |
| `RAM_RESPONSE_MAX_ENTRIES` | `256` | Maximum RAM-held responses per upstream client. |

### Choosing a metadata provider

The client renders the library this wrapper serves, so a metadata provider is required: search
results, title detail, seasons, episodes and artwork all come from it. It is kept separate
from the AIOStreams manifest because a configuration dedicated to sources may publish no
catalogs at all.

[AIOMetadata](https://github.com/cedya77/aiometadata) is the recommended provider. It
aggregates TMDB, TVDB, IMDb, MAL and AniList behind a single Stremio manifest with ID mapping
between them, which covers anime and other catalogs Cinemeta handles poorly. It is
self-hostable (`ghcr.io/cedya77/aiometadata`) but needs API keys and a Redis instance.

Cinemeta is the default precisely because it needs none of that. Point
`METADATA_MANIFEST_URL` at your own AIOMetadata instance when you want better coverage.

Whichever you use, it must expose `movie` or `series` catalogs with the `search` extra and a
`meta` handler. **It must also emit IDs that your AIOStreams addons can resolve.** The wrapper
forwards the catalog's `meta.id` verbatim to AIOStreams as `/stream/{type}/{id}.json`, so
IMDb-style IDs (`tt0133093`, `tt0903747:1:1`) are the safe choice — that is why Cinemeta works
out of the box. If a provider is configured to emit TMDB or TVDB IDs instead, titles will open
but no sources will be found.

## Running it

[Quick start](#quick-start) covers first-time setup. This section is what comes after.

SQLite, identity, tokens and playback state persist in `./data` at the project root. The
container sees the same directory as `/data`; rebuilding or recreating the container does not
erase it. Do not delete `./data` if you want to keep users, sessions, watched state, favorites
and progress — to back it up consistently, stop the service first and copy the whole
directory.

Behind an HTTPS reverse proxy, set `PUBLIC_BASE_URL` to the exact external origin. Enable
`TRUST_PROXY=true` only when the wrapper accepts traffic exclusively from that proxy.

Status and logs:

```sh
docker compose ps
docker compose logs -f aio-jellyfin-wrapper
```

After changing code or configuration:

```sh
docker compose up -d --build --force-recreate
docker compose logs --tail=100 aio-jellyfin-wrapper
```

Stop or remove only the container, keeping `./data`:

```sh
docker compose stop
docker compose down
```

A successful playback produces log lines like:

```text
Playback conversion: ... media_sources=...
Playback URL handoff: ... status=302
HTTP request: ... path=/Videos/.../<display> ... status=302
```

After the `302`, the wrapper must log no video traffic. The client should connect to the
provider hostname given in `Location`.

## Development and tests

Requires Python 3.13 or newer:

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/pytest -q
```

The suite can also run in a throwaway container:

```sh
docker compose build
docker run --rm --user root \
  -v "$PWD:/workspace" -w /workspace \
  aio-jellyfin-wrapper-aio-jellyfin-wrapper:latest \
  sh -c "pip install --no-cache-dir -e '.[test]' && pytest -q"
```

Regressions cover:

- search → detail → season → episode → sources → playback;
- size without `mediaInfo` or probe data;
- duration and bitrate in Jellyfin units;
- source ordering and duplicates;
- cache state, provider, addon and indexer in the label;
- exclusion of P2P entries without a URL, and of informational entries;
- byte-exact preservation of the signed URL;
- selection by `mediaSourceId` and the `302` response;
- Infuse external playback with the percent-encoded query string inside the path;
- redaction of the release name from request logs;
- a misconfigured manifest naming the right environment variable;
- zero wrapper requests to the video file;
- authentication, identity persistence, progress, watched state and favorites.

## Deliberate limitations

- URLs needing `RequiredHttpHeaders` depend on the client or the player honouring those headers
  after the `302`; there is no proxy fallback.
- There is no transcoding fallback for formats the device cannot play.
- P2P sources without a final HTTP(S) URL are not supported.
- No multi-user, no Trakt, no imported libraries, no catalog browsing.
- Compatibility grows only when the client asks for an endpoint that can be implemented without
  breaking the zero-video-processing contract.

## Logging

Every request gets a `request_id`, returned to the client in `X-Request-Id` and repeated on
every line the request produces, so one playback can be followed end to end.

`LOG_LEVEL` picks between two very different contracts.

### `INFO` — the default, safe to share

Method, path without its query string, parameter names, status, latency and counts. The virtual
playback filename names the title being watched, so it is collapsed to `/Videos/{itemId}/<display>`
before the line is written. At this level a log never contains search terms, query string values,
private manifest URLs, authorization headers, or signed playback and subtitle URLs.

### `DEBUG` — everything, and therefore secret

`LOG_LEVEL=DEBUG` traces the whole chain: the request exactly as it arrived (full path, every
query value, all headers, the body), the upstream calls with their URLs and JSON payloads, every
source that was offered with its display name and provider URL, and the exact `Location` handed
back on the `302`.

Three things stay out of it, because none of them help while debugging:

- the password, replaced with `<redacted>`;
- tokens, printed as `sha256:<12 hex>/len=N` — enough to tell whether the client is sending the
  token the wrapper issued;
- the manifest path, which is where AIOStreams keeps your encrypted configuration and therefore
  your debrid keys. Upstream URLs are logged as `https://host/<manifest>/stream/movie/tt0133093.json`,
  so the origin and the resource are still readable.

A debug log is still sensitive: it contains the provider URLs handed to the player, and if your
AIOStreams proxies playback those URLs embed the configuration too. **Read one before pasting it
into an issue or a chat.**

Turn it on for a single reproduction, then put it back to `INFO`:

```sh
LOG_LEVEL=DEBUG docker compose up -d
docker compose logs -f aio-jellyfin-wrapper
```

## License

MIT. See [LICENSE](LICENSE).
