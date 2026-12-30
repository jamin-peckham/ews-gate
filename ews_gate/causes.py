"""Break cycles in an exception's __cause__ chain before upstream's error logger sees it.

Upstream maps errors with `raise self._map_exception(exc) from exc`. Where the exception is
already an APIError, that is `raise e from e`: e.__cause__ is e. ToolRegistry.call then walks
the chain to its root forever, pinning a core and holding one of the denizen's worker permits;
writes need every permit, so one such call stops all sending. Seen 12-14 (tasks, fixed there)
and 12-30 (search_contacts with a name the directory doesn't know). One place, every tool.
"""
from __future__ import annotations

import dataclasses
from typing import Any


def break_cycle(exc: BaseException) -> None:
    seen = {id(exc)}
    while (cause := exc.__cause__) is not None:
        if id(cause) in seen:
            exc.__cause__ = None
            return
        seen.add(id(cause))
        exc = cause


def _wrap(handler: Any) -> Any:
    def acyclic(client: Any, arguments: dict[str, Any]) -> Any:
        try:
            return handler(client, arguments)
        except Exception as exc:
            break_cycle(exc)
            raise

    return acyclic


def apply(specs: list[Any]) -> list[Any]:
    return [dataclasses.replace(s, handler=_wrap(s.handler)) for s in specs]
