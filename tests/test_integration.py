import logging
from pathlib import Path
from urllib.parse import unquote, urlparse

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

from aio_jellyfin_wrapper.app import create_app
from aio_jellyfin_wrapper.config import Config


async def test_search_episode_and_direct_playback_info_never_fetch_video(tmp_path: Path, caplog):
    caplog.set_level(logging.INFO, logger="aio_jellyfin_wrapper")
    hits = {"manifest": 0, "catalog": 0, "meta": 0, "streams": 0, "subtitles": 0, "video": 0}

    async def manifest(request):
        hits["manifest"] += 1
        assert request.headers["User-Agent"] in {"AIOStreams/1.0", "AIO-Jellyfin-Wrapper/0.1.0"}
        return web.json_response({"catalogs": [
            {"type": "movie", "id": "search", "extra": [{"name": "search"}]},
            {"type": "series", "id": "search", "extra": [{"name": "search"}]},
        ]})

    async def catalog(request):
        hits["catalog"] += 1
        kind = request.match_info["kind"]
        if kind == "movie":
            return web.json_response({"metas": [{"id": "tt0133093", "type": "movie", "name": "Mock Movie", "genres": ["Action"], "poster": str(aio_server.make_url("/poster.jpg"))}]})
        return web.json_response({"metas": [{"id": "tt0903747", "type": "series", "name": "Mock Series"}]})

    async def meta(request):
        hits["meta"] += 1
        if request.match_info["kind"] == "movie":
            return web.json_response({"meta": {"id": "tt0133093", "type": "movie", "name": "Mock Movie", "runtime": "100 min", "genre": "Action, Sci-Fi", "poster": str(aio_server.make_url("/poster.jpg"))}})
        return web.json_response({"meta": {"id": "tt0903747", "type": "series", "name": "Mock Series", "videos": [{"id": "tt0903747:1:1", "season": 1, "episode": 1, "title": "Pilot"}]}})

    async def streams(request):
        hits["streams"] += 1
        video_url = str(aio_server.make_url("/actual-video.mkv?signature=keep"))
        return web.json_response({"streams": [
            {"url": video_url, "streamData": {"id": "source-a", "size": 1000, "duration": 1000, "addon": "Comet", "service": {"id": "real-debrid", "cached": True}}},
            {"url": video_url, "streamData": {"id": "source-b", "size": 2000, "duration": 1000, "addon": "Other", "service": {"id": "real-debrid", "cached": True}}},
            {"infoHash": "p2p-only"},
            {"externalUrl": "https://help.test/error", "streamData": {"id": "error-a", "type": "error", "error": {"title": "addon failed"}}},
        ]})

    async def subtitles(request):
        hits["subtitles"] += 1
        return web.json_response({"subtitles": [
            {"url": str(aio_server.make_url("/sub.srt")), "lang": "eng"},
            {"id": "error.dead-addon", "url": "https://help.test/error", "lang": "[❌] addon failed"},
        ]})

    async def video(request):
        hits["video"] += 1
        return web.Response(body=b"VIDEO")

    aio_app = web.Application()
    aio_app.router.add_get("/private/manifest.json", manifest)
    aio_app.router.add_get("/private/catalog/{kind}/{catalog}/{extra}.json", catalog)
    aio_app.router.add_get("/private/meta/{kind}/{id}.json", meta)
    aio_app.router.add_get("/private/stream/{kind}/{id}.json", streams)
    aio_app.router.add_get("/private/subtitles/{kind}/{id}.json", subtitles)
    aio_app.router.add_get("/actual-video.mkv", video)
    aio_server = TestServer(aio_app)
    await aio_server.start_server()

    manifest_url = str(aio_server.make_url("/private/manifest.json"))
    config = Config(manifest_url, "alice", "secret", metadata_manifest_url=manifest_url, data_dir=tmp_path)
    wrapper = await create_app(config)
    client = TestClient(TestServer(wrapper))
    await client.start_server()
    try:
        response = await client.post("/Users/AuthenticateByName", json={"Username": "alice", "Pw": "secret"})
        assert response.status == 200
        token = (await response.json())["AccessToken"]
        assert len(token) == 32 and all(c in "0123456789abcdef" for c in token)
        headers = {"X-Emby-Token": token}
        assert (await client.get("/Users/Public")).status == 200
        assert (await client.get("/Branding/Configuration")).status == 200
        assert (await client.get("/QuickConnect/Enabled")).status == 200
        ping = await client.get("/System/Ping")
        assert ping.status == 200 and await ping.json() == "Jellyfin Server"
        public_info = await client.get("/System/Info/Public")
        public_info_body = await public_info.json()
        assert public_info_body["ProductName"] == "Jellyfin Server"
        assert public_info_body["RemuxVersion"] == "0.1.0"
        assert (await client.post("/emby/System/Ping")).status == 200
        assert (await client.get("/api/v1/auth/providers")).status == 404
        assert (await client.get("/identity")).status == 404
        assert (await client.get("/Users/Me")).status == 401
        auth_variants = [
            {"X-MediaBrowser-Token": token},
            {"Authorization": f'MediaBrowser Client="TvClient", Token="{token}"'},
            {"X-Emby-Authorization": f'MediaBrowser Token = "{token}", Client="TvClient"'},
            {"Authorization": f"Bearer {token}"},
        ]
        for variant in auth_variants:
            assert (await client.get("/Users/Me", headers=variant)).status == 200
        assert (await client.get(f"/Users/Me?api_key={token}")).status == 200
        next_up = await client.get("/Shows/NextUp?StartIndex=2", headers=headers)
        assert await next_up.json() == {"Items": [], "TotalRecordCount": 0, "StartIndex": 2}
        views = await client.get("/Users/me/Views", headers=headers)
        views_body = await views.json()
        assert views_body["StartIndex"] == 0
        assert views_body["Items"][0]["CollectionType"] == "mixed"

        response = await client.get("/emby/Search/Hints?SearchTerm=mock", headers=headers)
        body = await response.json()
        assert body["TotalRecordCount"] == 2
        movie = next(x for x in body["SearchHints"] if x["Type"] == "Movie")
        series = next(x for x in body["SearchHints"] if x["Type"] == "Series")
        first_search_hits = (hits["manifest"], hits["catalog"])
        response = await client.get("/Search/Hints?SearchTerm=mock", headers=headers)
        assert response.status == 200
        assert (hits["manifest"], hits["catalog"]) == first_search_hits

        response = await client.get(
            "/Users/me/Items?SearchTerm=mock&IncludeItemTypes=Movie,Series&StartIndex=0&Limit=50",
            headers=headers,
        )
        search_items = await response.json()
        assert (hits["manifest"], hits["catalog"]) == first_search_hits
        assert search_items["StartIndex"] == 0
        movie_item = next(x for x in search_items["Items"] if x["Type"] == "Movie")
        assert movie_item["ProviderIds"]["Imdb"] == "tt0133093"
        assert movie_item["Etag"] == movie_item["Id"]
        assert movie_item["MediaType"] == "Video"
        assert movie_item["LocationType"] == "FileSystem"
        assert movie_item["Genres"] == ["Action"]

        # The client follows a search with this provider-ID lookup. Remux can resolve
        # it because search results have already been assigned local item IDs.
        response = await client.get(
            "/Users/me/Items?AnyProviderIdEquals=Imdb.tt0133093&IncludeItemTypes=Movie,Series",
            headers=headers,
        )
        provider_items = await response.json()
        assert provider_items["TotalRecordCount"] == 1
        assert provider_items["Items"][0]["Id"] == movie_item["Id"]
        assert provider_items["Items"][0]["Genres"] == ["Action", "Sci-Fi"]

        response = await client.get(f"/Shows/{series['Id']}/Seasons", headers=headers)
        season = (await response.json())["Items"][0]
        response = await client.get(f"/Shows/{series['Id']}/Episodes?SeasonId={season['Id']}", headers=headers)
        episode = (await response.json())["Items"][0]
        assert episode["Name"] == "Pilot"

        response = await client.post(f"/Items/{episode['Id']}/PlaybackInfo", headers=headers, json={})
        playback = await response.json()
        assert len(playback["MediaSources"]) == 2
        assert playback["MediaSources"][0]["Size"] == 1000
        assert playback["MediaSources"][1]["Name"].find("Other") >= 0
        first_source = playback["MediaSources"][0]
        second_source = playback["MediaSources"][1]
        first_real_url = first_source["Remux"]["ProviderInfo"]["descriptor"]["Http"]["url"]
        second_real_url = second_source["Remux"]["ProviderInfo"]["descriptor"]["Http"]["url"]
        display_path = unquote(urlparse(first_source["Path"]).path)
        assert display_path.endswith("⚡ Real-Debrid · 8 Kbps · Comet · actual-video.mkv")
        assert urlparse(first_source["Path"]).query == f"mediaSourceId={first_source['Id']}"
        assert first_real_url.endswith("/actual-video.mkv?signature=keep")
        assert playback["MediaSources"][0]["TranscodingUrl"] is None
        assert playback["MediaSources"][0]["SupportsDirectPlay"] is True
        assert playback["MediaSources"][0]["SupportsDirectStream"] is False
        assert playback["MediaSources"][0]["SupportsTranscoding"] is False
        assert playback["MediaSources"][0]["MediaStreams"][0]["IsExternalUrl"] is True
        assert hits["video"] == 0

        first_playback_hits = (hits["streams"], hits["subtitles"])
        response = await client.get(f"/Items/{episode['Id']}/PlaybackInfo", headers=headers)
        assert response.status == 200
        assert (hits["streams"], hits["subtitles"]) == first_playback_hits
        for endpoint in (f"/Items/{episode['Id']}/File", f"/Items/{episode['Id']}/Download"):
            response = await client.get(endpoint, headers=headers, allow_redirects=False)
            assert response.status == 404
        response = await client.get(
            f"/Videos/{episode['Id']}/stream.mkv?MediaSourceId={playback['MediaSources'][0]['Id']}",
            headers=headers,
            allow_redirects=False,
        )
        assert response.status == 302
        assert response.headers["Location"] == first_real_url
        assert hits["video"] == 0

        virtual_url = urlparse(first_source["Path"])
        response = await client.get(
            f"{virtual_url.path}?{virtual_url.query}", headers=headers, allow_redirects=False,
        )
        assert response.status == 302
        assert response.headers["Location"] == first_real_url
        assert hits["video"] == 0
        # The display filename names what is being watched, so it must not reach the log.
        assert "actual-video" not in caplog.text
        assert f"path=/Videos/{episode['Id']}/<display>" in caplog.text

        # The client percent-encodes its nested playback URL when opening Infuse.
        # Infuse then sends the decoded question mark as part of the HTTP path,
        # rather than exposing these values through request.query.
        infuse_path = (
            f"/Videos/{episode['Id']}/stream.mkv%3Fstatic=true"
            f"%26MediaSourceId={playback['MediaSources'][1]['Id']}"
            f"%26api_key={token}%26deviceId=jellyfin-client"
        )
        response = await client.get(infuse_path, allow_redirects=False)
        assert response.status == 302
        assert response.headers["Location"] == second_real_url
        assert hits["video"] == 0
        assert token not in caplog.text

        await client.post("/Sessions/Playing/Progress", headers=headers, json={"ItemId": movie["Id"], "PositionTicks": 777})
        response = await client.post(f"/Users/me/FavoriteItems/{movie['Id']}", headers=headers)
        assert (await response.json())["IsFavorite"] is True
        response = await client.get(f"/Users/me/Items/{movie['Id']}", headers=headers)
        assert (await response.json())["UserData"]["PlaybackPositionTicks"] == 777
        response = await client.get("/Users/me/Items/Resume", headers=headers)
        resume = await response.json()
        assert resume["StartIndex"] == 0
        assert resume["Items"][0]["Id"] == movie["Id"]
        response = await client.get("/Items?Filters=IsFavorite", headers=headers)
        assert (await response.json())["Items"][0]["Id"] == movie["Id"]
        await client.post("/Sessions/Playing/Stopped", headers=headers, json={"ItemId": movie["Id"], "PositionTicks": 999, "PlayedToCompletion": True})
        response = await client.get(f"/Users/me/Items/{movie['Id']}", headers=headers)
        completed = (await response.json())["UserData"]
        assert completed["Played"] is True and completed["PlaybackPositionTicks"] == 0

        response = await client.post("/Users/Logout", headers=headers)
        assert response.status == 204
        assert (await client.get("/Users/Me", headers=headers)).status == 401
    finally:
        await client.close()
        await aio_server.close()


