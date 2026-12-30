"""Exchange tasks for each denizen: the gate's own tools, since upstream has none.

    list_task_folders  task folders in the denizen's own mailbox and each shared one
    list_tasks         one folder (default: the mailbox's Tasks), open / done / all, due before
    get_task           one task, with its body
    create_task        subject, body, due, start, importance, categories, folder
    update_task        a partial update: omitted fields stay, null clears
    complete_task      status Completed, 100%

Every task the gate writes carries two hidden extended properties: who created it and
who last changed it, as the denizen's gate name. Exchange keeps its own record too
(last_modified_name: whose account touched it last, Nine and Outlook included), and both
come back on every read. An assistant (a delegate) is stamped as itself, never as the
mailbox owner, and Exchange itself records the delegate's account.

Shared task folders come from Exchange folder permissions, not from here: `mailbox` on
any tool addresses another mailbox, and Exchange decides whether the denizen may.
Deleting tasks is left out on purpose (v0): completing is the undoable verb.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Literal, NoReturn

from exchangelib import ExtendedProperty, HTMLBody, Task
from exchangelib.errors import DoesNotExist, ErrorFolderNotFound, ErrorItemNotFound
from pydantic import EmailStr, Field

from outlook_mcp.errors import APIError, NotFoundError
from outlook_mcp.mcp_tools import ToolSpec
from outlook_mcp.models import ExchangeModel, dump_model

from .fresh_folders import refresh

# A fixed property set for Wick's stamps (generated once, 2026-12-14; never change it,
# or the stamps already written become invisible).
WICK_PROPSET = "9a4f6c1e-2b7d-4e8a-9c35-5d1e0b7f2a61"


class WickCreatedBy(ExtendedProperty):
    property_set_id = WICK_PROPSET
    property_name = "WickCreatedBy"
    property_type = "String"


class WickModifiedBy(ExtendedProperty):
    property_set_id = WICK_PROPSET
    property_name = "WickModifiedBy"
    property_type = "String"


for _name, _cls in (("wick_created_by", WickCreatedBy), ("wick_modified_by", WickModifiedBy)):
    if _name not in {f.name for f in Task.FIELDS}:
        Task.register(_name, _cls)

STATUSES = ("NotStarted", "InProgress", "WaitingOnOthers", "Deferred", "Completed")
_SUMMARY = ("subject", "status", "due_date", "start_date", "complete_date", "percent_complete",
            "importance", "categories", "is_complete", "datetime_created", "last_modified_time",
            "last_modified_name", "wick_created_by", "wick_modified_by")


# --- models -------------------------------------------------------------------------

class TaskFolder(ExchangeModel):
    id: str
    name: str
    mailbox: str
    path: str
    total_count: int | None = None
    is_default: bool = False


class TaskSummary(ExchangeModel):
    id: str
    subject: str
    status: str | None = None
    due_date: dt.date | None = None
    start_date: dt.date | None = None
    complete_date: str | None = None
    percent_complete: float | None = None
    importance: str | None = None
    categories: list[str] = Field(default_factory=list)
    is_complete: bool | None = None
    created: str | None = None
    modified: str | None = None
    #: Exchange's own record: the display name of the account that last changed it.
    last_modified_name: str | None = None
    #: The gate's stamps: the denizen who created it / last changed it through the gate.
    #: None when it was made or last changed outside the gate (Nine, Outlook, OWA).
    created_by: str | None = None
    modified_by: str | None = None
    folder_id: str | None = None


class TaskFull(TaskSummary):
    body: str | None = None
    body_type: Literal["text", "html"] | None = None
    reminder_is_set: bool | None = None
    reminder_due_by: str | None = None


class TaskAction(ExchangeModel):
    id: str
    status: str
    updated_fields: list[str] = Field(default_factory=list)


class ListTaskFoldersRequest(ExchangeModel):
    #: Mailboxes to look in besides your own (folders shared to you). Default: your own
    #: plus any the gate lists for you.
    mailboxes: list[EmailStr] | None = None


class ListTasksRequest(ExchangeModel):
    folder_id: str | None = Field(default=None, description="From list_task_folders; default: the mailbox's Tasks folder")
    mailbox: EmailStr | None = Field(default=None, description="Another mailbox whose tasks are shared to you; default: your own")
    status: Literal["open", "done", "all"] = "open"
    due_before: dt.date | None = Field(default=None, description="Only tasks due before this date (YYYY-MM-DD)")
    limit: int = Field(default=50, ge=1, le=500)


class GetTaskRequest(ExchangeModel):
    id: str
    mailbox: EmailStr | None = None


class CreateTaskRequest(ExchangeModel):
    subject: str = Field(min_length=1, max_length=255)
    body: str | None = None
    body_type: Literal["text", "html"] = "text"
    due_date: dt.date | None = None
    start_date: dt.date | None = None
    importance: Literal["Low", "Normal", "High"] | None = None
    categories: list[str] | None = None
    status: Literal[STATUSES] | None = None   # type: ignore[valid-type]
    folder_id: str | None = Field(default=None, description="From list_task_folders; default: the mailbox's Tasks folder")
    mailbox: EmailStr | None = None


class UpdateTaskRequest(ExchangeModel):
    """A partial update: omitted fields stay as they are; a field set to null is cleared."""
    id: str
    subject: str | None = Field(default=None, min_length=1, max_length=255)
    body: str | None = None
    body_type: Literal["text", "html"] = "text"
    due_date: dt.date | None = None
    start_date: dt.date | None = None
    importance: Literal["Low", "Normal", "High"] | None = None
    categories: list[str] | None = None
    status: Literal[STATUSES] | None = None   # type: ignore[valid-type]
    percent_complete: float | None = Field(default=None, ge=0, le=100)
    mailbox: EmailStr | None = None


class CompleteTaskRequest(ExchangeModel):
    id: str
    mailbox: EmailStr | None = None


# --- Exchange side -------------------------------------------------------------------

def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _summary(t: Task, cls: type[TaskSummary] = TaskSummary, **extra: Any) -> TaskSummary:
    return cls(
        id=t.id, subject=t.subject or "", status=t.status, due_date=t.due_date, start_date=t.start_date,
        complete_date=_iso(t.complete_date),
        percent_complete=float(t.percent_complete) if t.percent_complete is not None else None,
        importance=t.importance, categories=list(t.categories or []), is_complete=t.is_complete,
        created=_iso(t.datetime_created), modified=_iso(t.last_modified_time),
        last_modified_name=t.last_modified_name, created_by=t.wick_created_by,
        modified_by=t.wick_modified_by,
        folder_id=getattr(getattr(t, "parent_folder_id", None), "id", None), **extra)


class Tasks:
    """Task operations for one denizen, on top of upstream's backend (its accounts and errors)."""

    def __init__(self, client: Any, denizen: str, shared: tuple[str, ...] = ()) -> None:
        self.client, self.denizen, self.shared = client, denizen, shared

    # accounts and folders
    def _account(self, mailbox: str | None) -> Any:
        backend = self.client.backend
        own = backend.account
        if mailbox is None or mailbox.casefold() == own.primary_smtp_address.casefold():
            return own
        return backend._account_for(mailbox)

    def _fail(self, exc: Exception, what: str) -> NoReturn:
        # An APIError goes up as itself: `raise e from e` would make a cycle in __cause__,
        # and upstream's error logger walks that chain to its root, forever (seen 12-14).
        if isinstance(exc, APIError):
            raise exc
        if isinstance(exc, (DoesNotExist, ErrorItemNotFound, ErrorFolderNotFound)):
            raise NotFoundError(what) from exc
        mapped = self.client.backend._map_exception(exc)
        if mapped is exc:
            raise exc
        raise mapped from exc

    def _task_folders(self, account: Any) -> list[tuple[Any, str]]:
        default = account.tasks   # kept from the first look; the tree has its current name and count
        default = account.root.get_folder(default) or default
        found = [(default, default.name)]
        seen = {default.id}
        try:   # full access: every task folder in the mailbox, wherever it was made
            candidates = account.msg_folder_root.walk()
        except Exception:  # noqa: BLE001 -- shared by folder permission only: the Tasks tree
            candidates = default.walk()
        for f in candidates:
            if f.id in seen or not (getattr(f, "folder_class", None) or "").startswith("IPF.Task"):
                continue
            seen.add(f.id)
            found.append((f, f.absolute.replace(account.msg_folder_root.absolute, "").lstrip("/")
                          if hasattr(f, "absolute") else f.name))
        return found

    def _folder(self, account: Any, folder_id: str | None) -> Any:
        if folder_id is None:
            return account.tasks
        for again in (False, True):   # unknown id: perhaps newer than our folder tree, so read it once more
            if again:
                refresh(account)
            for f, _ in self._task_folders(account):
                if f.id == folder_id:
                    return f
        raise NotFoundError(folder_id)

    def _item(self, account: Any, item_id: str) -> Task:
        # Upstream's fetch: maps Exchange's errors, and a non-task id is "not found", not a task.
        return self.client.backend._fetch_item(item_id, expected_type=Task, account=account)

    # tools
    def list_task_folders(self, req: ListTaskFoldersRequest) -> list[TaskFolder]:
        own = self.client.backend.account.primary_smtp_address
        mailboxes = [own] + [m for m in (req.mailboxes if req.mailboxes is not None else self.shared)
                             if m.casefold() != own.casefold()]
        out: list[TaskFolder] = []
        for mb in mailboxes:
            try:
                account = self._account(mb)
                refresh(account)
                default_id = account.tasks.id
                for f, path in self._task_folders(account):
                    out.append(TaskFolder(id=f.id, name=f.name, mailbox=account.primary_smtp_address,
                                          path=path, total_count=f.total_count, is_default=f.id == default_id))
            except Exception as exc:  # noqa: BLE001 -- one unshared mailbox doesn't spoil the list
                if mb == own:
                    self._fail(exc, own)
        return out

    def list_tasks(self, req: ListTasksRequest) -> list[TaskSummary]:
        try:
            account = self._account(req.mailbox)
            qs = self._folder(account, req.folder_id).all().only(*_SUMMARY)
            if req.status == "open":
                qs = qs.filter(is_complete=False)   # status itself is not searchable in EWS
            elif req.status == "done":
                qs = qs.filter(is_complete=True)
            if req.due_before is not None:
                # EWS counts a missing due date as "before" anything (seen 12-15), so set a floor too.
                # (exchangelib's __exists raises TypeError on date-backed fields.)
                qs = qs.filter(due_date__gte=dt.date(1900, 1, 1), due_date__lt=req.due_before)
            return [_summary(t) for t in qs.order_by("due_date")[: req.limit] if isinstance(t, Task)]
        except Exception as exc:  # noqa: BLE001
            self._fail(exc, req.folder_id or "tasks")

    def get_task(self, req: GetTaskRequest) -> TaskFull:
        try:
            t = self._item(self._account(req.mailbox), req.id)
        except Exception as exc:  # noqa: BLE001
            self._fail(exc, req.id)
        body = t.body
        return _summary(t, TaskFull, body=str(body) if body is not None else None,
                        body_type=("html" if isinstance(body, HTMLBody) else "text") if body is not None else None,
                        reminder_is_set=t.reminder_is_set, reminder_due_by=_iso(t.reminder_due_by))

    def create_task(self, req: CreateTaskRequest) -> TaskAction:
        try:
            account = self._account(req.mailbox)
            t = Task(account=account, folder=self._folder(account, req.folder_id), subject=req.subject,
                     wick_created_by=self.denizen, wick_modified_by=self.denizen)
            if req.body is not None:
                t.body = HTMLBody(req.body) if req.body_type == "html" else req.body
            for name in ("due_date", "start_date", "importance", "categories", "status"):
                if getattr(req, name) is not None:
                    setattr(t, name, getattr(req, name))
            t.save()
            return TaskAction(id=t.id, status="created")
        except Exception as exc:  # noqa: BLE001
            self._fail(exc, req.subject)

    def update_task(self, req: UpdateTaskRequest) -> TaskAction:
        fields = [n for n in req.model_fields_set if n not in ("id", "mailbox", "body_type")]
        if not fields:
            raise APIError("validation_error", "nothing to update: name at least one field")
        if "subject" in fields and req.subject is None:
            raise APIError("validation_error", "subject can't be cleared")
        try:
            t = self._item(self._account(req.mailbox), req.id)
            for name in fields:
                value = getattr(req, name)
                if name == "body" and value is not None:
                    value = HTMLBody(value) if req.body_type == "html" else value
                if name == "percent_complete" and value is not None:
                    from decimal import Decimal
                    value = Decimal(str(value))
                setattr(t, name, value)
            t.wick_modified_by = self.denizen
            t.save(update_fields=[*fields, "wick_modified_by"])
            return TaskAction(id=t.id, status="updated", updated_fields=sorted(fields))
        except Exception as exc:  # noqa: BLE001
            self._fail(exc, req.id)

    def complete_task(self, req: CompleteTaskRequest) -> TaskAction:
        try:
            t = self._item(self._account(req.mailbox), req.id)
            t.status = "Completed"
            t.wick_modified_by = self.denizen
            t.save(update_fields=["status", "wick_modified_by"])
            return TaskAction(id=t.id, status="completed", updated_fields=["status"])
        except Exception as exc:  # noqa: BLE001
            self._fail(exc, req.id)


