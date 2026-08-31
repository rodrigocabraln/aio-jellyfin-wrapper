from __future__ import annotations

import logging

from aiohttp import web

from .app import create_app
from .config import Config


def main() -> None:
    config = Config.from_env()
    logging.basicConfig(level=config.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # asyncio's own DEBUG output describes the event loop, not this wrapper.
    logging.getLogger("asyncio").setLevel(logging.INFO)
    # aiohttp's access log would repeat every path with its query string and
    # without a request id. The middleware in app.py logs requests instead.
    web.run_app(create_app(config), host="0.0.0.0", port=config.port, access_log=None)


if __name__ == "__main__":
    main()
