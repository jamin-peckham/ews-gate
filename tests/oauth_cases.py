"""Offline cases for the OAuth resource server: real JWTs, a local JWKS. Exit 1 on any failure."""
import asyncio, json, sys, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from ews_gate import oauth
from ews_gate.app import Gate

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
rs = oauth.load({"issuer": ISS, "jwks_uri": f"http://127.0.0.1:{srv.server_port}/jwks.json",
                 "resources": ["https://ews-spike.wick.example.net/mcp"], "audiences": ["claude-mcp"], "groups": ["admins"]})

def tok(k=key, kid="k1", alg="RS256", **over):
    c = {"iss": ISS, "aud": ["claude-mcp"], "exp": int(time.time()) + 600, "sub": "u1", "email": "Me@Example.net", "groups": ["admins"]}
    c.update(over); c = {a: b for a, b in c.items() if b is not None}
    return jwt.encode(c, k, algorithm=alg, headers={"kid": kid}).encode()

check("valid token: email, lowercased", rs.email(tok()) == "me@example.net")
check("wrong audience", rs.email(tok(aud=["someone-else"])) is None)
check("wrong issuer", rs.email(tok(iss="https://evil.example/auth")) is None)
check("expired", rs.email(tok(exp=int(time.time()) - 120)) is None)
check("no exp", rs.email(tok(exp=None)) is None)
check("not in a required group", rs.email(tok(groups=["friends"])) is None)
check("no email", rs.email(tok(email=None)) is None)
check("signed by another key", rs.email(tok(k=other)) is None)
pub = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
try:
    forged = jwt.encode({"iss": ISS, "aud": "claude-mcp", "exp": int(time.time()) + 600, "email": "me@example.net", "groups": ["admins"]},
                        pub, algorithm="HS256", headers={"kid": "k1"}).encode()
except Exception:   # newer PyJWT refuses to HMAC with a PEM: the attack can't even be built
    forged = None
check("HS256 with the public key as secret (alg confusion)", forged is None or rs.email(forged) is None)
check("garbage", rs.email(b"a.b.c" + b"x" * 40) is None)
m = rs.metadata("ews-spike.wick.example.net:443")
check("metadata for its host", m is not None and json.loads(m)["authorization_servers"] == [ISS] and json.loads(m)["resource"].endswith("/mcp"))
check("no metadata for another host", rs.metadata("evil.example") is None)
check("401 points to the metadata", rs.challenge("ews-spike.wick.example.net") == b'Bearer resource_metadata="https://ews-spike.wick.example.net/.well-known/oauth-protected-resource/mcp"')

# through the gate
seen = []
async def app(scope, receive, send):
    seen.append(scope["path"]); await send({"type": "http.response.start", "status": 200, "headers": []}); await send({"type": "http.response.body", "body": b"in"})
entry = ("jamin", None, app)
gate = Gate({"0" * 64: ("lichen", None, app)}, by_email={"me@example.net": entry}, oauth=rs)
def call(path, headers):
    out = []
    async def send(m): out.append(m)
    async def receive(): return {"type": "http.request", "body": b""}
    asyncio.run(gate({"type": "http", "path": path, "method": "POST", "headers": [(k.encode(), v) for k, v in headers.items()]}, receive, send))
    return out[0]["status"], dict(out[0]["headers"]), out[1]["body"]
H = {"host": b"ews-spike.wick.example.net"}
st, hd, _ = call("/mcp", {**H, "authorization": b"Bearer " + tok()})
check("gate: valid token reaches the denizen", st == 200 and seen == ["/mcp"])
st, hd, _ = call("/mcp", {**H, "authorization": b"Bearer " + tok(groups=["friends"])})
check("gate: refused token -> 401 with resource_metadata", st == 401 and b"resource_metadata" in hd[b"www-authenticate"])
st, hd, _ = call("/mcp", H)
check("gate: no token -> 401 with resource_metadata", st == 401 and b"resource_metadata" in hd[b"www-authenticate"])
st, hd, b = call("/.well-known/oauth-protected-resource/mcp", H)
check("gate: metadata served as JSON, no token needed", st == 200 and hd[b"content-type"] == b"application/json" and b"authorization_servers" in b)
st, _, _ = call("/.well-known/oauth-protected-resource/mcp", {"host": b"other.example"})
check("gate: metadata 404 for an unknown host", st == 404)
down = oauth.load({"issuer": ISS, "jwks_uri": "http://127.0.0.1:1/jwks.json", "resources": list(rs.resources), "audiences": ["claude-mcp"], "groups": ["admins"]})
gate = Gate({"0" * 64: ("lichen", None, app)}, by_email={"me@example.net": entry}, oauth=down); seen.clear()
st, hd, _ = call("/mcp", {**H, "authorization": b"Bearer " + tok()})
check("gate: keys unreachable -> 503, no challenge, nothing let in", st == 503 and b"www-authenticate" not in hd and not seen)
print("all passed" if not fails else f"{len(fails)} failed", len(fails)); sys.exit(1 if fails else 0)
