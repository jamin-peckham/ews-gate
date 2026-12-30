"""ews-gate: one URL, many mailboxes; each caller reaches only their own.

Two doors, one gate: /mcp for MCP clients, /tools for scripts (GET /tools,
POST /tools/<name> with a JSON body). Both run the same tools under the same
send policy, lockout guard and per-denizen queue.

The caller's bearer token is hashed and matched to a denizen. Each denizen has
their own upstream MCP server object in this process (their own Exchange
client, their own credentials, their own concurrency gate, their own MCP
sessions and attachment root). The gate never holds a credential that reaches
more than one mailbox, and a session id minted for one denizen is unknown to
every other.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import secrets
import sys
from pathlib import Path
from typing import Any

import uvicorn
from pydantic import TypeAdapter

from outlook_mcp.config import Settings
from outlook_mcp.exchange_client import ExchangeClient, build_default_backend
from outlook_mcp.mcp_tools import ToolGateway, register_mcp_tools
from outlook_mcp.server import ToolRegistry, configure_logging
from outlook_mcp.tool_specs import TOOL_SPECS

from . import config as gate_config
from .files import bytes_only
from .front import HEADER
from .oauth import WELL_KNOWN, looks_like_jwt
from .guard import LockoutGuard
from .policy import SendPolicy, apply as apply_policy
from .shared_calendar import install as fix_shared_calendar
from . import calendar_write, causes, fresh_folders
from .tasks import task_specs
from .aliases import alias_specs

log = logging.getLogger("ews_gate")


class SpecRegistry(ToolRegistry):
    """Upstream's registry, but dispatching on our (bytes-only) spec list."""

    def __init__(self, client: ExchangeClient, specs: list[Any]) -> None:
        super().__init__(client)
        self._specs = {spec.name: spec for spec in specs}
        self._response_adapters = {
            spec.name: TypeAdapter(spec.response_model)
            for spec in specs
            if spec.response_model is not None
        }


def tenant_settings(cfg: gate_config.Config, d: gate_config.Denizen) -> Settings:
    root = cfg.data_dir / d.name
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    values: dict[str, Any] = {
        **cfg.exchange,
        "EXCHANGE_USERNAME": d.username,
        "EXCHANGE_PASSWORD": d.password(),
        "EXCHANGE_ATTACHMENT_ROOT": str(root.resolve()),
        # Not localhost: FastMCP turns on DNS-rebinding protection for loopback
        # hosts and would refuse our public Host header. The gate does auth.
        "MCP_HTTP_HOST": "0.0.0.0",
        "MCP_TRANSPORT": "stdio",  # upstream's own HTTP entry point is never used
    }
    if d.email:
        values["EXCHANGE_EMAIL_ADDRESS"] = d.email
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def build_tenant(cfg: gate_config.Config, d: gate_config.Denizen, specs: list[Any]) -> Any:
    from mcp.server.fastmcp import FastMCP

    settings = tenant_settings(cfg, d)
    fix_shared_calendar()
    client = ExchangeClient(settings=settings, backend=build_default_backend(settings))
    server = FastMCP(
        "wick-ews",
        instructions=f"Exchange mailbox of Wick denizen '{d.name}'. Attachments travel as base64.",
        host=settings.mcp_http_host,
        stateless_http=False,
    )
    # Tasks are the gate's own tools (upstream has none); they need this tenant's client and name.
    specs = [*specs, *task_specs(client, d.name, d.task_mailboxes), *alias_specs(client)]
    guard = LockoutGuard(d.name)
    # Guard outermost: the policy's own lookups (the original of a reply, a draft) count as logins too.
    # causes outside even that: upstream's error logger never returns from a cyclic __cause__ chain.
    specs = causes.apply(guard.apply(apply_policy(specs, SendPolicy(d.name, d.send_allow))))
    registry, gateway = SpecRegistry(client, specs), ToolGateway(settings)
    register_mcp_tools(server, registry, specs, gateway)
    server.ews_guard = guard
    # The same registry and queue serve /tools (scripts), so both doors share one policy and one queue.
    server.ews_tools = (registry, gateway, {s.name: s for s in specs})
    return server


MAX_BODY = 32 * 1024 * 1024   # attachments travel as base64 in the body


