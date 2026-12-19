"""list_aliases: the addresses that deliver to a mailbox (the Mayor, 12-19). Read-only.

Exchange has no EWS call for a mailbox's proxy addresses. ResolveNames with full contact
data gives the primary SMTP address plus EmailAddress1-3: at most three aliases, and
which three can change between calls (seen live 12-19). So `maybe_more` is true whenever
three came back. The full list lives in Active Directory (proxyAddresses), which the gate
cannot reach: Exchange is remote. FindPeople in the GAL ("directory") would carry more,
but on-prem Exchange SE refuses that folder ("distinguished folder name is unrecognized").

An alias as input resolves too: ambiguous-name resolution matches proxyAddresses only in
their "smtp:" form, so a bare address that finds nothing is retried with that prefix.
"""
from __future__ import annotations

import logging
from typing import Any

from exchangelib.errors import ErrorNameResolutionNoResults
from exchangelib.services import ResolveNames
from pydantic import EmailStr, Field, ValidationError

from outlook_mcp.errors import APIError, validation_error_from_pydantic
from outlook_mcp.mcp_tools import ToolSpec
from outlook_mcp.models import ExchangeModel, dump_model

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


def _resolve(account: Any, query: str) -> list[tuple[Any, Any]]:
    out = []
    for entry in ResolveNames(protocol=account.protocol).call(
            unresolved_entries=[query], return_full_contact_data=True,
            search_scope="ActiveDirectory", contact_data_shape="AllProperties"):
        if isinstance(entry, Exception):
            raise entry
        out.append(entry)
    return out


def _via_resolve(account: Any, target: str) -> tuple[str | None, list[str]]:
    try:
        entries = _resolve(account, target)
    except ErrorNameResolutionNoResults:
        entries = _resolve(account, f"smtp:{target}")
    for mailbox, contact in entries:
        found = _smtp(getattr(mailbox, "email_address", None))
        addrs = [a for a in (_smtp(getattr(e, "email", None)) for e in getattr(contact, "email_addresses", None) or []) if a]
        if target.casefold() in {x.casefold() for x in [found or "", *addrs]} or len(entries) == 1:
            return found, addrs   # one answer, or the one that is this address (not a partial-name match)
    raise ErrorNameResolutionNoResults("no exact match")


def list_aliases(client: Any, req: ListAliasesRequest) -> AliasList:
    account = client.backend.account
    target = str(req.mailbox or account.primary_smtp_address)
    try:
        primary, got = _via_resolve(account, target)
    except ErrorNameResolutionNoResults as exc:
        raise APIError("not_found", f"no mailbox has the address {target}") from exc
    except Exception as exc:  # noqa: BLE001
        raise client.backend._map_exception(exc) from exc
    primary = primary or target
    uniq: dict[str, str] = {}
    for a in got:
        uniq.setdefault(a.casefold(), a)
    aliases = sorted((a for k, a in uniq.items() if k != primary.casefold()), key=str.casefold)
    log.info("list_aliases target=%s aliases=%d", target, len(aliases))
    return AliasList(mailbox=target, primary=primary, aliases=aliases, maybe_more=len(aliases) >= 3,
                     sources={"resolve_names": f"{len(got)} address(es); Exchange shows at most three aliases"})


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
