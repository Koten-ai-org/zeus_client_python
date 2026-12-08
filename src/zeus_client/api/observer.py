"""Read-only L0 observer. ``on`` / ``on_any`` register; ``observe`` dispatches.

Handlers receive a detached payload copy. Return values are ignored. A handler
exception is logged as ``080001`` and does not stop the turn or later handlers.
"""

from __future__ import annotations

import copy
import inspect
from collections.abc import Callable, Mapping
from typing import Any

from zeus_client.domain.errors import ErrorCode, public_message_for
from zeus_client.observability.logging import get_family_logger

__all__ = ["Observer"]

ObserverHandler = Callable[[str, dict[str, Any]], Any]


class Observer:
    """Registry living on ``ZeusRuntime`` (not on a per-access ``AgentAPI``)."""

    def __init__(self) -> None:
        self._handlers: dict[str, list[ObserverHandler]] = {}
        self._any: list[ObserverHandler] = []

    def on(self, event: str, handler: ObserverHandler) -> None:
        """Register ``handler`` for one event. A second register is a no-op."""
        bucket = self._handlers.setdefault(str(event), [])
        if handler not in bucket:
            bucket.append(handler)

    def on_any(self, handler: ObserverHandler) -> None:
        """Register ``handler`` for every event. A second register is a no-op."""
        if handler not in self._any:
            self._any.append(handler)

    async def observe(self, event: str, data: Mapping[str, Any] | None = None) -> None:
        """Await each handler with its own detached copy. Ignore return values."""
        source = dict(data or {})
        handlers = list(self._handlers.get(str(event), ())) + list(self._any)
        for handler in handlers:
            try:
                payload = copy.deepcopy(source)
            except Exception as exc:  # noqa: BLE001 — isolate; do not fail the turn
                self._log_handler_error(event, exc)
                continue
            try:
                result = handler(event, payload)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:  # noqa: BLE001 — 080001; later handlers still run
                self._log_handler_error(event, exc)

    @staticmethod
    def _log_handler_error(event: str, exc: BaseException) -> None:
        get_family_logger().error(
            "zeus_client.observer.handler_error",
            **{
                "error.code": ErrorCode.OBSERVER_HANDLER_ERROR.value,
                "error.message": public_message_for(ErrorCode.OBSERVER_HANDLER_ERROR),
                "error.type": type(exc).__name__,
                "observer.event": event,
                "result": "error",
            },
        )
