"""Offline cases for the forwardAuth verifier (ews_gate/check.py): real JWTs, a local JWKS. Exit 1 on any failure."""
import asyncio, json, sys, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from ews_gate import check as verifier

fails = []
def check(name, ok):
    print(("ok  " if ok else "FAIL"), name)
    if not ok: fails.append(name)

key, other = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())); jwk.update(kid="k1", use="sig", alg="RS256")
class J(BaseHTTPRequestHandler):
    def do_GET(self):
        b = json.dumps({"keys": [jwk]}).encode(); self.send_response(200); self.send_header("content-type", "application/json"); self.end_headers(); self.wfile.write(b)
    def log_message(self, *a): pass
srv = HTTPServer(("127.0.0.1", 0), J); threading.Thread(target=srv.serve_forever, daemon=True).start()
ISS = "https://wick.example.net/auth"
A, B = "planner.wick.example.net", "grafana.wick.example.net"
RAW = {"issuer": ISS, "jwks_uri": f"http://127.0.0.1:{srv.server_port}/jwks.json",
       "resources": [f"https://{A}/mcp", f"https://{B}/mcp"], "groups": ["admins"]}
app = verifier.load(RAW)

def tok(k=key, **over):
    c = {"iss": ISS, "aud": [f"https://{A}/mcp"], "exp": int(time.time()) + 600, "sub": "u1", "email": "me@example.net", "groups": ["admins"]}
    c.update(over)
    return jwt.encode({a: b for a, b in c.items() if b is not None}, k, algorithm="RS256", headers={"kid": "k1"})

def call(path, *headers, method="GET"):
    out = []
    async def send(m): out.append(m)
    async def receive(): return {"type": "http.request", "body": b""}
    scope = {"type": "http", "path": path, "method": method, "headers": [(k.encode(), v.encode()) for k, v in headers]}
    asyncio.run(app(scope, receive, send))
    return out[0]["status"], dict(out[0]["headers"]), out[1]["body"]
def ask(token=None, host=A, *extra):
    # as Traefik asks: its own Host, the caller's in X-Forwarded-Host
    h = [("host", "mcp-check.mcp-check.svc.cluster.local:8080")]
    if host is not None: h.append(("x-forwarded-host", host))
    if token is not None: h.append(("authorization", f"Bearer {token}"))
    return call("/check", *h, *extra)
def refused(r, host=A):
    want = f'Bearer resource_metadata="https://{host}/.well-known/oauth-protected-resource/mcp"'.encode()
    return r[0] == 401 and r[1].get(b"www-authenticate") == want

check("valid token -> 200", ask(tok())[0] == 200)
check("host with a port and capitals is the same host", ask(tok(), A.upper() + ":443")[0] == 200)
check("no token -> 401 pointing at this host's metadata", refused(ask()))
check("the other host's 401 points at its own metadata", refused(ask(host=B), B))
check("wrong audience", refused(ask(tok(aud=["claude-mcp"]))))
check("a token for one host is refused at the other", refused(ask(tok(), B), B))
check("a token for both opens both", all(ask(tok(aud=[f"https://{A}/mcp", f"https://{B}/mcp"]), h)[0] == 200 for h in (A, B)))
check("wrong group", refused(ask(tok(groups=["friends"]))))
check("no groups", refused(ask(tok(groups=None))))
check("expired", refused(ask(tok(exp=int(time.time()) - 120))))
check("wrong issuer", refused(ask(tok(iss="https://evil.example/auth"))))
check("signed by another key", refused(ask(tok(k=other))))
check("garbage, and a scheme that isn't Bearer", refused(ask("nope")) and refused(ask(None, A, ("authorization", "Basic " + tok()))))
check("two Authorization headers, one good", refused(ask(tok(), A, ("authorization", "Bearer x"))))
check("unknown host -> 403 even with a good token", ask(tok(), "evil.example")[0] == 403)
check("no X-Forwarded-Host -> 403", ask(tok(), None)[0] == 403)
check("two X-Forwarded-Host -> 403", ask(tok(), A, ("x-forwarded-host", B))[0] == 403)

for h in (A, B):
    st, hd, b = call("/.well-known/oauth-protected-resource/mcp", ("host", h))
    d = json.loads(b or b"{}") if st == 200 else {}
    check(f"metadata for {h.split('.')[0]}, no token needed", hd.get(b"content-type") == b"application/json" and d.get("resource") == f"https://{h}/mcp" and d.get("authorization_servers") == [ISS])
check("metadata 404 for an unknown host", call("/.well-known/oauth-protected-resource/mcp", ("host", "evil.example"))[0] == 404)
check("healthz", call("/healthz")[0] == 200)
check("anything else 404", call("/mcp", ("host", A), ("authorization", "Bearer " + tok()))[0] == 404)

# Authelia down: "try again", not "your token is bad", which could make a client throw its sign-in away
def unavailable(r): return r[0] == 503 and b"www-authenticate" not in r[1] and b"retry-after" in r[1]
class Broken(BaseHTTPRequestHandler):
    def do_GET(self):   # /500: an error status; /html: a proxy's page with status 200; /drop: the connection closes mid-answer
        if self.path == "/500": self.send_error(500); return
        self.send_response(200); self.send_header("content-length", "9" if self.path == "/html" else "900"); self.end_headers(); self.wfile.write(b"<html>no\n")
    def log_message(self, *a): pass
bad = HTTPServer(("127.0.0.1", 0), Broken); threading.Thread(target=bad.serve_forever, daemon=True).start()
warm = app
for name, uri in [("refused connection", "http://127.0.0.1:1/jwks.json")] + [(n, f"http://127.0.0.1:{bad.server_port}/{n}") for n in ("500", "html", "drop")]:
    app = verifier.load({**RAW, "jwks_uri": uri})
    check(f"keys unreachable ({name}) -> 503, no sign-in challenge", unavailable(ask(tok())))
    check(f"keys unreachable ({name}): no token and garbage are still 401", refused(ask()) and refused(ask("nope")))
app = warm
srv.shutdown(); srv.server_close()
check("keys already cached: Authelia down changes nothing", ask(tok())[0] == 200 and refused(ask(tok(exp=1))))

def refuses(**over):
    try: verifier.load({**RAW, **over})
    except SystemExit: return True
    return False
check("config: no groups, no resources, or one host twice is refused",
      refuses(groups=[]) and refuses(resources=[]) and refuses(resources=[f"https://{A}/mcp", f"https://{A}/other"]))
print("all passed" if not fails else f"{len(fails)} failed"); sys.exit(1 if fails else 0)