# --- tool specs ----------------------------------------------------------------------

def _handler(tasks: Tasks, method: str, model: type[ExchangeModel], read: bool):
    from pydantic import ValidationError
    from outlook_mcp.errors import validation_error_from_pydantic

    def handler(client: Any, arguments: dict[str, Any]) -> Any:
        try:
            req = model.model_validate(arguments)
        except ValidationError as exc:
            raise validation_error_from_pydantic(exc) from exc
        call = lambda: getattr(tasks, method)(req)   # noqa: E731
        return dump_model(client._retry_read(call) if read else call())

    handler.__name__ = method
    return handler


def task_specs(client: Any, denizen: str, shared: tuple[str, ...] = ()) -> list[ToolSpec]:
    t = Tasks(client, denizen, shared)
    rows = [
        ("list_task_folders", "List task folders: your own and any shared to you", ListTaskFoldersRequest,
         list[TaskFolder], True),
        ("list_tasks", "List tasks in a folder (default: Tasks), open by default, sorted by due date",
         ListTasksRequest, list[TaskSummary], True),
        ("get_task", "Get one task with its body", GetTaskRequest, TaskFull, True),
        ("create_task", "Create a task (stamped with who created it)", CreateTaskRequest, TaskAction, False),
        ("update_task", "Change a task's fields; omitted fields stay, null clears", UpdateTaskRequest,
         TaskAction, False),
        ("complete_task", "Mark a task completed", CompleteTaskRequest, TaskAction, False),
    ]
    return [ToolSpec(name, desc, _handler(t, name, model, read), request_model=model, response_model=resp,
                     read_only=read) for name, desc, model, resp, read in rows]
