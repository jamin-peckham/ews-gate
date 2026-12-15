"""Send policy and sender verdict: the gate's own rules on top of upstream's tools.

Send allow-list. A denizen with `send_allow` in the config may only make mail
leave their mailbox toward those addresses ("a@b.net") or domains ("@b.net").
Every tool that can put mail on the wire is checked against the recipients it
would really reach, before upstream runs it:

    send_email                to, cc, bcc, reply_to, mentions; no from_mailbox (send-as)
    reply_email               the original's From and Reply-To (+ its To/Cc on reply_all),
                              additional_to/cc, mentions
    forward_email             to
    send_draft                the draft's to, cc, bcc
    create_event              attendees (invites go out)
    update_event              add_attendees, and the existing attendees unless send_updates="none"
    delete_event(s)           the event's attendees, unless notify_attendees is false
    respond_to_invite(s)      the organizer
    create_inbox_rule         actions.forward_to
    update_inbox_rule         the rule's forward_to, when it is being enabled
    set_out_of_office         refused unless external_audience is "none" (auto-replies to strangers)

Drafts can be written to anyone; nothing leaves until send_draft. A denizen
without `send_allow` (a human signing in through the front) is not restricted.
Every send that passes is logged with its recipient domains, never addresses.

Sender verdict. get_email results gain `sender_auth`: Exchange's own
X-MS-Exchange-Organization-AuthAs header. "Internal" means a mailbox on this
server that logged in; "Anonymous" means it came from outside and anyone could
have written the From line.

Sender. A delegate with Send on Behalf leaves two names on a message: From is
the principal, Sender is the account that really sent it, and both are Internal.
Upstream returns only From, so get_email also gains `sender`, set when it differs
from From and null when they are the same. If it can't be read, get_email fails
rather than let a delegate's note pass as the principal's own.
"""
from __future__ import annotations

import dataclasses
import logging
from email.utils import getaddresses
from typing import Any, Callable, Iterable

from exchangelib import Message
from outlook_mcp import models
from outlook_mcp.errors import APIError

log = logging.getLogger("ews_gate")
AUTH_HEADER = "x-ms-exchange-organization-authas"


class EmailWithAuth(models.EmailFull):
    #: Exchange's verdict on the sender: "Internal", "Anonymous", or "unknown".
    sender_auth: str = "unknown"
    #: Who really sent it, when that is not `from` (Send on Behalf); null when they are the same.
    sender: models.EmailAddress | None = None


