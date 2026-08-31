from __future__ import annotations

import uuid

NAMESPACE = uuid.UUID("d976560d-1b10-5f16-a12e-d5f67bd93211")


def stable_id(kind: str, upstream_id: str) -> str:
    return uuid.uuid5(NAMESPACE, f"{kind}:{upstream_id}").hex


def stream_id(stream: dict, position: int) -> str:
    data = stream.get("streamData") or {}
    upstream = data.get("id")
    if upstream:
        return stable_id("stream", str(upstream))
    service = data.get("service") or {}
    identity = "\x1f".join(
        [
            str(stream.get("url") or stream.get("externalUrl") or ""),
            str(service.get("id") or ""),
            str(data.get("addon") or ""),
            str(position),
        ]
    )
    return stable_id("stream", identity)

