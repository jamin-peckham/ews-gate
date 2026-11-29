"""Lockout guard: after Exchange rejects a denizen's login once, stop trying.

Without it, every tool call re-sends a bad password (an old one after a change,
say), and Active Directory's lockout policy counts each one. One rejection
closes the guard for that denizen only. It stays closed until the gate restarts,
which is what happens anyway when their password secret is updated.
"""
from __future__ import annotations

import dataclasses
import logging
import threading
from typing import Any

from exchangelib.errors import UnauthorizedError

from outlook_mcp.errors import APIError, AuthFailedError

log = logging.getLogger("ews_gate")


def _is_rejection(exc: BaseException) -> bool:
    seen = 0
    while exc is not None and seen < 20:
        if isinstance(exc, (UnauthorizedError, AuthFailedError)):
            return True
        exc = exc.__cause__ or exc.__context__  # type: ignore[assignment]
        seen += 1
    return False


class LockoutGuard:
    def __init__(self, name: str) -> None:
        self.name = name
        self._closed = threading.Event()

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def wrap(self, handler: Any) -> Any:
        def guarded(client: Any, arguments: dict[str, Any]) -> Any:
            if self._closed.is_set():
                raise APIError(
                    "auth_failed",
                    "Exchange rejected this mailbox's password earlier; the gate stopped trying "
                    "so the account doesn't lock out. Ask the operator to update it.",
                )
            try:
                return handler(client, arguments)
            except Exception as exc:
                if _is_rejection(exc) and not self._closed.is_set():
                    self._closed.set()
                    log.error("denizen=%s guard=closed: Exchange rejected the login; no more "
                              "attempts until restart", self.name)
                raise

        return guarded

    def apply(self, specs: list[Any]) -> list[Any]:
        return [dataclasses.replace(s, handler=self.wrap(s.handler)) for s in specs]