def _addrs(value: Any) -> list[str]:
    """Addresses in a tool argument, however it arrived. Anything unreadable is refused,
    since upstream might still coerce it into a recipient."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise APIError("send_refused", "recipient field is not a list of addresses")
    out = []
    for v in value:
        if isinstance(v, dict):  # mentions, EmailAddress, Attendee
            v = v.get("email")
        if not isinstance(v, str) or "@" not in v:
            raise APIError("send_refused", "recipient field holds something that is not an address")
        out.append(v.strip().lower())
    return out


def _header_addrs(headers: dict[str, str], name: str) -> list[str]:
    vals = [v for k, v in headers.items() if k.lower() == name]
    return [a.lower() for _, a in getaddresses(vals) if a]


def _model(obj: Any) -> dict:
    return obj.model_dump(by_alias=True) if hasattr(obj, "model_dump") else dict(obj)


class SendPolicy:
    def __init__(self, name: str, allow: Iterable[str] | None) -> None:
        self.name = name
        self.allow = None if allow is None else tuple(a.strip().lower() for a in allow)
        self._self: set[str] | None = None

    def permits(self, addr: str) -> bool:
        if self.allow is None:
            return True
        addr = addr.lower()
        return addr in self.allow or ("@" + addr.rsplit("@", 1)[-1]) in self.allow

    def _own(self, client: Any) -> set[str]:
        if self._self is None:
            info = client.get_mailbox_info()
            self._self = {str(info.email_address).lower()}
        return self._self

    def check(self, client: Any, tool: str, recipients: list[str]) -> None:
        if self.allow is not None:
            refused = {r for r in recipients if not self.permits(r)}
            if refused:  # replying to one's own message reaches oneself; look that up only when it matters
                refused = sorted(refused - self._own(client))
            if refused:
                log.warning("denizen=%s tool=%s send=refused count=%d", self.name, tool, len(refused))
                raise APIError(
                    "send_refused",
                    f"{len(refused)} recipient(s) are not on this denizen's send allow-list: "
                    + ", ".join(refused)
                    + ". Ask the Mayor to add them to the gate's config.",
                )
        domains = sorted({r.rsplit("@", 1)[-1] for r in recipients})
        log.info("denizen=%s tool=%s send=ok recipients=%d domains=%s",
                 self.name, tool, len(recipients), ",".join(domains) or "-")

    # --- recipients each sending tool would really reach -------------------------------

    def _email(self, client: Any, item_id: str) -> dict:
        return _model(client.get_email(models.GetEmailRequest(id=item_id, include_headers=True)))

    def _event(self, client: Any, a: dict, event_id: str) -> dict:
        req = {"id": event_id}
        if a.get("calendar_id"):
            req["calendar_id"] = a["calendar_id"]
        return _model(client.get_event(models.GetEventRequest(**req)))

    def recipients(self, client: Any, tool: str, a: dict) -> list[str] | None:
        """The addresses a call would reach, or None if the tool sends nothing."""
        if tool == "send_email":
            if a.get("from_mailbox") and self.allow is not None:
                raise APIError("send_refused", "from_mailbox (send-as) is not allowed for this denizen")
            return (_addrs(a.get("to")) + _addrs(a.get("cc")) + _addrs(a.get("bcc"))
                    + _addrs(a.get("reply_to")) + _addrs(a.get("mentions")))
        if tool == "reply_email":
            orig = self._email(client, a["id"])
            hdrs = orig.get("headers") or {}
            out = _addrs([orig["from"]]) + _header_addrs(hdrs, "reply-to")
            if a.get("reply_all"):
                out += _addrs(orig.get("to")) + _addrs(orig.get("cc"))
            return out + _addrs(a.get("additional_to")) + _addrs(a.get("additional_cc")) + _addrs(a.get("mentions"))
        if tool == "forward_email":
            return _addrs(a.get("to"))
        if tool == "send_draft":
            d = self._email(client, a["id"])
            return _addrs(d.get("to")) + _addrs(d.get("cc")) + _addrs(d.get("bcc"))
        if tool == "create_event":
            return _addrs(a.get("attendees"))
        if tool == "update_event":
            out = _addrs(a.get("add_attendees"))
            if a.get("send_updates", "all") != "none":
                out += _addrs(self._event(client, a, a["id"]).get("attendees"))
            return out
        if tool in ("delete_event", "delete_events"):
            if a.get("notify_attendees", True) is False:
                return None
            ids = a.get("ids") or [a.get("id")]
            out: list[str] = []
            for i in ids:
                out += _addrs(self._event(client, a, i).get("attendees"))
            return out
        if tool in ("respond_to_invite", "respond_to_invites"):
            ids = a.get("ids") or [a.get("id")]
            return [r for i in ids for r in _addrs([self._event(client, a, i).get("organizer")])]
        if tool == "create_inbox_rule":
            return _addrs((a.get("actions") or {}).get("forward_to"))
        if tool == "update_inbox_rule":
            if a.get("is_enabled") is not True:
                return None
            for rule in client.list_inbox_rules():
                r = _model(rule)
                if r.get("id") == a.get("id"):
                    return _addrs((r.get("actions") or {}).get("forward_to")) or None
            return None
        if tool == "set_out_of_office":
            if self.allow is not None and a.get("state") != "disabled" and a.get("external_audience", "all") != "none":
                raise APIError("send_refused", "out-of-office replies to outside senders are not allowed for "
                               "this denizen; set external_audience to \"none\"")
            return None
        return None

    def wrap(self, spec: Any) -> Any:
        inner: Callable = spec.handler

        def guarded(client: Any, arguments: dict[str, Any]) -> Any:
            rcpts = self.recipients(client, spec.name, dict(arguments or {}))
            if rcpts is not None:
                self.check(client, spec.name, rcpts)
            return inner(client, arguments)

        return dataclasses.replace(spec, handler=guarded)


SENDING = {"send_email", "reply_email", "forward_email", "send_draft", "create_event", "update_event",
           "delete_event", "delete_events", "respond_to_invite", "respond_to_invites",
           "create_inbox_rule", "update_inbox_rule", "set_out_of_office"}


def _other_sender(client: Any, item_id: str, from_: dict[str, Any] | None) -> dict[str, Any] | None:
    """The message's Sender when it is not its From. One small extra fetch: upstream drops the field."""
    item = client.backend._fetch_item(item_id, expected_type=Message, only_fields=("author", "sender"))
    sender = getattr(item, "sender", None)
    email = getattr(sender, "email_address", None)
    if not email or email.casefold() == str((from_ or {}).get("email", "")).casefold():
        return None
    return {"email": email, "name": getattr(sender, "name", None)}


