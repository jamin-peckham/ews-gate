"""Another mailbox's calendar: ask for it as a folder object, not as a bare folder id.

Upstream (74a85a5, and still at 819c2acd) hands exchangelib a DistinguishedFolderId.
exchangelib 5.6.0 sends that fine, but cannot parse the answer ("Unsupported folder
class"), so list_events, get_event and get_my_availability with `mailbox` failed
exactly when Exchange had granted access. (Refusals are parsed earlier, so free/busy
fallback worked.)

A Calendar object carrying the same id and mailbox sends the same request and parses.
Its root is a local stub, never fetched: a calendar shared on its own gives no rights
on the mailbox root. Drop this file once upstream resolves shared calendars itself.
"""
from __future__ import annotations

from typing import Any

from exchangelib import Mailbox
from exchangelib.folders import Calendar, Root, SingleFolderQuerySet
from exchangelib.properties import DistinguishedFolderId

from outlook_mcp.exchange_client.calendar import CalendarOperationsMixin


def _shared_calendar_folder(self: Any, mailbox: str) -> Any:
    account = self._account_for(mailbox)
    folder = SingleFolderQuerySet(
        account=account,
        folder=Calendar(
            root=Root(account=account),
            _distinguished_id=DistinguishedFolderId(
                id=Calendar.DISTINGUISHED_FOLDER_ID, mailbox=Mailbox(email_address=mailbox)),
        ),
    ).resolve()
    if isinstance(folder, Exception):
        raise self._map_exception(folder)
    return folder


def install() -> None:
    if not hasattr(CalendarOperationsMixin, "_shared_calendar_folder"):   # upstream moved it: look again, don't guess
        raise SystemExit("ews-gate: upstream no longer has _shared_calendar_folder; review shared_calendar.py")
    CalendarOperationsMixin._shared_calendar_folder = _shared_calendar_folder
