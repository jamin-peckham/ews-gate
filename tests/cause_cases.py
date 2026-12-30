"""Offline: a tool error whose __cause__ chain is a cycle must return, not spin. Exit 1 on any failure."""
import os
import sys
import threading
from types import SimpleNamespace as NS
from unittest import mock

from exchangelib.errors import ErrorNameResolutionNoResults
from outlook_mcp.exchange_client import contacts
from outlook_mcp.tool_specs import TOOL_SPECS

from ews_gate.app import SpecRegistry
from ews_gate.causes import apply, break_cycle

fails = []


def check(name, ok):
    print(("ok  " if ok else "FAIL"), name)
    if not ok:
        fails.append(name)


def call(specs, client, tool, args, wait=5):
    """The registry's answer, or None if it is still running after `wait` seconds."""
    out = []
    t = threading.Thread(target=lambda: out.append(SpecRegistry(client, specs).call(tool, args)), daemon=True)
    t.start()
    t.join(wait)
    return out[0] if out else None


# Upstream's real search_contacts, against a directory that knows nobody by that name.
Mixin = next(c for c in vars(contacts).values() if isinstance(c, type) and "search_contacts" in vars(c))
backend = object.__new__(type("B", (Mixin,), {"account": NS(protocol=None)}))
client = NS(search_contacts=backend.search_contacts)
args = {"query": "nobody", "source": "gal"}
with mock.patch.object(contacts, "ResolveNames",
                       lambda protocol: NS(call=lambda **k: [ErrorNameResolutionNoResults("none")])):
    if "--red" in sys.argv:
        check("without the fix it spins", call(list(TOOL_SPECS), client, "search_contacts", args) is None)
    else:
        got = call(apply(list(TOOL_SPECS)), client, "search_contacts", args)
        check("no-match contact search returns an error", got is not None and got[1] is True
              and got[0].get("error") == "exchange_error")

a, b, c = ValueError("a"), ValueError("b"), ValueError("c")
a.__cause__, b.__cause__, c.__cause__ = b, c, b
break_cycle(a)
check("longer cycle is cut, chain kept", a.__cause__ is b and b.__cause__ is c and c.__cause__ is None)
a, b = ValueError("a"), ValueError("b")
a.__cause__ = b
break_cycle(a)
check("plain chain untouched", a.__cause__ is b and b.__cause__ is None)

sys.stdout.flush()
os._exit(1 if fails else 0)   # a spinning worker would block a normal exit
