"""Offline cases for list_aliases: the merge, with both lookups faked. Exit 1 on any failure."""
import sys
from types import SimpleNamespace as NS
from ews_gate import aliases
from ews_gate.files import assert_no_paths

fails = []
def check(name, ok):
    print(("ok  " if ok else "FAIL"), name)
    if not ok: fails.append(name)

client = NS(backend=NS(account=NS(primary_smtp_address="me@wick-mail.net")), _retry_read=lambda f: f())
spec = aliases.alias_specs(client)[0]
check("read-only tool", spec.read_only); assert_no_paths([spec]); check("no server paths", True)
check("smtp: prefix stripped, X500 dropped", aliases._smtp("smtp:a@b.net") == "a@b.net" and aliases._smtp("/o=X/cn=y") is None)

def run(resolve, persona, args=None):
    aliases._via_resolve = resolve; aliases._via_persona = persona
    return spec.handler(client, args or {})

three = lambda a, t: ("me@wick-mail.net", ["me@wick-mail.net", "Health@wick-mail.net", "music@wick-mail.net", "ai03@wick-mail.net"])
r = run(three, lambda a, t: ["ME@wick-mail.net", "health@wick-mail.net", "music@wick-mail.net", "ai03@wick-mail.net", "ai01@wick-mail.net"])
check("merged, primary left out, no case duplicates", [x.lower() for x in r["aliases"]] == ["ai01@wick-mail.net", "ai03@wick-mail.net", "health@wick-mail.net", "music@wick-mail.net"])
check("persona gave four: complete", r["maybe_more"] is False)
def boom(a, t): raise RuntimeError("no")
r = run(three, boom)
check("persona failed: still answers, says maybe more", r["maybe_more"] is True and r["sources"]["directory_persona"].startswith("failed") and len(r["aliases"]) == 3)
r = run(lambda a, t: ("x@wick-mail.net", ["x@wick-mail.net"]), lambda a, t: [], {"mailbox": "x@wick-mail.net"})
check("someone with no aliases: empty, not maybe", r["aliases"] == [] and r["maybe_more"] is False and r["mailbox"] == "x@wick-mail.net")
try:
    run(boom, boom); check("both failed: error", False)
except Exception as e:
    check("both failed: error", getattr(e, "code", "") == "exchange_error")
print("all passed" if not fails else f"{len(fails)} failed", len(fails)); sys.exit(1 if fails else 0)
