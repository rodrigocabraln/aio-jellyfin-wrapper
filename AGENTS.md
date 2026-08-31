# AGENTS.md

## Project purpose

This repository is a narrow compatibility wrapper for the validated flow:

```text
Jellyfin client -> Jellyfin-compatible wrapper -> AIOStreams
Jellyfin client -> selected HTTP(S) video provider
```

The wrapper simulates only the Jellyfin 10.11.8 API surface the client needs. It is not a media server and must never enter the video data path.

Read `README.md` before changing playback, stream conversion, source ordering, or metadata presentation.

## Non-negotiable video boundary

Never add code that:

- reads, buffers, downloads, caches, proxies, or retransmits video bytes;
- sends `GET`, `HEAD`, or range requests to a selected video URL;
- invokes `ffmpeg`, `ffprobe`, MediaInfo, or another media analyzer;
- transcodes, remuxes, changes containers, or extracts tracks;
- downloads torrents, magnets, NZBs, or P2P content;
- persists signed playback URLs or logs them;
- adds a byte-serving fallback when a player ignores `RequiredHttpHeaders`.

Only final `http` and `https` stream URLs are playable. Reject descriptors that have no final HTTP(S) URL.

## Playback handoff invariant

The working client behavior is empirical and intentional:

1. `PlaybackInfo` includes a wrapper-owned virtual URL in `MediaSources[].Path`; its filename prefixes the compact source metadata and ends with AIO's original filename.
2. Sources advertise direct play and explicitly disable direct stream, transcoding, and probing.
3. The client requests either that virtual path or `/Videos/{itemId}/stream[.container]` with `mediaSourceId`.
4. The wrapper resolves that ID against the item's current AIOStreams response.
5. The wrapper returns `302 Found` with the exact selected URL in `Location`.
6. The client follows the URL and connects directly to the provider.

Do not replace the `302` with `307` without a validated client requirement. Do not put an absolute upstream URL in `TranscodingUrl`: the client prepends the wrapper origin and turns it into `/https://...`.

When the client opens Infuse, the nested Jellyfin URL may arrive with `%3F` and `%26` decoded into a literal query string inside `request.path`, while `request.query` is empty. Preserve `_path_and_embedded_query`, use the normalized path for routing, and accept authentication/source-selection values from both representations. Never log the embedded values; log only the sanitized path and parameter names.

The `/Videos/.../stream` handler may query AIOStreams JSON to resolve a source. It must never contact the resulting video URL. A client-provided URL is never a valid redirect target; the target must come from the validated AIOStreams response and match `mediaSourceId`.

Virtual display filenames are presentation only. Sanitize them into one path
segment, bound the generated prefix, retain the original AIO filename at the end,
and never derive a redirect target from their text. The exact signed upstream URL
must remain in the validated provider descriptor and in the final `302 Location`.

## Source conversion invariants

- Preserve AIOStreams order exactly.
- Never deduplicate by hash, URL, filename, addon, indexer, or debrid provider.
- Preserve query strings and signed URL components exactly.
- Rewrite only URLs whose hostname is literally `aiostreams`; replace scheme, host, and port with the manifest origin while preserving path, query, and fragment.
- Prefer `streamData.size`, then `behaviorHints.videoSize`.
- Treat `streamData.duration` as milliseconds and convert with 10,000 Jellyfin ticks per millisecond.
- Compute bitrate from stream duration only: `size * 8 * 1000 / duration_ms`. Do not use title runtime for bitrate.
- Use title runtime only as `RunTimeTicks` fallback.
- Publish only known media track facts. Do not invent codecs, channels, profiles, or track layouts.
- Preserve `RequiredHttpHeaders` from `behaviorHints.proxyHeaders.request`.
- Filter AIOStreams `error` and `statistic` entries even if they carry an `externalUrl`.

Source IDs must remain stable. Prefer `streamData.id`; otherwise include URL, provider, addon, and position so equivalent entries at different positions remain distinct.

The client does not render `MediaSourceInfo.Name` in its source picker. It builds the row from
the source's filename and appends the size itself. The field it reads is not known, so every
candidate the wrapper controls carries the same display string: the last segment of the
virtual `Path`, `Remux.ProviderInfo.filename`, and the `.name` / `.description` pair. Only
`Remux.ProviderInfo.descriptor.Http.url` is exempt, because it holds the real URL.

Keep those in sync when changing presentation, and keep size out of the display string —
the client already appends `MediaSourceInfo.Size` to the row. Bound the descriptive prefix and
drop whole components rather than cutting mid-word, so the original AIOStreams filename
always closes the string.

The client reads the `Remux.ProviderInfo` extension: publishing it made per-debrid-provider
filter chips appear in its picker. That is the extent of the verified behavior — the
Remux repository never mentions the client. The extension must never be used to adopt Remux's
probing, proxying, remuxing, or byte-serving behavior.

Keep `RemuxVersion` in public and authenticated system information. It is a compatibility
marker for the metadata extension, not permission to implement or advertise Remux's
media-processing data plane.

## Remux problems this project addresses

Changes must not regress the reasons this wrapper exists:

