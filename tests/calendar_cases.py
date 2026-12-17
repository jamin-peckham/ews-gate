"""Offline cases for another mailbox's calendar: real exchangelib, canned Exchange answers. Exit 1 on any failure.
`calendar_cases.py upstream` runs without the gate's fix (red while upstream still has the bug)."""
import sys
from lxml import etree

from exchangelib import Account, Configuration, Credentials, DELEGATE
from exchangelib.errors import ErrorAccessDenied
from exchangelib.folders import Calendar
from exchangelib.services import GetFolder
from exchangelib.version import EXCHANGE_2016, Version
from outlook_mcp.errors import PermissionDeniedError
from outlook_mcp.exchange_client.calendar import CalendarOperationsMixin

if sys.argv[1:] != ["upstream"]:
    from ews_gate.shared_calendar import install
    install()

NSP = "http://schemas.microsoft.com/exchange/services/2006/types"
XML = (f'<t:CalendarFolder xmlns:t="{NSP}"><t:FolderId Id="CAL1" ChangeKey="K"/><t:ParentFolderId Id="P"/>'
       '<t:FolderClass>IPF.Appointment</t:FolderClass><t:DisplayName>Kalender</t:DisplayName></t:CalendarFolder>')
fails, asked = [], []


def check(name, ok):
    print(("ok  " if ok else "FAIL"), name)
    if not ok:
        fails.append(name)


account = Account("shared@wick.test", autodiscover=False, access_type=DELEGATE, config=Configuration(
    service_endpoint="https://ews.invalid/EWS/Exchange.asmx", auth_type="NTLM",
    credentials=Credentials("bot", "x"), version=Version(EXCHANGE_2016)))


class Backend:
    _shared_calendar_folder = CalendarOperationsMixin._shared_calendar_folder

    def _account_for(self, mailbox):
        return account

    def _map_exception(self, exc):
        return PermissionDeniedError("denied") if isinstance(exc, ErrorAccessDenied) else exc


def answer(elem):
    def fake(self, payload_func, items, **kw):
        items = list(items)
        asked.append([getattr(i, "_distinguished_id", None) or i for i in items])
        yield elem
    GetFolder._chunked_get_elements = fake


def resolve(elem):
    answer(elem)
    try:
        return Backend()._shared_calendar_folder("shared@wick.test")
    except Exception as e:  # noqa: BLE001
        return e


f = resolve(etree.fromstring(XML))
check(f"a granted calendar resolves ({type(f).__name__}: {f if isinstance(f, Exception) else f.name})",
      isinstance(f, Calendar) and f.id == "CAL1" and f.account is account)
check("only one folder was asked for, the calendar of that mailbox",
      len(asked) == 1 and [(i.id, i.mailbox.email_address) for i in asked[0]] == [("calendar", "shared@wick.test")])
e = resolve(ErrorAccessDenied("no"))
check("a refusal still maps to PermissionDeniedError (upstream then falls back to free/busy)",
      isinstance(e, PermissionDeniedError))
sys.exit(1 if fails else 0)