async def _json(send: Any, status: int, payload: Any) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": json.dumps(payload, ensure_ascii=False).encode()})


async def _read_body(receive: Any) -> bytes | None:
    body = b""
    while True:
        message = await receive()
        body += message.get("body", b"")
        if len(body) > MAX_BODY:
            return None
        if not message.get("more_body"):
            return body


async def tools_endpoint(server: Any, name: str, scope: dict, receive: Any, send: Any) -> None:
    """Plain HTTP for scripts: GET /tools lists them, POST /tools/<name> runs one with a JSON body.
    Same tools, policy, guard and queue as /mcp; only the wire format differs."""
    registry, gateway, specs = server.ews_tools
    method = scope.get("method")
    if not name:
        if method != "GET":
            await _json(send, 405, {"error": "method_not_allowed"})
            return
        await _json(send, 200, [{"name": s.name, "description": s.description, "read_only": s.read_only}
                                for s in specs.values()])
        return
    spec = specs.get(name)
    if spec is None:
        await _json(send, 404, {"error": "not_found", "message": f"unknown tool: {name}"})
        return
    if method != "POST":
        await _json(send, 405, {"error": "method_not_allowed", "message": "POST a JSON object"})
        return
    body = await _read_body(receive)
    if body is None:
        await _json(send, 413, {"error": "too_large"})
        return
    try:
        arguments = json.loads(body or b"{}")
    except ValueError:
        arguments = None
    if not isinstance(arguments, dict):
        await _json(send, 400, {"error": "validation_error", "message": "body must be a JSON object"})
        return
    payload, is_error = await gateway.run(name, lambda: registry.call(name, arguments),
                                          read_only=spec.read_only or spec.mailbox_read_only)
    await _json(send, 422 if is_error else 200, payload)


async def _plain(send: Any, status: int, body: bytes, headers: list[tuple[bytes, bytes]] = ()) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain; charset=utf-8"), *headers]})
    await send({"type": "http.response.body", "body": body})


class Gate:
    PUBLIC = {"/healthz", "/livez"}
    # /healthz says the process is up; it never names denizens or touches Exchange.

    def __init__(self, tenants: dict[str, tuple[str, Any, Any]], front: Any = None,
                 by_email: dict[str, tuple[str, Any, Any]] | None = None, oauth: Any = None) -> None:
        # token sha256 -> (denizen name, FastMCP server, its ASGI app)
        self._tenants = tenants
        self._front = front                # trusted identity-aware proxy, or None
        self._by_email = by_email or {}    # verified email -> same tuple
        self._oauth = oauth                # OAuth resource server (Authelia access tokens), or None

    @contextlib.asynccontextmanager
    async def _running(self):
        async with contextlib.AsyncExitStack() as stack:
            for _, server, _ in self._tenants.values():
                await stack.enter_async_context(server.session_manager.run())
            yield

    async def _lifespan(self, receive: Any, send: Any) -> None:
        message = await receive()
        assert message["type"] == "lifespan.startup"
        try:
            async with self._running():
                await send({"type": "lifespan.startup.complete"})
                message = await receive()  # wait for shutdown
        except BaseException as exc:  # noqa: BLE001
            await send({"type": "lifespan.startup.failed", "message": type(exc).__name__})
            raise
        await send({"type": "lifespan.shutdown.complete"})

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
            return
        if scope["type"] != "http":
            return
        path = scope.get("path", "")
        if path in self.PUBLIC:
            await _plain(send, 200, b"ok\n")
            return
        headers = dict(scope.get("headers") or [])
        host = headers.get(b"host", b"").decode("latin-1")
        if self._oauth and (path == WELL_KNOWN or path.startswith(WELL_KNOWN + "/")):
            body = self._oauth.metadata(host)
            if body is None:
                await _plain(send, 404, b"Not found\n")
            else:
                await send({"type": "http.response.start", "status": 200,
                            "headers": [(b"content-type", b"application/json"), (b"cache-control", b"max-age=300")]})
                await send({"type": "http.response.body", "body": body})
            return
        tenant = None
        via = "token"
        assertion = headers.get(HEADER)
        if assertion is not None:
            # A front's assertion is all-or-nothing: if it's present it must verify, and
            # it never falls back to the Authorization header (that's the front's own token).
            via = "front"
            email = self._front.email(assertion) if self._front else None
            tenant = self._by_email.get(email) if email else None
            if email and tenant is None:
                log.info("front: %s is not a denizen", email.split("@")[0][:2] + "…")
        else:
            auth = headers.get(b"authorization", b"")
            if auth[:7].lower() == b"bearer ":
                bearer = auth[7:].strip()
                if self._oauth and looks_like_jwt(bearer):
                    via = "oauth"
                    email = self._oauth.email(bearer)
                    tenant = self._by_email.get(email) if email else None
                    if email and tenant is None:
                        log.info("oauth: %s is not a denizen", email.split("@")[0][:2] + "…")
                else:
                    tenant = self._tenants.get(hashlib.sha256(bearer).hexdigest())
        if tenant is None:
            seen = sorted(k.decode() for k in headers if k.startswith(b"x-pomerium") or k == b"authorization")
            log.info("denied path=%s via=%s headers=%s", path, via, ",".join(seen) or "-")
            if via == "front":
                # 403, not 401: a front (Pomerium) reads a backend's 401 as "go find this backend's OAuth" and hangs.
                await _plain(send, 403, b"Forbidden\n")
            else:
                challenge = self._oauth.challenge(host) if self._oauth else b"Bearer"
                await _plain(send, 401, b"Unauthorized\n", [(b"www-authenticate", challenge)])
            return
        name, server, app = tenant
        if path == "/tools" or path.startswith("/tools/"):
            tool = path[len("/tools/"):] if path.startswith("/tools/") else ""
            log.info("denizen=%s via=%s tools=%s", name, via, tool or "list")
            await tools_endpoint(server, tool, scope, receive, send)
            return
        if path != "/mcp":
            await _plain(send, 404, b"Not found\n")
            return
        log.info("denizen=%s via=%s method=%s", name, via, scope.get("method"))
        await app(scope, receive, send)


