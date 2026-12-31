"""mcp-check: a forwardAuth verifier, so an edge proxy can put the gate's OAuth check in front of any MCP server.

For MCP servers with no caller auth of their own. The proxy (Traefik forwardAuth) asks
GET /check for each request, with the caller's Authorization and the host in
X-Forwarded-Host: 200 lets it through, any other answer goes back to the caller as is, so
the 401 carries the pointer to the host's metadata that an MCP client needs to sign in.
The token check itself is oauth.py's. The proxy also routes each host's
/.well-known/oauth-protected-resource here directly (plain Host header).

A host's only accepted audience is its own MCP URL: a token for one host opens no other.
Only the proxy may reach this service: X-Forwarded-Host is believed.

    issuer = "https://wick.example.net/auth"
    jwks_uri = "http://authelia.authelia.svc.cluster.local:9091/auth/jwks.json"
    resources = ["https://planner.wick.example.net/mcp"]   # public MCP URLs, one per host
    groups = ["admins"]                                    # at least one required
"""
from __future__ import annotations

import asyncio
import logging
import os
import tomllib
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import oauth
from .asgi import metadata, plain, unavailable

log = logging.getLogger("ews_gate")


class Check:
    def __init__(self, servers: dict[str, oauth.ResourceServer]) -> None:
        self._servers = servers   # host -> its resource server

    def _server(self, host: bytes) -> oauth.ResourceServer | None:
        return self._servers.get(host.decode("latin-1").split(":")[0].lower())

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return   # uvicorn runs with lifespan off
        path = scope["path"]
        # All values, not the last one: a header sent twice could be read differently by the backend.
        values = lambda name: [v for k, v in scope.get("headers") or [] if k == name]
        if path == "/healthz":
            await plain(send, 200, b"ok\n")
        elif path == oauth.WELL_KNOWN or path.startswith(oauth.WELL_KNOWN + "/"):
            host = (values(b"host") or [b""])[0]
            server = self._server(host)
            await metadata(send, server.metadata(host.decode("latin-1")) if server else None)
        elif path == "/check":
            hosts = values(b"x-forwarded-host")
            server = self._server(hosts[0]) if len(hosts) == 1 else None
            if server is None:
                log.info("check: refused, unknown or ambiguous host")
                await plain(send, 403, b"Forbidden\n")
                return
            auth = values(b"authorization")
            # In a thread: a JWKS fetch blocks, and /healthz must keep answering.
            try:
                ok = (len(auth) == 1 and auth[0][:7].lower() == b"bearer "
                      and await asyncio.to_thread(server.email, auth[0][7:].strip()))
            except oauth.KeysUnavailable:
                await unavailable(send)
                return
            if ok:
                await plain(send, 200, b"ok\n")
            else:
                await plain(send, 401, b"Unauthorized\n", [(b"www-authenticate", server.challenge(hosts[0].decode("latin-1")))])
        else:
            await plain(send, 404, b"Not found\n")


def load(raw: dict) -> Check:
    if "audiences" in raw:
        raise SystemExit("mcp-check: audiences is not a setting; each host accepts only its own URL")
    base = oauth.load({**raw, "audiences": raw.get("resources")})
    servers: dict[str, oauth.ResourceServer] = {}
    for url in base.resources:
        host = urlsplit(url).hostname
        if not host or host in servers:
            raise SystemExit(f"mcp-check: resources needs one full URL per host, got {url!r}")
        servers[host] = replace(base, resources=(url,), audiences=(url,))   # the JWKS cache is shared
    return Check(servers)


def main() -> None:
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    app = load(tomllib.loads(Path(os.environ.get("MCP_CHECK_CONFIG", "/etc/mcp-check/check.toml")).read_text()))
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("MCP_CHECK_PORT", "8080")), access_log=False, lifespan="off")


if __name__ == "__main__":
    main()
