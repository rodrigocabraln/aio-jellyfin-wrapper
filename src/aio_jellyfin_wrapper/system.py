"""Authentication, the single user, and the Jellyfin system information."""

from __future__ import annotations

import hmac
import logging
import re

from aiohttp import web

from . import __version__
from .config import Config
from .db import Database
from .ids import stable_id
from .items import VIEW_ID, base_item
from .web_utils import base_url, query_value, token_fingerprint

LOG = logging.getLogger("aio_jellyfin_wrapper")

TOKEN_HEADERS = ("X-Emby-Token", "X-MediaBrowser-Token", "X-Jellyfin-Token", "X-Api-Key")
# Only these three carry the DeviceId/Device the client sends at login time.
DEVICE_AUTH_HEADERS = ("Authorization", "X-Emby-Authorization", "X-MediaBrowser-Authorization")
AUTH_HEADERS = DEVICE_AUTH_HEADERS + ("X-Jellyfin-Authorization",)


def _auth_header(request: web.Request, names: tuple[str, ...] = AUTH_HEADERS) -> str:
    return next((request.headers[name] for name in names if request.headers.get(name)), "")


class System:
    def __init__(self, config: Config, db: Database):
        self.config = config
        self.db = db

    def token(self, request: web.Request) -> str | None:
        for name in TOKEN_HEADERS:
            value = request.headers.get(name)
            if value:
                return value.strip()
        auth = _auth_header(request)
        bearer = re.match(r"(?i)^\s*Bearer\s+([^\s,]+)", auth)
        if bearer:
            return bearer.group(1)
        match = re.search(r'(?i)\bToken\s*=\s*"?([^",\s]+)', auth)
        return match.group(1) if match else query_value(request, "api_key") or query_value(request, "token")

    def info(self, public: bool, request: web.Request) -> dict:
        info = {
            "LocalAddress": base_url(self.config, request), "ServerName": "AIOStreams",
            "Version": "10.11.8", "ProductName": "Jellyfin Server",
            "RemuxVersion": __version__, "OperatingSystem": "Linux",
            "Id": self.db.identity("server_id"), "StartupWizardCompleted": True,
        }
        if not public:
            info.update({"OperatingSystemDisplayName": "Linux", "PackageName": "aio-jellyfin-wrapper", "HasPendingRestart": False, "IsShuttingDown": False, "SupportsLibraryMonitor": False})
        return info

    async def authenticate(self, request: web.Request) -> web.Response:
        try: body = await request.json()
        except Exception: body = {}
        username = body.get("Username") or body.get("username") or query_value(request, "username")
        password = body.get("Pw") or body.get("Password") or body.get("pw") or query_value(request, "pw")
        if not hmac.compare_digest(str(username or ""), self.config.username) or not hmac.compare_digest(str(password or ""), self.config.password):
            raise web.HTTPUnauthorized()
        auth = _auth_header(request, DEVICE_AUTH_HEADERS)
        device_id = re.search(r'DeviceId="([^"]+)', auth)
        device = re.search(r'Device="([^"]+)', auth)
        token = self.db.issue_token(device_id.group(1) if device_id else None, device.group(1) if device else None)
        LOG.debug("Token issued: user=%s device_id=%s device=%s token=%s", username, device_id.group(1) if device_id else "-", device.group(1) if device else "-", token_fingerprint(token))
        return web.json_response({
            "User": self.user(),
            "SessionInfo": {
                "Id": stable_id("session", token), "ServerId": self.db.identity("server_id"),
                "UserId": self.db.identity("user_id"), "UserName": self.config.username,
                "DeviceId": device_id.group(1) if device_id else None,
                "DeviceName": device.group(1) if device else None,
                "IsActive": True, "SupportsRemoteControl": False,
            },
            "AccessToken": token, "ServerId": self.db.identity("server_id"),
        })

    def user(self) -> dict:
        return {"Name": self.config.username, "ServerId": self.db.identity("server_id"), "Id": self.db.identity("user_id"), "HasPassword": bool(self.config.password), "HasConfiguredPassword": bool(self.config.password), "Policy": {"IsAdministrator": False, "IsDisabled": False, "EnableMediaPlayback": True, "EnableContentDeletion": False, "EnableAllFolders": True}, "Configuration": {"EnableNextEpisodeAutoPlay": True, "RememberAudioSelections": True, "RememberSubtitleSelections": True}}

    def sessions(self, request: web.Request) -> list[dict]:
        return [{"Id": stable_id("session", self.token(request) or ""), "UserId": self.db.identity("user_id"), "UserName": self.config.username, "SupportsRemoteControl": False}]

    def view(self) -> dict:
        return base_item(self.db, VIEW_ID, "view", {"name": "AIOStreams"}) | {"CollectionType": "mixed", "DisplayPreferencesId": VIEW_ID}
