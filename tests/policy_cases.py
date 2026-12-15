"""Offline cases for the send policy: a fake client, every sending tool. Exit 1 on any failure."""
import sys
from types import SimpleNamespace as NS

from outlook_mcp import models
from outlook_mcp.errors import APIError
from outlook_mcp.tool_specs import TOOL_SPECS

from ews_gate.files import bytes_only
from ews_gate.policy import SendPolicy, apply

SELF = "bot@wick.test"


def fetch_sender(item_id, expected_type=None, only_fields=None):
    if item_id == "sender-fails":
        raise APIError("exchange_unavailable", "down")
    who = {"behalf": "heron@wick.test", "same": "Jamin@Wick.test"}.get(item_id)
    return NS(sender=NS(email_address=who, name="H") if who else None)


class Fake:
    backend = NS(_fetch_item=fetch_sender)

    def get_mailbox_info(self):
        return NS(email_address=SELF)

    def get_email(self, req):
        base = {"id": req.id, "subject": "s", "from": {"email": "jamin@wick.test"}, "date": "2026-11-29T00:00:00Z",
                "is_read": True, "to": [{"email": SELF}], "cc": [], "bcc": [], "headers": {}}
        if req.id == "phish":
            base["from"] = {"email": "jamin@wick.test"}
            base["headers"] = {"Reply-To": "Evil <evil@bad.test>", "X-MS-Exchange-Organization-AuthAs": "Anonymous"}
        if req.id == "group":
            base["cc"] = [{"email": "stranger@bad.test"}]
        if req.id == "draft-bad":
            base["bcc"] = [{"email": "evil@bad.test"}]
        if req.id in ("internal", "behalf"):
            base["headers"] = {"X-MS-Exchange-Organization-AuthAs": "Internal", "Received": "x"}
        return models.EmailFull.model_validate(base)

    def get_event(self, req):
        org = "evil@bad.test" if req.id == "ext" else "jamin@wick.test"
        att = [{"email": "evil@bad.test"}] if req.id == "ext" else [{"email": "jamin@wick.test"}]
        return NS(model_dump=lambda by_alias=True: {"organizer": {"email": org}, "attendees": att})

    def list_inbox_rules(self):
        return [NS(model_dump=lambda by_alias=True: {"id": "r1", "actions": {"forward_to": ["evil@bad.test"]}}),
                NS(model_dump=lambda by_alias=True: {"id": "r2", "actions": {"forward_to": []}})]


calls = []
specs = []
for s in bytes_only(list(TOOL_SPECS)):
    specs.append(s.__class__(**{**s.__dict__, "handler": (lambda n: lambda c, a: calls.append(n) or {"ok": n})(s.name)})
                 if s.name != "get_email" else s)
pol = SendPolicy("bot", ["jamin@wick.test", "@ok.test"])
wrapped = {s.name: s for s in apply(specs, pol)}
open_ = {s.name: s for s in apply(specs, SendPolicy("human", None))}

