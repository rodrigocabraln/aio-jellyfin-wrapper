from aio_jellyfin_wrapper.config import Config
from aio_jellyfin_wrapper.ids import stable_id, stream_id
from aio_jellyfin_wrapper.items import runtime_ticks
from aio_jellyfin_wrapper.presentation import source_display_filename, source_label
from aio_jellyfin_wrapper.sources import media_source
from aio_jellyfin_wrapper.streams import stream_values
from aio_jellyfin_wrapper.subtitles import normalize_subtitles
from aio_jellyfin_wrapper.urls import rewrite_internal_url


def test_default_port_is_8098(tmp_path):
    assert Config("https://aio.test/manifest.json", "user", "password", data_dir=tmp_path).port == 8098


def test_cinemeta_runtime_formats():
    assert runtime_ticks({"runtime": "2h 16min"}) == 136 * 60 * 10_000_000
    assert runtime_ticks({"runtime": "49 min"}) == 49 * 60 * 10_000_000


def test_stable_ids_and_position_preserve_duplicates():
    assert stable_id("movie", "tt123") == stable_id("movie", "tt123")
    a = {"url": "https://video.test/a", "streamData": {"addon": "Comet", "service": {"id": "real-debrid"}}}
    b = {"url": "https://video.test/a", "streamData": {"addon": "Comet", "service": {"id": "real-debrid"}}}
    assert stream_id(a, 0) != stream_id(b, 1)


def test_size_ticks_and_bitrate_from_stream_duration():
    stream = {"url": "https://video.test/movie.mkv", "streamData": {"size": 1_000_000_000, "duration": 100_000}}
    values = stream_values(stream, fallback_runtime_ticks=999)
    assert values == {"size": 1_000_000_000, "duration_ms": 100_000.0, "runtime_ticks": 1_000_000_000, "bitrate": 80_000_000}


def test_size_falls_back_to_video_size_but_bitrate_does_not_use_title_runtime():
    stream = {"url": "https://video.test/movie.mp4", "behaviorHints": {"videoSize": 42}}
    values = stream_values(stream, fallback_runtime_ticks=10_000_000)
    assert values["size"] == 42
    assert values["runtime_ticks"] == 10_000_000
    assert values["bitrate"] is None


def test_media_source_preserves_path_headers_and_metadata():
    stream = {
        "url": "https://signed.test/video/file.mkv?token=secret",
        "behaviorHints": {"proxyHeaders": {"request": {"Referer": "https://example.test"}}},
        "streamData": {
            "size": 62_400_000_000, "duration": 9_200_000, "addon": "Comet", "indexer": "TorrentGalaxy",
            "service": {"id": "real-debrid", "cached": True}, "filename": "Movie.Release.mkv",
            "parsedFile": {"container": "mkv", "resolution": "4K", "quality": "REMUX", "visualTags": ["DV"], "audioTags": [], "audioChannels": [], "languages": []},
        },
    }
    source = media_source(stream, 0, "https://aio.test/private/manifest.json", None, [])
    assert source["Path"] == stream["url"]
    assert source["Protocol"] == "Http" and source["IsRemote"]
    assert source["SupportsDirectPlay"] and not source["SupportsDirectStream"] and not source["SupportsTranscoding"]
    assert source["TranscodingUrl"] is None
    assert source["Size"] == 62_400_000_000
    assert source["RequiredHttpHeaders"] == {"Referer": "https://example.test"}
    assert source["Name"] == (
        "⚡ Real-Debrid · 4K REMUX DV · 62.4 GB · 54.3 Mbps\n"
        "Movie.Release.mkv · Comet / TorrentGalaxy"
    )
    provider_info = source["Remux"]["ProviderInfo"]
    assert provider_info["name"] == "⚡ Real-Debrid · 4K REMUX DV · 62.4 GB · 54.3 Mbps"
    assert provider_info["description"] == "Movie.Release.mkv · Comet / TorrentGalaxy"
    # The client may surface `filename` instead of Path; both carry the same text.
    assert provider_info["filename"] == (
        "⚡ Real-Debrid · 4K REMUX DV · 54.3 Mbps · Comet - TorrentGalaxy · Movie.Release.mkv"
    )
    assert provider_info["service_id"] == "real-debrid"
    assert provider_info["stream_addon"] == "Comet"
    assert provider_info["descriptor"]["Http"]["url"] == stream["url"]
    # Size is left out on purpose: the client appends MediaSourceInfo.Size itself.
    assert source_display_filename(stream, stream["url"], source["Bitrate"]) == (
        "⚡ Real-Debrid · 4K REMUX DV · 54.3 Mbps · "
        "Comet - TorrentGalaxy · Movie.Release.mkv"
    )


