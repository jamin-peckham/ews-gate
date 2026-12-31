"""The small ASGI answers the gate and mcp-check share."""
from __future__ import annotations

from typing import Any


async def plain(send: Any, status: int, body: bytes, headers: list[tuple[bytes, bytes]] = ()) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain; charset=utf-8"), *headers]})
    await send({"type": "http.response.body", "body": body})


async def unavailable(send: Any) -> None:
    """The token can't be judged right now (oauth.KeysUnavailable). No challenge: signing in again wouldn't help."""
    await plain(send, 503, b"Sign-in server unreachable, try again\n", [(b"retry-after", b"10")])


async def metadata(send: Any, body: bytes | None) -> None:
    """RFC 9728 protected-resource metadata; None = not a host we serve."""
    if body is None:
        await plain(send, 404, b"Not found\n")
        return
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-type", b"application/json"), (b"cache-control", b"max-age=300")]})
    await send({"type": "http.response.body", "body": body})
