"""Trusted front: identity from an identity-aware proxy (Pomerium) instead of a gate token.

Pomerium signs an `X-Pomerium-Jwt-Assertion` JWT (ES256) for every request it forwards,
carrying the signed-in user's email. The gate verifies the signature against the
front's *public* key, the audience (the route's host) and expiry, then maps the email
to the denizen whose `email` matches. A forged or replayed-elsewhere header fails
the signature or audience check; anyone who skips the front still needs a gate token.

    [front]
    public_key_pem = "-----BEGIN PUBLIC KEY-----\\n..."   # Pomerium's signing key, public half
    audiences = ["ews-proto.example.net"]                  # route hosts this gate sits behind
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import jwt

log = logging.getLogger("ews_gate")
HEADER = b"x-pomerium-jwt-assertion"   # pomerium internal/httputil/headers.go (HeaderPomeriumJWTAssertion)


@dataclass(frozen=True)
class Front:
    public_key_pem: str
    audiences: tuple[str, ...]

    def email(self, assertion: bytes) -> str | None:
        """The verified email in the assertion, or None if anything about it is off."""
        try:
            claims = jwt.decode(
                assertion.decode("ascii"),
                self.public_key_pem,
                algorithms=["ES256"],
                audience=list(self.audiences),
                options={"require": ["exp", "aud"]},
                leeway=30,
            )
        except (jwt.PyJWTError, UnicodeDecodeError, ValueError) as exc:
            log.info("front: assertion rejected (%s)", type(exc).__name__)
            return None
        email = claims.get("email")
        return email.lower() if isinstance(email, str) and email else None


def load(raw: dict | None) -> Front | None:
    if not raw:
        return None
    key = raw.get("public_key_pem", "")
    auds = tuple(raw.get("audiences") or ())
    if "BEGIN PUBLIC KEY" not in key or not auds:
        raise SystemExit("ews-gate: [front] needs public_key_pem (a PUBLIC key) and audiences")
    return Front(public_key_pem=key, audiences=auds)
