"""Offline cases for writing to another mailbox's calendar: fake backend, upstream's own handlers. Exit 1 on any failure."""
import sys, threading
from types import SimpleNamespace as NS

from outlook_mcp.exchange_client.base import BaseEWSBackend
from outlook_mcp.exchange_client.calendar import CalendarOperationsMixin
from outlook_mcp.tool_specs import TOOL_SPECS

from ews_gate import calendar_write
from ews_gate.files import assert_no_paths, bytes_only

fails = []
def check(name, ok):
    print(("ok  " if ok else "FAIL"), name)
    if not ok: fails.append(name)

# upstream's _account_for, stood in by the fake below (taken before install wraps it)
BaseEWSBackend._account_for = lambda self, mailbox: self._upstream_account_for(mailbox)
calendar_write.install(); calendar_write.install()   # twice: idempotent
OWN, OTHER = NS(primary_smtp_address="me@wick-mail.net", calendar="own-cal"), NS(primary_smtp_address="bub@wick-mail.net")

LOCK = threading.Lock()   # upstream's _other_accounts_lock: not reentrant

class Backend(CalendarOperationsMixin, BaseEWSBackend):
    def __init__(self):
        self._account = OWN; self.settings = NS(exchange_timezone_fallback=None); self.seen = []
    def _upstream_account_for(self, mailbox):
        # upstream: takes its lock, then reads self.account inside it
        if not LOCK.acquire(timeout=2):
            raise RuntimeError("deadlock: _account_for re-entered under its own lock")
        try:
            assert self.account is OWN, "primary lookup saw the override"
        # upstream builds a separate Account even for the caller's own address
            return OTHER if mailbox.casefold().startswith("bub@") else NS(primary_smtp_address=mailbox, calendar="own-cal-again")
        finally:
            LOCK.release()
    def _shared_calendar_folder(self, mailbox):
        self._account_for(mailbox)   # as the gate's shared_calendar.py does, while the target is still set
        return f"shared-cal:{mailbox}"
    def _resolve_folder(self, cid):
        return NS(folder_class="IPF.Appointment", id=cid)
    def create_event(self, request):
        self.seen.append((self.account.primary_smtp_address, self._calendar_folder(request.calendar_id)))
        return {"id": "E1", "status": "created", "subject": request.subject, "start": request.start, "end": request.end, "invite_sent": False}
    def delete_event(self, request):
        self.seen.append((self.account.primary_smtp_address, self._calendar_folder(request.calendar_id))); return {"id": request.id, "status": "deleted"}

b = Backend(); client = NS(create_event=b.create_event, delete_event=b.delete_event,
                           delete_events=lambda r: CalendarOperationsMixin.delete_events(b, r), backend=b)
base = bytes_only(list(TOOL_SPECS))
specs = {s.name: s for s in calendar_write.apply(base)}
EV = {"subject": "t", "start": "2026-12-20T10:00:00-06:00", "end": "2026-12-20T11:00:00-06:00"}

check("every write tool takes mailbox", all("mailbox" in specs[t].request_model.model_fields for t in calendar_write.TOOLS))
orig = {s.name: s for s in base}
check("every other tool untouched", all(specs[n] is orig[n] for n in specs if n not in calendar_write.TOOLS))
assert_no_paths(list(specs.values())); check("no server paths", True)

specs["create_event"].handler(client, EV)
check("no mailbox: own account, own calendar", b.seen[-1] == ("me@wick-mail.net", "own-cal"))
specs["create_event"].handler(client, {**EV, "mailbox": "bub@wick-mail.net"})
check("mailbox: other account, its shared calendar", b.seen[-1] == ("bub@wick-mail.net", "shared-cal:bub@wick-mail.net"))
check("override gone after the call", b.account is OWN)
specs["create_event"].handler(client, {**EV, "mailbox": "ME@wick-mail.net"})
check("own address as mailbox: own account and own calendar, one Account", b.seen[-1] == ("me@wick-mail.net", "own-cal"))
try:
    specs["create_event"].handler(client, {**EV, "mailbox": "bub@wick-mail.net", "calendar_id": "C"}); check("mailbox + calendar_id refused", False)
except Exception as e:
    check("mailbox + calendar_id refused", getattr(e, "code", "") == "validation_error")
try:
    specs["create_event"].handler(client, {**EV, "mailbox": "not-an-address"}); check("bad address refused", False)
except Exception as e:
    check("bad address refused", getattr(e, "code", "") == "validation_error")
b.seen.clear(); specs["delete_events"].handler(client, {"ids": ["a", "b"], "mailbox": "bub@wick-mail.net"})
check("bulk delete: every item in the other mailbox", [x[0] for x in b.seen] == ["bub@wick-mail.net"] * 2)

# a call on another thread mid-override sees its own account
seen = {}
def other_thread(): seen["acct"] = b.account.primary_smtp_address
tok = calendar_write._TARGET.set("bub@wick-mail.net")
t = threading.Thread(target=other_thread); t.start(); t.join()
inside = b.account.primary_smtp_address; calendar_write._TARGET.reset(tok)
check("override is per call, not per process", seen["acct"] == "me@wick-mail.net" and inside == "bub@wick-mail.net")

print("all passed" if not fails else f"{len(fails)} failed", len(fails)); sys.exit(1 if fails else 0)
