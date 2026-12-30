"""List folders as Exchange has them now, not as they were at the gate's first look.

exchangelib reads a mailbox's folder tree once and keeps it on `account.root` for the life of
the process, and the gate runs for weeks: a folder made in Outlook, OWA or Nine never showed up
(seen 12-30, a task folder), and folder counts stood still. The tools that list folders re-read
the tree first (14 EWS requests, ~5 s on a large mailbox); every other tool goes on using the tree the last listing left.
"""
from __future__ import annotations

import dataclasses
from typing import Any

# list_task_folders refreshes by itself, one mailbox at a time (tasks.py).
LISTINGS = frozenset({"list_folders", "list_calendars"})


def refresh(account: Any) -> None:
    root = account.root
    if root._subfolders is None:
        return   # nothing read yet: the first use reads it fresh
    # Not root.clear_cache(): another worker reading the tree at that moment would get None.
    # Read a second root in full, then swap its tree in with one assignment. Both roots hold
    # the same dict from then on, so a folder the gate itself creates lands in both.
    root._subfolders = type(root).get_distinguished(account=account)._folders_map


def _wrap(handler: Any) -> Any:
    def fresh(client: Any, arguments: dict[str, Any]) -> Any:
        def reread() -> None:
            backend = client.backend
            try:
                refresh(backend.account)
            except Exception as exc:  # noqa: BLE001
                raise backend._map_exception(exc) from exc

        client._retry_read(reread)
        return handler(client, arguments)

    return fresh


def apply(specs: list[Any]) -> list[Any]:
    missing = LISTINGS - {s.name for s in specs}
    if missing:
        raise SystemExit(f"fresh_folders: upstream no longer has {sorted(missing)}")
    return [dataclasses.replace(s, handler=_wrap(s.handler)) if s.name in LISTINGS else s for s in specs]
