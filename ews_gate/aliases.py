"""list_aliases: the addresses that deliver to a mailbox (the Mayor, 12-19). Read-only.

Exchange has no EWS call for a mailbox's proxy addresses. Two partial views exist, and
the tool merges them:

    directory persona  FindPeople in the GAL ("directory"), then GetPersona: EmailAddresses
    resolve names      ResolveNames with full contact data: the primary SMTP and EmailAddress1-3

ResolveNames stops at three. If the persona gives more, the list is complete as far as
EWS can tell; if both give three or fewer, `maybe_more` says so. The full list lives in
Active Directory (proxyAddresses), which the gate cannot reach (Exchange is remote).
Each source's failure is logged and reported, never fatal, while another source answers.
"""
from __future__ import annotations

import logging
from typing import Any

from exchangelib import Q
from exchangelib.services import GetPersona, ResolveNames
from pydantic import EmailStr, Field

from outlook_mcp.errors import APIError, validation_error_from_pydantic
from outlook_mcp.mcp_tools import ToolSpec
from outlook_mcp.models import ExchangeModel, dump_model
from pydantic import ValidationError

log = logging.getLogger("ews_gate.aliases")


class ListAliasesRequest(ExchangeModel):
    mailbox: EmailStr | None = Field(default=None, description="Whose addresses; default: your own mailbox")


class AliasList(ExchangeModel):
    mailbox: str
    primary: str | None = None
    aliases: list[str] = Field(default_factory=list, description="Other addresses that deliver to this mailbox")
    maybe_more: bool = Field(description="True when Exchange's views may have cut the list short (at three)")
    sources: dict[str, str] = Field(default_factory=dict, description="What each lookup returned or why it failed")


def _smtp(value: Any) -> str | None:
    s = str(value or "").strip()
    if s.lower().startswith("smtp:"):
        s = s[5:]
    return s if "@" in s and " " not in s and "/" not in s else None


def _via_resolve(account: Any, target: str) -> tuple[str | None, list[str]]:
    primary, extra = None, []
    for entry in ResolveNames(protocol=account.protocol).call(
            unresolved_entries=[target], return_full_contact_data=True,
            search_scope="ActiveDirectory", contact_data_shape="AllProperties"):
        if isinstance(entry, Exception):
            raise entry
        mailbox, contact = entry
        found = _smtp(getattr(mailbox, "email_address", None))
        addrs = [a for a in (_smtp(getattr(e, "email", None)) for e in getattr(contact, "email_addresses", None) or []) if a]
        if target.casefold() not in {x.casefold() for x in [found or "", *addrs]}:
            continue   # a partial-name match on someone else
        primary = found or primary
        extra += addrs
    return primary, extra


def _via_persona(account: Any, target: str) -> list[str]:
    out: list[str] = []
    for p in account.directory.people().filter(Q(target))[:10]:
        pid = getattr(p, "id", None) or getattr(p, "_id", None) or p
        for full in GetPersona(account=account).call([pid]):
            if isinstance(full, Exception):
                raise full
            addrs = [a for a in (_smtp(getattr(e, "email_address", None)) for e in getattr(full, "email_addresses", None) or []) if a]
            main = _smtp(getattr(getattr(full, "email_address", None), "email_address", None))
            if target.casefold() in {x.casefold() for x in [main or "", *addrs]}:
                out += [main] if main else []
                out += addrs
    return out


def list_aliases(client: Any, req: ListAliasesRequest) -> AliasList:
    account = client.backend.account
    target = str(req.mailbox or account.primary_smtp_address)
    sources: dict[str, str] = {}
    primary, seen = None, []
    try:
        primary, got = _via_resolve(account, target)
        seen += got
        sources["resolve_names"] = f"{len(got)} address(es)"
    except Exception as exc:  # noqa: BLE001
        sources["resolve_names"] = f"failed: {type(exc).__name__}"
        log.warning("list_aliases resolve_names failed: %r", exc)
    persona: list[str] = []
    try:
        persona = _via_persona(account, target)
        seen += persona
        sources["directory_persona"] = f"{len(persona)} address(es)"
    except Exception as exc:  # noqa: BLE001
        sources["directory_persona"] = f"failed: {type(exc).__name__}"
        log.warning("list_aliases directory_persona failed: %r", exc)
    if all(v.startswith("failed") for v in sources.values()):
        raise APIError("exchange_error", "Exchange answered neither directory lookup", details=[sources])
    uniq: dict[str, str] = {}
    for a in seen:
        uniq.setdefault(a.casefold(), a)
    primary = primary or target
    aliases = sorted((a for k, a in uniq.items() if k != primary.casefold()), key=str.casefold)
    persona_extra = {a.casefold() for a in persona} - {primary.casefold()}
    log.info("list_aliases target=%s aliases=%d %s", target, len(aliases), sources)
    return AliasList(mailbox=target, primary=primary, aliases=aliases,
                     maybe_more=len(persona_extra) <= 3 and len(aliases) >= 3, sources=sources)


def alias_specs(client: Any) -> list[ToolSpec]:
    def handler(c: Any, arguments: dict[str, Any]) -> Any:
        try:
            req = ListAliasesRequest.model_validate(arguments)
        except ValidationError as exc:
            raise validation_error_from_pydantic(exc) from exc
        return dump_model(client._retry_read(lambda: list_aliases(client, req)))

    handler.__name__ = "list_aliases"
    return [ToolSpec("list_aliases", "List the email addresses (aliases) that deliver to a mailbox, default your own",
                     handler, request_model=ListAliasesRequest, response_model=AliasList, read_only=True)]
