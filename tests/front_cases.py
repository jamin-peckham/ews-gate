# Front (Pomerium assertion) identity cases; no Exchange needed. Run inside the image: python tests/front_cases.py
import asyncio, json, time, jwt, httpx, tempfile, os, threading, logging
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization as S
import uvicorn
k = ec.generate_private_key(ec.SECP256R1()); other = ec.generate_private_key(ec.SECP256R1())
pub = k.public_key().public_bytes(S.Encoding.PEM, S.PublicFormat.SubjectPublicKeyInfo).decode()
cfg = f'''
[exchange]
EXCHANGE_SERVER = "https://exchange.invalid/EWS/Exchange.asmx"
[front]
public_key_pem = """{pub}"""
audiences = ["ews-proto.example.net"]
[[denizen]]
name = "alice"
username = "alice@x.invalid"
email = "Alice@X.invalid"
token_sha256 = "{'a'*64}"
password_env = "PW"
[[denizen]]
name = "bob"
username = "bob@x.invalid"
email = "bob@x.invalid"
front_emails = ["Me@Bob.invalid"]
token_sha256 = "{'b'*64}"
password_env = "PW"
'''
os.environ["PW"]="x"; d=tempfile.mkdtemp(); open(f"{d}/g.toml","w").write(cfg); os.environ["EWS_GATE_DATA"]=d+"/data"
from ews_gate.app import build_gate
gate = build_gate(f"{d}/g.toml")
logs=[]; h=logging.Handler(); h.emit=lambda r: logs.append(r.getMessage()); logging.getLogger("ews_gate").addHandler(h); logging.getLogger("ews_gate").setLevel(logging.INFO)
threading.Thread(target=lambda: uvicorn.run(gate, host="127.0.0.1", port=18090, log_level="error"), daemon=True).start(); time.sleep(2)
def tok(key=k, aud="ews-proto.example.net", exp=300, email="alice@x.invalid"):
    return jwt.encode({"email": email, "aud": aud, "exp": int(time.time())+exp, "sub": "u1"}, key, algorithm="ES256")
INIT={"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"t","version":"0"}}}
H={"accept":"application/json, text/event-stream","content-type":"application/json"}
def call(extra):
    logs.clear(); r=httpx.post("http://127.0.0.1:18090/mcp", json=INIT, headers={**H, **extra}); return r.status_code, [l for l in logs if "denizen=" in l]
cases = {
 "valid alice": {"x-pomerium-jwt-assertion": tok()},
 "bob via front_emails (case)": {"x-pomerium-jwt-assertion": tok(email="ME@bob.invalid")},
 "bob's mailbox addr != front id": {"x-pomerium-jwt-assertion": tok(email="bob@x.invalid")},
 "wrong key": {"x-pomerium-jwt-assertion": tok(key=other)},
 "wrong audience": {"x-pomerium-jwt-assertion": tok(aud="evil.example.net")},
 "expired": {"x-pomerium-jwt-assertion": tok(exp=-120)},
 "unknown email": {"x-pomerium-jwt-assertion": tok(email="eve@x.invalid")},
 "bad assertion + bob's bearer": {"x-pomerium-jwt-assertion": "garbage", "authorization": "Bearer will-not-be-used"},
 "garbage": {"x-pomerium-jwt-assertion": "not.a.jwt"},
}
for n, hdr in cases.items(): print(f"{n:30s}", *call(hdr))
