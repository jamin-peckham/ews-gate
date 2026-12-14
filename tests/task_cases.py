"""Offline cases for the task tools: a fake client. Exit 1 on any failure."""
import sys
from types import SimpleNamespace as NS

from exchangelib.errors import ErrorItemNotFound
from outlook_mcp.errors import APIError, NotFoundError
from outlook_mcp.tool_specs import TOOL_SPECS

from ews_gate.files import assert_no_paths, bytes_only
from ews_gate.policy import SendPolicy, apply
from ews_gate.tasks import Task, UpdateTaskRequest, task_specs

fails = []


def check(name, ok):
    print(("ok  " if ok else "FAIL"), name)
    if not ok:
        fails.append(name)


class Backend:
    def __init__(self, exc):
        self.exc = exc
        self.account = NS(primary_smtp_address="bot@wick.test")

    def _fetch_item(self, *a, **k):
        raise self.exc

    def _map_exception(self, exc):
        return exc if isinstance(exc, APIError) else APIError("exchange_error", "rejected")


class Client:
    def __init__(self, exc):
        self.backend = Backend(exc)

    def _retry_read(self, fn):
        return fn()


def raised(exc, tool="get_task", args=None):
    client = Client(exc)
    spec = {s.name: s for s in task_specs(client, "heron")}[tool]
    try:
        spec.handler(client, args or {"id": "AAMkbogus"})
    except Exception as e:  # noqa: BLE001
        return e
    return None


def acyclic(e):
    seen = set()
    while e is not None:
        if id(e) in seen:
            return False
        seen.add(id(e))
        e = e.__cause__
    return True


specs = task_specs(Client(None), "heron")
check("six task tools", sorted(s.name for s in specs) == sorted(
    ["list_task_folders", "list_tasks", "get_task", "create_task", "update_task", "complete_task"]))
try:
    assert_no_paths(specs)
    check("no task tool takes a server path", True)
except SystemExit:
    check("no task tool takes a server path", False)
try:
    apply(bytes_only(list(TOOL_SPECS)) + specs, SendPolicy("heron", ("a@wick.test",)))
    check("policy classifies every task write", True)
except SystemExit as e:
    check(f"policy classifies every task write ({e})", False)
check("reads are read-only, writes are not",
      {s.name for s in specs if s.read_only} == {"list_task_folders", "list_tasks", "get_task"})
check("stamps registered on Task", {"wick_created_by", "wick_modified_by"} <= {f.name for f in Task.FIELDS})

# 12-14: an APIError re-raised `from` itself made a __cause__ cycle; upstream's logger spun on it forever.
e = raised(APIError("exchange_error", "rejected"))
check("APIError passes through", isinstance(e, APIError) and e.code == "exchange_error")
check("APIError cause chain has no cycle", acyclic(e))
e = raised(ErrorItemNotFound("gone"))
check("item not found -> NotFoundError", isinstance(e, NotFoundError) and acyclic(e))
e = raised(RuntimeError("boom"))
check("other errors mapped, chain acyclic", isinstance(e, APIError) and acyclic(e))
e = raised(None, "update_task", {"id": "x"})
check("empty update refused", isinstance(e, APIError) and e.code == "validation_error")
e = raised(None, "update_task", {"id": "x", "subject": None})
check("subject can't be cleared", isinstance(e, APIError) and e.code == "validation_error")
check("null is kept as 'clear' in a partial update",
      UpdateTaskRequest.model_validate({"id": "x", "due_date": None}).model_fields_set == {"id", "due_date"})

print("all passed" if not fails else f"{len(fails)} failed", len(fails))
sys.exit(1 if fails else 0)
