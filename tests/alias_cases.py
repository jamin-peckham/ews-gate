"""Offline cases for list_aliases, with ResolveNames faked. Exit 1 on any failure."""
import sys
from types import SimpleNamespace as NS
from exchangelib.errors import ErrorNameResolutionNoResults
from ews_gate import aliases
from ews_gate.files import assert_no_paths

fails = []
def check(name, ok):
    print(("ok  " if ok else "FAIL"), name)
    if not ok: fails.append(name)

client = NS(backend=NS(account=NS(primary_smtp_address="me@wick-mail.net"), _map_exception=lambda e: e), _retry_read=lambda f: f())
spec = aliases.alias_specs(client)[0]
check("read-only tool", spec.read_only); assert_no_paths([spec]); check("no server paths", True)
check("smtp: prefix stripped, X500 dropped", aliases._smtp("smtp:a@b.net") == "a@b.net" and aliases._smtp("/o=X/cn=y") is None)

D = "@wick-mail.net"
def entry(primary, *alts):
    return (NS(email_address=primary), NS(email_addresses=[NS(email=a) for a in (primary, *alts)]))
asked = []
def fake(book):
    def _resolve(account, query):
        asked.append(query)
        if query not in book: raise ErrorNameResolutionNoResults("No results were found.")
        return book[query]
    aliases._resolve = _resolve

me = entry("me"+D, "Health"+D, "music"+D, "admin"+D)
fake({"me"+D: [me], "smtp:health"+D: [me]})
r = spec.handler(client, {})
check("own mailbox: primary left out, sorted", r["primary"] == "me"+D and r["aliases"] == ["admin"+D, "Health"+D, "music"+D])
check("three back: maybe more", r["maybe_more"] is True)
asked.clear(); r = spec.handler(client, {"mailbox": "health"+D})
check("an alias resolves via smtp:", asked == ["health"+D, "smtp:health"+D] and r["primary"] == "me"+D)
fake({"bub"+D: [entry("bub"+D)]})
r = spec.handler(client, {"mailbox": "bub"+D})
check("no aliases: empty, not maybe", r["aliases"] == [] and r["maybe_more"] is False)
fake({"jam"+D: [entry("jamie"+D), entry("jam"+D, "j"+D)]})
r = spec.handler(client, {"mailbox": "jam"+D})
check("several matches: the exact one", r["primary"] == "jam"+D and r["aliases"] == ["j"+D])
fake({})
try:
    spec.handler(client, {"mailbox": "nobody"+D}); check("unknown address: not_found", False)
except Exception as e:
    check("unknown address: not_found", getattr(e, "code", "") == "not_found")
print("all passed" if not fails else f"{len(fails)} failed", len(fails)); sys.exit(1 if fails else 0)
