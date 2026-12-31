"""OAuth resource server: the gate checks an authorization server's access tokens itself (spike, 12-19).

The other way in for a human's MCP client, next to the Pomerium front (front.py). Here the
client (claude.ai, Claude Code) signs in at the authorization server (Authelia) directly
and sends its access token, a signed JWT (RFC 9068), to the gate. The gate verifies the
signature against the server's JWKS, the issuer, the audience and expiry, requires one
of the listed groups, and maps the token's email to a denizen as the front does. There
is no middleman holding a second token, so nothing renews behind the client's back.

The gate also publishes its protected-resource metadata (RFC 9728) so a client can find
the authorization server: /.well-known/oauth-protected-resource[/mcp], and points to it
from every 401.

    [oauth]
    issuer = "https://wick.example.net/auth"
    jwks_uri = "http://authelia.authelia.svc.cluster.local:9091/auth/jwks.json"   # in-cluster is fine; keys only
    resources = ["https://ews-spike.wick.example.net/mcp"]   # this gate's public MCP URLs, one per host
    audiences = ["claude-mcp"]                               # accepted `aud` values (Authelia: the client id, or requested)
    groups = ["admins"]                                      # at least one required
"""
from __future__ import annotations

import http.client
import json
import logging
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import jwt

log = logging.getLogger("ews_gate")
WELL_KNOWN = "/.well-known/oauth-protected-resource"


class KeysUnavailable(Exception):
    """The authorization server's keys can't be fetched, so a token can't be judged. Answer 503, never 401:
    a client may throw away a good sign-in over a 401."""


@dataclass(frozen=True)
class ResourceServer:
    issuer: str
    jwks_uri: str
    resources: tuple[str, ...]
    audiences: tuple[str, ...]
    groups: tuple[str, ...]
    _jwks: jwt.PyJWKClient = field(repr=False, compare=False, default=None)  # type: ignore[assignment]

    def resource_for(self, host: str | None) -> str | None:
        host = (host or "").split(":")[0].lower()
        return next((r for r in self.resources if urlsplit(r).hostname == host), None)

    def metadata(self, host: str | None) -> bytes | None:
        resource = self.resource_for(host)
        if resource is None:
            return None
        return json.dumps({"resource": resource, "authorization_servers": [self.issuer],
                           "bearer_methods_supported": ["header"],
                           "scopes_supported": ["openid", "offline_access", "profile", "email", "groups"]}).encode()

    def challenge(self, host: str | None) -> bytes:
        resource = self.resource_for(host)
        if resource is None:
            return b"Bearer"
        u = urlsplit(resource)
        return f'Bearer resource_metadata="{u.scheme}://{u.netloc}{WELL_KNOWN}{u.path}"'.encode()

    def email(self, token: bytes) -> str | None:
        """The verified email in an access token, or None if anything about it is off.
        Raises KeysUnavailable when the token can't be judged."""
        try:
            raw = token.decode("ascii")
            try:
                key = self._jwks.get_signing_key_from_jwt(raw).key
            except (jwt.PyJWKClientConnectionError, OSError, http.client.HTTPException, json.JSONDecodeError) as exc:
                log.warning("oauth: can't fetch the signing keys (%s)", type(exc).__name__)
                raise KeysUnavailable from exc
            claims = jwt.decode(raw, key, algorithms=["RS256", "ES256", "PS256"], audience=list(self.audiences),
                                issuer=self.issuer, options={"require": ["exp", "iss", "aud"]}, leeway=30)
        except (jwt.PyJWTError, UnicodeDecodeError, ValueError) as exc:
            log.info("oauth: token rejected (%s)", type(exc).__name__)
            return None
        groups = claims.get("groups") or []
        if not set(groups) & set(self.groups):
            log.info("oauth: token has none of the groups %s", ",".join(self.groups))
            return None
        email = claims.get("email")
        if not isinstance(email, str) or not email:
            log.info("oauth: token carries no email claim")
            return None
        return email.lower()


def looks_like_jwt(token: bytes) -> bool:
    return token.count(b".") == 2 and len(token) > 40


def load(raw: dict | None) -> ResourceServer | None:
    if not raw:
        return None
    need = ("issuer", "jwks_uri", "resources", "audiences", "groups")
    if any(not raw.get(k) for k in need):
        raise SystemExit(f"ews-gate: [oauth] needs {', '.join(need)}")
    return ResourceServer(issuer=raw["issuer"], jwks_uri=raw["jwks_uri"], resources=tuple(raw["resources"]),
                          audiences=tuple(raw["audiences"]), groups=tuple(raw["groups"]),
                          _jwks=jwt.PyJWKClient(raw["jwks_uri"], cache_keys=True, lifespan=3600, timeout=5))