async def test_debug_logging_traces_the_chain_without_writing_credentials(tmp_path: Path, caplog):
    caplog.set_level(logging.DEBUG, logger="aio_jellyfin_wrapper")

    async def manifest(request):
        return web.json_response({"catalogs": [{"type": "movie", "id": "search", "extra": [{"name": "search"}]}]})

    async def catalog(request):
        return web.json_response({"metas": [{"id": "tt0133093", "type": "movie", "name": "Mock Movie"}]})

    async def meta(request):
        return web.json_response({"meta": {"id": "tt0133093", "type": "movie", "name": "Mock Movie", "runtime": "100 min"}})

    async def streams(request):
        return web.json_response({"streams": [{
            "url": str(aio_server.make_url("/actual-video.mkv?signature=keep")),
            "streamData": {
                "id": "source-a", "size": 1000, "duration": 1000, "addon": "Comet",
                "filename": "Mock.Movie.2024.mkv", "service": {"id": "real-debrid", "cached": True},
            },
        }]})

    aio_app = web.Application()
    aio_app.router.add_get("/private/manifest.json", manifest)
    aio_app.router.add_get("/private/catalog/{kind}/{catalog}/{extra}.json", catalog)
    aio_app.router.add_get("/private/meta/{kind}/{id}.json", meta)
    aio_app.router.add_get("/private/stream/{kind}/{id}.json", streams)
    aio_server = TestServer(aio_app)
    await aio_server.start_server()

    manifest_url = str(aio_server.make_url("/private/manifest.json"))
    video_url = str(aio_server.make_url("/actual-video.mkv?signature=keep"))
    config = Config(manifest_url, "alice", "secret", metadata_manifest_url=manifest_url, data_dir=tmp_path)
    client = TestClient(TestServer(await create_app(config)))
    await client.start_server()
    try:
        token = (await (await client.post("/Users/AuthenticateByName", json={"Username": "alice", "Pw": "secret"})).json())["AccessToken"]
        headers = {"X-Emby-Token": token}
        movie = (await (await client.get("/Items?SearchTerm=Mock", headers=headers)).json())["Items"][0]
        source = (await (await client.get(f"/Items/{movie['Id']}/PlaybackInfo", headers=headers)).json())["MediaSources"][0]
        path = urlparse(source["Path"])
        response = await client.get(f"{path.path}?{path.query}", headers=headers, allow_redirects=False)
        assert response.status == 302
        assert response.headers["Location"] == video_url
    finally:
        await client.close()
        await aio_server.close()

    # Everything an operator needs to follow one playback: the upstream call, the
    # source it produced, and the exact URL handed back to the client.
    assert "<manifest>/stream/movie/tt0133093.json" in caplog.text
    assert "term='Mock'" in caplog.text
    assert "Mock.Movie.2024.mkv" in caplog.text
    assert "⚡ Real-Debrid" in caplog.text
    assert f"upstream_url={video_url}" in caplog.text
    assert f"location={video_url}" in caplog.text
    # Debug output is verbose, not careless: the credentials stay out of it.
    assert token not in caplog.text
    assert "secret" not in caplog.text
    assert "sha256:" in caplog.text
    # The manifest path holds the AIOStreams configuration, so it is masked even here.
    assert manifest_url not in caplog.text
    assert "/private/" not in caplog.text


