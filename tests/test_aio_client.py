import pytest

from aio_jellyfin_wrapper.aio_client import AIOClient, AIOError
from aio_jellyfin_wrapper.config import Config


class FakeResponse:
    status = 200

    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def json(self, content_type=None):
        return self.value


class FakeSession:
    def __init__(self, value):
        self.value = value
        self.calls = []

    def get(self, url, headers):
        self.calls.append((url, headers))
        return FakeResponse(self.value)


async def test_search_without_catalog_names_the_misconfigured_variable(tmp_path):
    config = Config("https://aio.test/private/manifest.json", "u", "p", data_dir=tmp_path)
    session = FakeSession({"catalogs": []})
    client = AIOClient(config, session)
    with pytest.raises(AIOError, match="AIOSTREAMS_MANIFEST_URL"):
        await client.search("matrix")
    assert session.calls[0][1]["User-Agent"] == "AIOStreams/1.0"

    # The same client serves the metadata manifest, which is a different knob to fix.
    metadata = AIOClient(config, FakeSession({"catalogs": []}), role="metadata")
    with pytest.raises(AIOError, match="METADATA_MANIFEST_URL"):
        await metadata.search("matrix")


async def test_stream_resource_removes_aiostreams_error_entries(tmp_path):
    session = FakeSession({"streams": [
        {"url": "https://video.test/a", "streamData": {"type": "debrid"}},
        {"externalUrl": "https://help.test/error", "streamData": {"type": "error", "error": {"title": "bad"}}},
        {"externalUrl": "https://help.test/stat", "streamData": {"type": "statistic"}},
    ]})
    client = AIOClient(Config("https://aio.test/private/manifest.json", "u", "p", data_dir=tmp_path), session)
    expected = [{"url": "https://video.test/a", "streamData": {"type": "debrid"}}]
    assert await client.streams("movie", "tt1") == expected
    assert await client.streams("movie", "tt1") == expected
    assert len(session.calls) == 1


async def test_ram_reuse_can_be_disabled(tmp_path):
    session = FakeSession({"streams": [{"url": "https://video.test/a"}]})
    config = Config(
        "https://aio.test/private/manifest.json", "u", "p",
        data_dir=tmp_path, ram_response_ttl=0,
    )
    client = AIOClient(config, session)
    await client.streams("movie", "tt1")
    await client.streams("movie", "tt1")
    assert len(session.calls) == 2
