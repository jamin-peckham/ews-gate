"""Offline: a folder made outside the gate shows up in the next listing. Exit 1 on any failure.

exchangelib's real folder classes and cache; only the read of the tree from Exchange is canned.
"""
import sys
from types import SimpleNamespace as NS
from unittest import mock

from exchangelib.folders import MsgFolderRoot, Root, Tasks as TasksFolder
from exchangelib.folders.roots import RootOfHierarchy
from exchangelib.properties import ParentFolderId
from outlook_mcp.exchange_client.calendar import CalendarOperationsMixin
from outlook_mcp.exchange_client.email import EmailOperationsMixin
from outlook_mcp.tool_specs import TOOL_SPECS

from ews_gate import fresh_folders
from ews_gate.tasks import task_specs

RED = "--red" in sys.argv
fails = []


def check(name, ok):
    print(("ok  " if ok else "FAIL"), name)
    if not ok:
        fails.append(name)


server = {"extra": [], "count": 1, "reads": 0}   # what "Exchange" holds now


def folders_map(self):
    if self._subfolders is None:
        server["reads"] += 1
        top = MsgFolderRoot(root=self, id="top", name="Top", parent_folder_id=ParentFolderId(id="root"))
        tasks = TasksFolder(root=self, id="tasks", name="Tasks", folder_class="IPF.Task",
                            total_count=server["count"], parent_folder_id=ParentFolderId(id="top"))
        found = {"root": self, "top": top, "tasks": tasks}
        for i, name, cls in server["extra"]:
            parent = "tasks" if cls == "IPF.Task" else "top"
            found[i] = TasksFolder(root=self, id=i, name=name, folder_class=cls, total_count=0,
                                   parent_folder_id=ParentFolderId(id=parent))
        self._subfolders = found
    return self._subfolders


def new_root(account):
    return Root(account=account, id="root", name="root")


class Backend(EmailOperationsMixin, CalendarOperationsMixin):
    account = None   # upstream's property opens a connection

    def __init__(self):
        a = self.account = NS(primary_smtp_address="bot@wick.test")
        a.root = new_root(a)
        a.msg_folder_root, a.tasks = a.root._folders_map["top"], a.root._folders_map["tasks"]
        a.calendar = NS(id="cal")

    def _map_exception(self, exc, item_id=None):
        return exc


def flat(folders):
    for f in folders:
        yield f["name"]
        yield from flat(f.get("children") or [])


with mock.patch.object(RootOfHierarchy, "_folders_map", property(folders_map)), \
     mock.patch.object(Root, "get_distinguished", classmethod(lambda cls, account: new_root(account))):
    backend = Backend()
    client = NS(backend=backend, _retry_read=lambda fn: fn(), list_folders=backend.list_folders,
                list_calendars=backend.list_calendars)
    if RED:
        fresh_folders.refresh = lambda account: None
        import ews_gate.tasks
        ews_gate.tasks.refresh = fresh_folders.refresh
    specs = {s.name: s for s in [*fresh_folders.apply(list(TOOL_SPECS)), *task_specs(client, "bot")]}

    def names(tool, args=None):
        got = specs[tool].handler(client, args or {})
        return list(flat(got))

    check("before: only Tasks", names("list_task_folders") == ["Tasks"])
    server["extra"] = [("t2", "Supplies", "IPF.Task"), ("m2", "Trips", "IPF.Note"), ("c2", "Shifts", "IPF.Appointment")]
    server["count"] = 7
    got = specs["list_task_folders"].handler(client, {})
    check("new task folder listed, with its path", [f["path"] for f in got] == ["Tasks", "Tasks/Supplies"]
          or print("   got", got))
    check("default folder's count is current", got[0]["total_count"] == 7 and got[0]["is_default"])
    server["extra"].append(("m3", "Later", "IPF.Note"))
    check("new mail folder listed", "Later" in names("list_folders", {"depth": 3}))
    server["extra"].append(("c3", "Rota", "IPF.Appointment"))
    check("new calendar listed", "Rota" in names("list_calendars"))
    server["extra"] = [("t2", "Gear", "IPF.Task")]
    check("renamed and deleted folders follow", names("list_task_folders") == ["Tasks", "Gear"])
    server["extra"].append(("t4", "Unlisted", "IPF.Task"))
    from ews_gate.tasks import Tasks
    check("a folder id the tree doesn't know is looked up again",
          getattr(Tasks(client, "bot")._folder(backend.account, "t4"), "name", None) == "Unlisted")
    n = server["reads"]
    Tasks(client, "bot")._folder(backend.account, "t2")
    check("a known folder id costs no re-read", server["reads"] == n)

print("all passed" if not fails else f"{len(fails)} failed")
sys.exit(1 if fails else 0)