def test_http_filter_and_internal_host_rewrite_only():
    assert media_source({"infoHash": "abc"}, 0, "https://public.test/x/manifest.json", None, []) is None
    assert media_source({"url": "magnet:?xt=abc"}, 0, "https://public.test/x/manifest.json", None, []) is None
    assert rewrite_internal_url("http://aiostreams/proxy/a?x=1", "https://public.test/private/manifest.json") == "https://public.test/proxy/a?x=1"
    untouched = "https://elsewhere.test/aiostreams/a"
    assert rewrite_internal_url(untouched, "https://public.test/private/manifest.json") == untouched
    assert media_source({"externalUrl": "https://help.test/error", "streamData": {"type": "error", "error": {"title": "bad"}}}, 0, "https://public.test/manifest.json", None, []) is None


def test_subtitles_dedupe_only_exact_url_and_language():
    subs = normalize_subtitles(
        [{"url": "https://sub.test/a.srt", "lang": "eng"}, {"url": "https://sub.test/a.srt", "lang": "spa"}],
        [{"url": "https://sub.test/a.srt", "lang": "eng"}, {"url": "ftp://sub.test/b.srt", "lang": "eng"}, {"id": "error.addon", "url": "https://help.test/error", "lang": "[❌] addon failed"}],
        manifest_url="https://aio.test/manifest.json",
    )
    assert [(x["url"], x["language"]) for x in subs] == [("https://sub.test/a.srt", "eng"), ("https://sub.test/a.srt", "spa")]


def test_explicit_uncached_label_and_unknown_cache_label():
    assert source_label({"url": "https://x/a", "streamData": {"service": {"id": "torbox", "cached": False}}}).startswith("⏳ TorBox")
    # No debrid service at all: a direct source gets its own marker, not a cache icon.
    assert source_label({"url": "https://x/a", "name": "fallback"}).startswith("🌐 Direct")
    assert source_label({"url": "https://x/a", "streamData": {"type": "usenet"}}).startswith("🌐 Usenet")
    assert "Real-Debrid" in source_label({"url": "https://x/a", "streamData": {"service": {"id": "realdebrid", "cached": True}}})


def test_label_accepts_scalar_parsed_values_without_splitting_characters():
    label = source_label({
        "url": "https://x/a.mkv",
        "streamData": {"parsedFile": {"resolution": "4K", "visualTags": "DV", "languages": "English"}},
    })
    assert label.startswith("🌐 Direct · 4K DV English")
    assert "D V" not in label


def test_virtual_filename_stays_one_path_segment_and_keeps_original_suffix():
    stream = {
        "url": "https://x.test/video.mkv",
        "streamData": {
            "addon": "Addon/Unsafe", "indexer": "Index?Name",
            "filename": "Original/Release#1.mkv",
        },
    }
    filename = source_display_filename(stream, stream["url"])
    assert filename.endswith("Original_Release_1.mkv")
    assert not any(character in filename for character in "/?#")


def test_seeders_and_age_only_for_http_results():
    data = {"torrent": {"seeders": 12}, "age": "3d"}
    assert "12 seeders · 3d" in source_label({"url": "https://x/a", "streamData": data})
    assert "seeders" not in source_label({"infoHash": "abc", "streamData": data})


def test_source_labels_cover_debrid_direct_and_usenet_streams():
    def label(stream_data):
        return source_label({"url": "https://x.test/a.mkv", "streamData": stream_data})

    assert label({"service": {"id": "torbox", "cached": True}}).startswith("⚡ TorBox")
    assert label({"service": {"id": "torbox", "cached": False}}).startswith("⏳ TorBox")
    # AIOStreams omits `service` for sources that never reach a debrid.
    assert label({"type": "http", "addon": "WebStreamr"}).startswith("🌐 Direct")
    assert label({"type": "usenet"}).startswith("🌐 Usenet")
    assert label({"type": "live"}).startswith("🌐 Live")