def build_gate(config_path: str) -> Gate:
    cfg = gate_config.load(config_path)
    calendar_write.install()
    specs = fresh_folders.apply(calendar_write.apply(bytes_only(list(TOOL_SPECS))))   # mailbox on the event writes (the Mayor 12-17)
    tenants, by_email = {}, {}
    for d in cfg.denizens:
        server = build_tenant(cfg, d, specs)
        entry = (d.name, server, server.streamable_http_app())
        tenants[d.token_sha256] = entry
        # A front vouches for an identity (e.g. an Authelia email), which need not be the mailbox's own address.
        for ident in d.front_emails or ((d.email.lower(),) if d.email else ()):
            if ident in by_email:
                raise SystemExit(f"ews-gate: front identity {ident!r} given to two denizens")
            by_email[ident] = entry
    log.info("ews-gate: %d denizens, %d upstream tools + 6 task tools + list_aliases each, front %s, oauth %s, send-limited: %s", len(tenants), len(specs),
             "on" if cfg.front else "off", "on" if cfg.oauth else "off",
             ",".join(d.name for d in cfg.denizens if d.send_allow is not None) or "-")
    return Gate(tenants, front=cfg.front, by_email=by_email, oauth=cfg.oauth)


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "token":
        # ews-gate token: print a fresh token and the hash that goes in the config.
        token = secrets.token_urlsafe(32)
        print(json.dumps({"token": token, "token_sha256": hashlib.sha256(token.encode()).hexdigest()}))
        return
    # Reuse upstream's logging setup: it pins exchangelib's SOAP loggers silent.
    configure_logging(Settings(_env_file=None, EXCHANGE_SERVER="x", EXCHANGE_USERNAME="x",  # type: ignore[call-arg]
                               EXCHANGE_PASSWORD="x", LOG_LEVEL=os.environ.get("LOG_LEVEL", "INFO")))
    logging.getLogger("ews_gate").setLevel(logging.INFO)
    gate = build_gate(os.environ.get("EWS_GATE_CONFIG", "/etc/ews-gate/gate.toml"))
    uvicorn.run(gate, host=os.environ.get("EWS_GATE_HOST", "0.0.0.0"),
                port=int(os.environ.get("EWS_GATE_PORT", "8080")), access_log=False)


if __name__ == "__main__":
    main()