def with_verdict(spec: Any) -> Any:
    """get_email returns Exchange's sender verdict and any other Sender; headers still only when asked for."""
    inner: Callable = spec.handler

    def handler(client: Any, arguments: dict[str, Any]) -> Any:
        args = dict(arguments or {})
        wanted = bool(args.get("include_headers"))
        args["include_headers"] = True
        result = inner(client, args)
        hdrs = result.get("headers") or {}
        verdict = next((v.strip() for k, v in hdrs.items() if k.lower() == AUTH_HEADER), "unknown")
        result["sender_auth"] = verdict
        result["sender"] = _other_sender(client, result["id"], result.get("from"))
        if not wanted:
            result["headers"] = {}
        return result

    return dataclasses.replace(
        spec, handler=handler, response_model=EmailWithAuth,
        description=spec.description + ". sender_auth is Exchange's verdict on the sender: "
        "\"Internal\" (a mailbox on this server that logged in) or \"Anonymous\" (from outside; "
        "anyone could have written the From line). sender is set when someone else sent it on behalf of "
        "from: then it is the sender's word, not from's.",
    )


#: Write tools that change only the mailbox itself and put nothing on the wire.
#: Drafts are here: they can name anyone, but nothing leaves until send_draft.
QUIET = {"add_attachment", "categorize_email", "categorize_emails", "copy_email", "copy_emails",
         "create_contact", "create_draft", "create_folder", "create_reply_draft", "delete_attachment",
         "delete_contact", "delete_email", "delete_emails", "delete_folder", "delete_inbox_rule",
         "get_attachment", "mark_email", "mark_emails", "move_email", "move_emails", "rename_folder",
         "update_contact", "update_draft",
         "create_task", "update_task", "complete_task"}   # the gate's own (tasks.py): no task assignment, so nothing is mailed


def apply(specs: list[Any], policy: SendPolicy) -> list[Any]:
    names = {s.name for s in specs}
    missing = SENDING - names
    if missing:  # upstream renamed something: fail closed rather than leave a send path unchecked
        raise SystemExit(f"ews-gate: sending tools not found upstream: {sorted(missing)}")
    unknown = sorted(s.name for s in specs if not s.read_only and s.name not in SENDING | QUIET)
    if unknown:  # a new write tool upstream: someone must decide whether it sends before it is served
        raise SystemExit(f"ews-gate: unclassified write tools (add to SENDING or QUIET): {unknown}")
    out = []
    for s in specs:
        if s.name in SENDING:
            s = policy.wrap(s)
        elif s.name == "get_email":
            s = with_verdict(s)
        out.append(s)
    return out