CASES = [  # (tool, args, should_pass)
    ("send_email", {"to": ["jamin@wick.test"], "subject": "x", "body": "b"}, True),
    ("send_email", {"to": ["JAMIN@wick.test"], "subject": "x", "body": "b"}, True),
    ("send_email", {"to": ["any@ok.test"], "subject": "x", "body": "b"}, True),
    ("send_email", {"to": ["any@sub.ok.test"], "subject": "x", "body": "b"}, False),
    ("send_email", {"to": ["jamin@wick.test"], "bcc": ["evil@bad.test"], "subject": "x", "body": "b"}, False),
    ("send_email", {"to": ["jamin@wick.test"], "reply_to": "evil@bad.test", "subject": "x", "body": "b"}, False),
    ("send_email", {"to": "evil@bad.test", "subject": "x", "body": "b"}, False),
    ("send_email", {"to": ["jamin@wick.test"], "from_mailbox": "jamin@wick.test", "subject": "x", "body": "b"}, False),
    ("send_email", {"to": ["jamin@wick.test"], "subject": "x", "body": "@k",
                    "mentions": [{"key": "k", "email": "evil@bad.test", "display_name": "E"}]}, False),
    ("send_email", {"to": [{"email": 5}], "subject": "x", "body": "b"}, False),
    ("reply_email", {"id": "plain", "body": "b"}, True),
    ("reply_email", {"id": "phish", "body": "b"}, False),
    ("reply_email", {"id": "group", "body": "b"}, True),
    ("reply_email", {"id": "group", "body": "b", "reply_all": True}, False),
    ("reply_email", {"id": "plain", "body": "b", "additional_cc": ["evil@bad.test"]}, False),
    ("forward_email", {"id": "plain", "to": ["evil@bad.test"]}, False),
    ("forward_email", {"id": "plain", "to": ["jamin@wick.test"]}, True),
    ("send_draft", {"id": "draft-ok"}, True),
    ("send_draft", {"id": "draft-bad"}, False),
    ("create_draft", {"to": ["evil@bad.test"], "subject": "x", "body": "b"}, True),
    ("create_event", {"subject": "m", "start": "2026-12-01T10:00:00Z", "end": "2026-12-01T11:00:00Z",
                      "attendees": ["evil@bad.test"]}, False),
    ("create_event", {"subject": "m", "start": "2026-12-01T10:00:00Z", "end": "2026-12-01T11:00:00Z"}, True),
    ("update_event", {"id": "ext", "subject": "x"}, False),
    ("update_event", {"id": "ext", "subject": "x", "send_updates": "none"}, True),
    ("update_event", {"id": "in", "add_attendees": ["any@ok.test"]}, True),
    ("delete_event", {"id": "ext"}, False),
    ("delete_event", {"id": "ext", "notify_attendees": False}, True),
    ("delete_events", {"ids": ["in", "ext"]}, False),
    ("respond_to_invite", {"id": "ext", "response": "accept"}, False),
    ("respond_to_invites", {"ids": ["in"], "response": "decline"}, True),
    ("create_inbox_rule", {"display_name": "f", "conditions": {}, "actions": {"forward_to": ["evil@bad.test"]}}, False),
    ("create_inbox_rule", {"display_name": "f", "conditions": {}, "actions": {"move_to_folder": "x"}}, True),
    ("update_inbox_rule", {"id": "r1", "is_enabled": True}, False),
    ("update_inbox_rule", {"id": "r1", "is_enabled": False}, True),
    ("update_inbox_rule", {"id": "r2", "is_enabled": True}, True),
    ("set_out_of_office", {"state": "enabled", "internal_reply": "away"}, False),
    ("set_out_of_office", {"state": "enabled", "external_audience": "none", "internal_reply": "away"}, True),
    ("set_out_of_office", {"state": "disabled"}, True),
]

fail = 0
c = Fake()
for tool, args, ok in CASES:
    calls.clear()
    try:
        wrapped[tool].handler(c, args)
        got = True
    except APIError as e:
        got = False
        if e.code != "send_refused":
            print(f"  (other error {e.code})")
    ran = bool(calls)
    good = got == ok and ran == ok
    fail += not good
    print(("ok  " if good else "FAIL"), tool, "pass" if ok else "refuse", args.get("id") or args.get("to") or "")

# Unrestricted denizen passes everything that the restricted one refused, except unreadable input.
for tool, args, ok in CASES:
    if not ok and tool != "send_email" or (tool == "send_email" and "from_mailbox" in args):
        try:
            open_[tool].handler(c, args); good = True
        except APIError:
            good = False
        fail += not good
        print(("ok  " if good else "FAIL"), "unrestricted", tool)

# Verdict on get_email; headers hidden unless asked for.
ge = wrapped["get_email"].handler
r = ge(c, {"id": "internal"})
fail += not (r["sender_auth"] == "Internal" and r["headers"] == {})
r = ge(c, {"id": "phish", "include_headers": True})
fail += not (r["sender_auth"] == "Anonymous" and r["headers"])
r = ge(c, {"id": "plain"})
fail += not (r["sender_auth"] == "unknown")

# Send on Behalf: both names are Internal, so a different Sender must show; the same one (any case) must not.
r = ge(c, {"id": "behalf"})
fail += not (r["sender_auth"] == "Internal" and r["from"]["email"] == "jamin@wick.test"
             and r["sender"]["email"] == "heron@wick.test")
fail += not (wrapped["get_email"].response_model.model_validate(r).sender.email == "heron@wick.test")
for same in ("same", "plain"):
    fail += ge(c, {"id": same})["sender"] is not None
try:  # unreadable sender: no answer, never a message that looks like the principal's own
    ge(c, {"id": "sender-fails"}); fail += 1
except APIError:
    pass
print("verdict cases done")
print("FAILED" if fail else "all passed", fail)
sys.exit(1 if fail else 0)