- missing `Size` when probe data is absent;
- missing duration and bitrate despite AIOStreams data;
- loss of cached status, provider, addon, indexer, filename, and quality details;
- hash-based deduplication that removes results from different providers;
- a heavyweight media-processing path for a task that only needs URL handoff.

## State and secrets

SQLite is limited to server/user identity, item references, hashed auth tokens, progress, watched state, and favorites. Keep upstream JSON and playback URLs out of SQLite.

Logging has two levels with opposite contracts, and both must be kept working.

`INFO` is the shareable level: method, path without query values, query key names, status,
latency, resource role, and counts. At `INFO` never log search terms, credentials, tokens,
private manifest URLs, request headers, subtitle URLs, or playback URLs. The virtual playback
filename names the title being watched, so `loggable_path` collapses it to
`/Videos/{itemId}/<display>`. Any new `INFO` line that handles a request path must go through
that helper.

`DEBUG` is the diagnostic level and is deliberately complete: the raw request path with its
query values, headers and body, upstream URLs and JSON payloads, every offered source with its
display name and provider URL, and the exact `302` target. Add `LOG.debug` detail freely to new
code paths; a request that cannot be followed from arrival to redirect at `DEBUG` is a gap.

Three exceptions survive at `DEBUG`: passwords are replaced with `<redacted>` by `debug_body`,
tokens go through `token_fingerprint`, and upstream URLs go through `AIOClient._safe_url`, which
masks the manifest path holding the AIOStreams configuration. Keep all three — a fingerprint
still answers "is the client sending the token we issued", and a masked URL still shows the
origin and the resource, which is what makes an upstream call debuggable.

Never let a `DEBUG`-only value leak into an `INFO` line. When both levels want the same event,
either emit distinct summary and detail lines, or branch on `LOG.isEnabledFor(logging.DEBUG)`
as `AIOClient._log_reuse` does.

## Repository map

Every module below lives in `src/aio_jellyfin_wrapper/`.

Routing and request handling:

- `app.py`: the route table, the authentication gate, and request logging.
- `web_utils.py`: request path/query parsing, log redaction, and the public base URL.
- `system.py`: tokens, the single user, sessions, and `/System/Info`.
- `library.py`: search, item details, seasons, episodes, and images.
- `playback.py`: `PlaybackInfo` and the `302` handoff.
- `items.py`: Jellyfin `BaseItemDto` construction from Stremio metadata.

Upstream data and conversion:

- `aio_client.py`: Stremio/AIOStreams JSON requests and bounded in-memory reuse.
- `streams.py`: size, duration, bitrate, filename, and container read from a stream entry.
- `presentation.py`: every string the client shows in its source picker.
- `subtitles.py`: external subtitle normalization.
- `sources.py`: `MediaSourceInfo` assembly, including `Remux.ProviderInfo`.
- `urls.py`: HTTP(S) validation and internal-host rewriting.

Supporting:

- `db.py`: persistent identity, token hashes, item references, and user state.
- `config.py`: environment-backed configuration.
- `ids.py`: stable item and source identifiers.

`tests/` holds the unit and end-to-end regressions.

Behavioral references live outside this repository and may not be present in a fresh clone.
When they are checked out alongside it, treat them as read-only unless a user explicitly
requests changes there: `remux-main` (Remux, the other Jellyfin-compatible server the client
talks to), `AIOStreams-main` (upstream schemas and stream semantics), and a Jellyfin 10.11.8 API
reference.

## Implementation practices

- Keep the API case-insensitive and compatible with optional `/emby` prefixes.
- Add only the smallest Jellyfin endpoint or fields proven necessary by client logs.
- Preserve user changes and do not edit the reference projects for wrapper tasks.
- Keep Python compatible with 3.13 and use `aiohttp`; do not introduce a media stack.
- Keep conversion pure and free of `aiohttp`; route orchestration belongs in the handler modules.
- Maintain bounded memory behavior when adding caches.
- Treat malformed or unexpected upstream data as untrusted input.

## Required verification

Run the full test suite after code changes:

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/pytest -q
```

Docker validation is acceptable when local dependencies are unavailable:

```sh
docker compose build
docker run --rm --user root \
  -v "$PWD:/workspace" -w /workspace \
  aio-jellyfin-wrapper-aio-jellyfin-wrapper:latest \
  sh -c "pip install --no-cache-dir -e '.[test]' && pytest -q"
```

Playback changes require regression coverage proving all of the following:

- the selected `mediaSourceId` maps to the intended upstream URL;
- the handoff response is `302` with an exact `Location` value;
- Infuse's percent-encoded nested query authenticates and selects the intended source;
- URLs cannot be supplied arbitrarily by the client;
- duplicate sources remain distinct and ordered;
- no wrapper request reaches the simulated video endpoint;
- `/Items/{id}/File` and `/Items/{id}/Download` do not become byte-serving endpoints;
- at `DEBUG` the log follows the request from arrival to the `302` target, and still holds back
  the password and the token.

For manual on-device verification, a successful wrapper log contains `Playback URL handoff ... status=302`. After that entry there must be no video-byte traffic through the wrapper.
