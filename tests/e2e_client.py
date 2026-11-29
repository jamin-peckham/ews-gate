# End-to-end check against a running gate (see README). Needs /t/tl.json (a real denizen token) and /t/tg.json (a ghost denizen).
# Writes one draft with an attachment in the real mailbox and hard-deletes it.
import asyncio, base64, json, sys, os, httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
URL = "http://127.0.0.1:18080/mcp"
tok = lambda f: json.load(open(f))["token"]
TL, TG = tok("/t/tl.json"), tok("/t/tg.json")
def res(r): return json.loads(r.content[0].text), r.isError
async def session(token, fn):
    async with streamablehttp_client(URL, headers={"Authorization": f"Bearer {token}"}) as (rd, wr, sid):
        async with ClientSession(rd, wr) as s:
            await s.initialize(); return await fn(s, sid())
async def main():
    out = {}
    r = httpx.post(URL, json={}, headers={"Authorization": "Bearer nope"}); out["bad_token"] = r.status_code
    r = httpx.post(URL, json={}); out["no_token"] = r.status_code
    async def lichen(s, sid):
        tools = await s.list_tools()
        names = {t.name: t for t in tools.tools}
        send_schema = json.dumps(names["send_email"].inputSchema)
        info, err = res(await s.call_tool("get_mailbox_info", {}))
        folders, ferr = res(await s.call_tool("list_folders", {}))
        payload = os.urandom(3000) + "héllo".encode()
        d, derr = res(await s.call_tool("create_draft", {"to": ["lichen2@invalid.example"], "subject": "ews-gate attachment test", "body": "test, delete me",
              "attachments": [{"filename": "../../etc/x.bin", "content_base64": base64.b64encode(payload).decode()}]}))
        did = d.get("id") or d.get("email_id")
        e, eerr = res(await s.call_tool("get_email", {"id": did}))
        att = e["attachments"][0]
        g, gerr = res(await s.call_tool("get_attachment", {"email_id": did, "attachment_id": att["id"]}))
        same = base64.b64decode(g["content_base64"]) == payload
        sneaky, serr = res(await s.call_tool("get_attachment", {"email_id": did, "attachment_id": att["id"], "save_path": "/tmp"}))
        dl, dlerr = res(await s.call_tool("delete_email", {"id": did, "hard_delete": True}))
        return sid, dict(tools=len(tools.tools), inline_schema="content_base64" in send_schema and '"format": "path"' not in send_schema,
            mailbox=info.get("email_address","?")[:3]+"…", mailbox_err=err, folders=len(folders.get("folders", folders) if isinstance(folders, dict) else folders), folders_err=ferr,
            draft_err=derr, att_name=att["name"], roundtrip_same=same, get_err=gerr, save_path_rejected=serr, deleted_err=dlerr)
    sid, out["lichen"] = await session(TL, lichen)
    async def ghost(s, _):
        info, err = res(await s.call_tool("get_mailbox_info", {}))
        return dict(err=err, code=info.get("code") if isinstance(info, dict) else None, leaked=("lichen" in json.dumps(info).lower()))
    out["ghost"] = await session(TG, ghost)
    # hijack: lichen's session id presented with ghost's token
    r = httpx.post(URL, headers={"Authorization": f"Bearer {TG}", "mcp-session-id": sid, "accept": "application/json, text/event-stream", "content-type": "application/json"},
                   json={"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "get_mailbox_info", "arguments": {}}})
    out["hijack_status"] = r.status_code
    print(json.dumps(out, indent=1, default=str))
asyncio.run(main())
