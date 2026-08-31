from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class Config:
    manifest_url: str
    username: str
    password: str
    metadata_manifest_url: str = "https://v3-cinemeta.strem.io/manifest.json"
    public_base_url: str | None = None
    trust_proxy: bool = False
    port: int = 8098
    data_dir: Path = Path("/data")
    log_level: str = "INFO"
    ram_response_ttl: float = 60.0
    ram_response_max_entries: int = 256

    @classmethod
    def from_env(cls) -> "Config":
        required = {
            "AIOSTREAMS_MANIFEST_URL": os.getenv("AIOSTREAMS_MANIFEST_URL"),
            "JELLYFIN_USERNAME": os.getenv("JELLYFIN_USERNAME"),
            "JELLYFIN_PASSWORD": os.getenv("JELLYFIN_PASSWORD"),
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")
        return cls(
            manifest_url=required["AIOSTREAMS_MANIFEST_URL"] or "",
            username=required["JELLYFIN_USERNAME"] or "",
            password=required["JELLYFIN_PASSWORD"] or "",
            metadata_manifest_url=os.getenv("METADATA_MANIFEST_URL", "https://v3-cinemeta.strem.io/manifest.json"),
            public_base_url=os.getenv("PUBLIC_BASE_URL") or None,
            trust_proxy=_bool("TRUST_PROXY"),
            port=int(os.getenv("PORT", "8098")),
            data_dir=Path(os.getenv("DATA_DIR", "/data")),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            ram_response_ttl=max(0.0, float(os.getenv("RAM_RESPONSE_TTL", "60"))),
            ram_response_max_entries=max(1, int(os.getenv("RAM_RESPONSE_MAX_ENTRIES", "256"))),
        )