async def test_episode_listing_honours_the_season_the_client_asked_for(tmp_path: Path):
    """A client that says `SeasonNumber` must not be answered with season 1."""

    async def manifest(request):
        return web.json_response({"catalogs": [{"type": "series", "id": "search", "extra": [{"name": "search"}]}]})

    async def catalog(request):
        return web.json_response({"metas": [{"id": "tt14688458", "type": "series", "name": "Mock Series"}]})

    async def meta(request):
        return web.json_response({"meta": {"id": "tt14688458", "type": "series", "name": "Mock Series", "videos": [
            {"id": "tt14688458:1:1", "season": 1, "episode": 1, "title": "S1E1"},
            {"id": "tt14688458:2:1", "season": 2, "episode": 1, "title": "S2E1"},
            {"id": "tt14688458:3:1", "season": 3, "episode": 1, "title": "S3E1"},
            {"id": "tt14688458:3:2", "season": 3, "episode": 2, "title": "S3E2"},
        ]}})

    aio_app = web.Application()
    aio_app.router.add_get("/private/manifest.json", manifest)
    aio_app.router.add_get("/private/catalog/{kind}/{catalog}/{extra}.json", catalog)
    aio_app.router.add_get("/private/meta/{kind}/{id}.json", meta)
    aio_server = TestServer(aio_app)
    await aio_server.start_server()

    manifest_url = str(aio_server.make_url("/private/manifest.json"))
    config = Config(manifest_url, "alice", "secret", metadata_manifest_url=manifest_url, data_dir=tmp_path)
    client = TestClient(TestServer(await create_app(config)))
    await client.start_server()
    try:
        token = (await (await client.post("/Users/AuthenticateByName", json={"Username": "alice", "Pw": "secret"})).json())["AccessToken"]
        headers = {"X-Emby-Token": token}
        series = (await (await client.get("/Items?SearchTerm=Mock", headers=headers)).json())["Items"][0]

        async def episodes(query: str) -> list[dict]:
            return (await (await client.get(f"/Shows/{series['Id']}/Episodes?{query}", headers=headers)).json())["Items"]

        # What the client actually sends.
        by_number = await episodes("UserId=x&SeasonNumber=3&Fields=ProviderIds")
        assert [e["Name"] for e in by_number] == ["S3E1", "S3E2"]
        assert {e["ParentIndexNumber"] for e in by_number} == {3}

        # The name in Jellyfin's own API keeps working.
        assert [e["Name"] for e in await episodes("season=2")] == ["S2E1"]

        # So does asking by season item id.
        seasons = (await (await client.get(f"/Shows/{series['Id']}/Seasons", headers=headers)).json())["Items"]
        season_three = next(s for s in seasons if s["IndexNumber"] == 3)
        assert [e["Name"] for e in await episodes(f"seasonId={season_three['Id']}")] == ["S3E1", "S3E2"]

        # With nothing to go on, season 1 stays the fallback.
        assert [e["Name"] for e in await episodes("UserId=x")] == ["S1E1"]
    finally:
        await client.close()
        await aio_server.close()
