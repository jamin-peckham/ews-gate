# Live check of the gate's task tools through a dev gate. Creates one task, changes it, completes it,
# then hard-deletes it through the gate's own delete_emails (bulk delete takes any item id).
# Usage: python e2e_tasks.py lichen|heron
import asyncio, json, sys, datetime as dt
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

WHO = sys.argv[1]
URL = "http://127.0.0.1:18081/mcp"
TOK = json.load(open(f"/t/tok-{WHO}.json"))["token"]
SUBJ = "ews-gate task test, delete me"


def res(r):
    return (json.loads(r.content[0].text) if r.content else None), r.isError


async def main():
    async with streamablehttp_client(URL, headers={"Authorization": f"Bearer {TOK}"}) as (rd, wr, _):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            c = s.call_tool
            names = [t.name for t in (await s.list_tools()).tools]
            print("task tools:", [n for n in names if "task" in n], "total", len(names))
            r, e = res(await c("get_mailbox_info", {})); print("mailbox", e, r.get("email_address") if not e else r)
            r, e = res(await c("list_task_folders", {})); print("folders", e, r)
            if WHO == "heron":
                r, e = res(await c("list_tasks", {"limit": 3})); print("principal's open tasks", e, len(r) if not e else r)
                r, e = res(await c("list_events", {"limit": 1} )); print("calendar read", e, (len(r) if isinstance(r, list) else r) if not e else r)
                r, e = res(await c("list_emails", {"limit": 1})); print("inbox read", e, len(r) if not e else r)
            due = (dt.date.today() + dt.timedelta(days=3)).isoformat()
            r, e = res(await c("create_task", {"subject": SUBJ, "body": "hello", "due_date": due, "importance": "High"}))
            print("create", e, r)
            if e:
                return
            tid = r["id"]
            try:
                r, e = res(await c("list_tasks", {"due_before": (dt.date.today() + dt.timedelta(days=5)).isoformat()}))
                print("list due<5d", e, [(t["subject"], t["due_date"], t["created_by"], t["last_modified_name"]) for t in r] if not e else r)
                r, e = res(await c("get_task", {"id": tid}))
                print("get", e, {k: r[k] for k in ("subject", "body", "status", "importance", "due_date", "created_by", "modified_by", "last_modified_name")} if not e else r)
                r, e = res(await c("update_task", {"id": tid, "status": "InProgress", "due_date": None})); print("update", e, r)
                r, e = res(await c("get_task", {"id": tid})); print("after update", e, (r["status"], r["due_date"]) if not e else r)
                r, e = res(await c("complete_task", {"id": tid})); print("complete", e, r)
                r, e = res(await c("list_tasks", {"status": "done", "limit": 50}))
                print("done", e, [(t["subject"], t["percent_complete"], t["modified_by"]) for t in r if t["id"] == tid] if not e else r)
                r, e = res(await c("update_task", {"id": tid})); print("empty update (want error)", e, r)
                r, e = res(await c("get_task", {"id": "AAMkbogus"})); print("bogus id (want error)", e, r)
            finally:
                # By exact id: a search by subject missed it in a mailbox with more tasks than the limit (12-15).
                r, e = res(await c("delete_emails", {"ids": [tid], "hard_delete": True})); print("cleanup", e, r)
                r, e = res(await c("get_task", {"id": tid})); print("gone (want error)", e)


asyncio.run(main())
