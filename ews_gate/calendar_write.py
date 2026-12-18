"""Write to another mailbox's calendar: `mailbox` on the event tools that change things.

Upstream lets list_events, get_event and get_my_availability read another mailbox's
calendar, but create_event, update_event, delete_event(s) and respond_to_invite(s)
only ever touch the caller's own. With Full Access (or Editor on the calendar),
Exchange would allow the write; the tools just had no way to ask (the Mayor, 12-17:
"full read and write on delegated calendar would be ideal").

How: each of those tools gets an optional `mailbox`. While one call runs, a context
variable makes the backend's `account` the other mailbox's Account and its default
calendar the shared one (resolved the way shared_calendar.py does). Everything else
upstream does is unchanged: attendee handling, invitations, the folder re-check on
fetched items. The override lives in a ContextVar set inside the worker thread that
runs the call, so concurrent calls on other threads never see it. Exchange decides
whether the write is allowed; a refusal comes back as upstream's permission error.
"""
from __future__ import annotations

import contextvars
from typing import Any

from pydantic import EmailStr, Field, ValidationError, create_model, model_validator

from outlook_mcp.errors import validation_error_from_pydantic
from outlook_mcp.exchange_client.base import BaseEWSBackend
from outlook_mcp.exchange_client.calendar import CalendarOperationsMixin
from outlook_mcp.mcp_tools import ToolSpec

TOOLS = ("create_event", "update_event", "delete_event", "delete_events", "respond_to_invite", "respond_to_invites")
_TARGET: contextvars.ContextVar[str | None] = contextvars.ContextVar("ews_gate_calendar_target", default=None)
_MAILBOX_HELP = ("Another mailbox whose calendar you have write access to (delegate or Full Access); "
                 "default: your own. Not combinable with calendar_id.")


def install() -> None:
    """Teach the backend to follow _TARGET. Idempotent; refuses if upstream moved what it relies on."""
    if getattr(BaseEWSBackend, "_ews_gate_target_aware", False):
        return
    prop = BaseEWSBackend.__dict__.get("account")
    if not isinstance(prop, property) or not hasattr(CalendarOperationsMixin, "_calendar_folder") \
            or not hasattr(BaseEWSBackend, "_account_for"):
        raise SystemExit("ews-gate: upstream backend changed (account/_account_for/_calendar_folder); review calendar_write.py")
    own_account = prop.fget

    def account(self: Any) -> Any:
        target = _TARGET.get()
        if not target:
            return own_account(self)
        # _account_for reads self.account for the primary's config: clear the target while it does.
        token = _TARGET.set(None)
        try:
            if target.casefold() == own_account(self).primary_smtp_address.casefold():
                return own_account(self)
            return self._account_for(target)
        finally:
            _TARGET.reset(token)

    calendar_folder = CalendarOperationsMixin._calendar_folder

    def _calendar_folder(self: Any, calendar_id: str | None, mailbox: str | None = None) -> Any:
        target = _TARGET.get()
        # Only for a mailbox other than the caller's own: naming your own would open it a second time, as a separate
        # Account, and exchangelib refuses a folder from one Account for an item of the other (seen live 12-18).
        if target and not calendar_id and not mailbox \
                and target.casefold() != own_account(self).primary_smtp_address.casefold():
            mailbox = target
        return calendar_folder(self, calendar_id, mailbox)

    account_for = BaseEWSBackend._account_for

    def _account_for(self: Any, mailbox: str) -> Any:
        # Upstream reads self.account inside its own (non-reentrant) lock. With the target still set, that read would
        # call _account_for again and wait on the lock it holds: a call hung forever (seen live 12-18). Clear it here.
        token = _TARGET.set(None)
        try:
            return account_for(self, mailbox)
        finally:
            _TARGET.reset(token)

    BaseEWSBackend.account = property(account)
    BaseEWSBackend._account_for = _account_for
    CalendarOperationsMixin._calendar_folder = _calendar_folder
    BaseEWSBackend._ews_gate_target_aware = True


def _with_mailbox(spec: ToolSpec) -> ToolSpec:
    base = spec.request_model

    def no_both(self: Any) -> Any:
        if getattr(self, "mailbox", None) is not None and getattr(self, "calendar_id", None) is not None:
            raise ValueError("mailbox cannot be combined with calendar_id")
        return self

    model = create_model(
        base.__name__, __base__=base,
        mailbox=(EmailStr | None, Field(default=None, description=_MAILBOX_HELP)),
        __validators__={"no_both": model_validator(mode="after")(no_both)},
    )
    inner = spec.handler

    def handler(client: Any, arguments: dict[str, Any]) -> Any:
        try:
            req = model.model_validate(arguments)
        except ValidationError as exc:
            raise validation_error_from_pydantic(exc) from exc
        if req.mailbox is None:
            return inner(client, arguments)
        rest = {k: v for k, v in arguments.items() if k != "mailbox"}
        token = _TARGET.set(str(req.mailbox))
        try:
            return inner(client, rest)
        finally:
            _TARGET.reset(token)

    handler.__name__ = spec.name
    return ToolSpec(spec.name, spec.description + " (set mailbox for a calendar shared with you)", handler,
                    request_model=model, response_model=spec.response_model, read_only=spec.read_only,
                    destructive=spec.destructive, mailbox_read_only=spec.mailbox_read_only)


def apply(specs: list[ToolSpec]) -> list[ToolSpec]:
    names = {s.name for s in specs}
    missing = [t for t in TOOLS if t not in names]
    if missing:
        raise SystemExit(f"ews-gate: calendar write tools not found upstream: {missing}")
    return [_with_mailbox(s) if s.name in TOOLS else s for s in specs]
