# Lockout guard check: ghost denizen (bad login) x3 should reach Exchange once; the real denizen still works.
import asyncio, json
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
URL="http://127.0.0.1:18080/mcp"; tok=lambda f: json.load(open(f))["token"]
async def calls(token, n):
    async with streamablehttp_client(URL, headers={"Authorization": f"Bearer {token}"}) as (r,w,_):
        async with ClientSession(r,w) as s:
            await s.initialize(); out=[]
            for _ in range(n):
                x = await s.call_tool("get_mailbox_info", {}); p=json.loads(x.content[0].text)
                out.append((x.isError, str(p.get("code", p.get("error")))[:40]))
            return out
async def main():
    print("ghost", await calls(tok("/t/tg.json"), 3)); print("lichen", await calls(tok("/t/tl.json"), 1))
asyncio.run(main())
