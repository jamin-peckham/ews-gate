"""Gate config: one TOML file naming every denizen and where their secrets live.

    [exchange]                      # shared by every denizen; any upstream Settings alias
    EXCHANGE_SERVER = "https://post.example.net/EWS/Exchange.asmx"
    EXCHANGE_AUTH_TYPE = "NTLM"

    [[denizen]]
    name = "lichen"
    username = "lichen2@example.net"     # DOMAIN\\user or UPN
    email = "lichen@example.net"         # optional: the mailbox's SMTP address (Exchange's business). For an
                                         # assistant (a delegate), the principal's: the gate signs in as
                                         # username and opens this mailbox under the rights Exchange granted.
    front_emails = ["me@example.net"]    # optional: identities a trusted front may vouch for (default: [email])
    send_allow = ["jamin@example.net", "@example.net"]   # optional: who mail may go to (absent = anyone)
    task_mailboxes = ["jamin@example.net"]   # optional: other mailboxes whose task folders list_task_folders shows
    token_sha256 = "<hex>"               # sha256 of the caller's bearer token; never the token
    password_file = "/run/secrets/ews/lichen"   # or password_env = "VAR"

Tokens are stored only as hashes, so the file itself is not a secret.
Passwords are never in this file.
"""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

NAME = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
ADDR = re.compile(r"^[^@\s]+@[a-z0-9.-]+\.[a-z]{2,}$")
DOMAIN = re.compile(r"^@[a-z0-9.-]+\.[a-z]{2,}$")


@dataclass(frozen=True)
class Denizen:
    name: str
    username: str
    email: str | None
    token_sha256: str
    password_file: str | None = None
    password_env: str | None = None
    front_emails: tuple[str, ...] = ()
    send_allow: tuple[str, ...] | None = None   # None = unrestricted
    task_mailboxes: tuple[str, ...] = ()

    def password(self) -> str:
        if self.password_file:
            value = Path(self.password_file).read_text().rstrip("\n")
        else:
            value = os.environ.get(self.password_env or "", "")
        if not value:
            raise SystemExit(f"ews-gate: empty password for denizen {self.name!r}")
        return value


@dataclass(frozen=True)
class Config:
    exchange: dict[str, object]
    denizens: tuple[Denizen, ...]
    data_dir: Path
    front: object = None   # front.Front | None
    oauth: object = None   # oauth.ResourceServer | None


def load(path: str | os.PathLike[str]) -> Config:
    raw = tomllib.loads(Path(path).read_text())
    exchange = dict(raw.get("exchange") or {})
    if "EXCHANGE_SERVER" not in exchange:
        raise SystemExit("ews-gate: [exchange] EXCHANGE_SERVER is required")
    for banned in ("EXCHANGE_USERNAME", "EXCHANGE_PASSWORD", "EXCHANGE_IMPERSONATE_AS",
                   "EXCHANGE_ATTACHMENT_ROOT", "MCP_HTTP_AUTH_TOKEN"):
        if banned in exchange:
            raise SystemExit(f"ews-gate: {banned} is per-denizen or gate-owned; not allowed in [exchange]")
    denizens: list[Denizen] = []
    seen_names: set[str] = set()
    seen_tokens: set[str] = set()
    for entry in raw.get("denizen") or []:
        d = Denizen(
            name=entry["name"],
            username=entry["username"],
            email=entry.get("email"),
            token_sha256=entry["token_sha256"].lower(),
            password_file=entry.get("password_file"),
            password_env=entry.get("password_env"),
            front_emails=tuple(e.lower() for e in entry.get("front_emails") or ()),
            send_allow=(None if entry.get("send_allow") is None
                        else tuple(a.strip().lower() for a in entry["send_allow"])),
            task_mailboxes=tuple(m.strip().lower() for m in entry.get("task_mailboxes") or ()),
        )
        if not NAME.match(d.name):
            raise SystemExit(f"ews-gate: bad denizen name {d.name!r}")
        if not HEX64.match(d.token_sha256):
            raise SystemExit(f"ews-gate: {d.name}: token_sha256 must be 64 hex chars")
        if bool(d.password_file) == bool(d.password_env):
            raise SystemExit(f"ews-gate: {d.name}: set exactly one of password_file, password_env")
        if d.send_allow is not None and not all(
                ADDR.match(a) or DOMAIN.match(a) for a in d.send_allow):
            raise SystemExit(f"ews-gate: {d.name}: send_allow entries are 'user@host' or '@host'")
        if not all(ADDR.match(m) for m in d.task_mailboxes):
            raise SystemExit(f"ews-gate: {d.name}: task_mailboxes entries are 'user@host'")
        if d.name in seen_names or d.token_sha256 in seen_tokens:
            raise SystemExit(f"ews-gate: {d.name}: duplicate name or token")
        seen_names.add(d.name)
        seen_tokens.add(d.token_sha256)
        denizens.append(d)
    if not denizens:
        raise SystemExit("ews-gate: no [[denizen]] entries")
    data_dir = Path(raw.get("data_dir") or os.environ.get("EWS_GATE_DATA", "/data"))
    from . import front as gate_front
    from . import oauth as gate_oauth
    return Config(exchange=exchange, denizens=tuple(denizens), data_dir=data_dir,
                  front=gate_front.load(raw.get("front")), oauth=gate_oauth.load(raw.get("oauth")))
