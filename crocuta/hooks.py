from collections import defaultdict
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from uuid import UUID


class AccessDenied(Exception):
    pass


@dataclass(frozen=True)
class Principal:
    app_id: UUID | None
    admin: bool = False


@dataclass(frozen=True)
class Operation:
    module_id: str
    kind: str
    resource: str
    action: str
    management: bool = False
    authenticated: bool = False
    description: str = ""
    endpoints: tuple[tuple[str, str], ...] = ()
    requires: tuple["Operation", ...] = ()


current_app: ContextVar[Principal | None] = ContextVar("current_app", default=None)
_internal: ContextVar[bool] = ContextVar("internal", default=False)


@contextmanager
def internal_access():
    """Platform-only access for authentication, policy lookup and initialization."""
    token = _internal.set(True)
    try:
        yield
    finally:
        _internal.reset(token)


class Hooks:
    def __init__(self):
        self._callbacks: dict[str, list[Callable[..., Any]]] = defaultdict(list)
        self.resources: list[Operation] = []

    def on(self, event: str):
        def register(callback):
            self._callbacks[event].append(callback)
            return callback

        return register

    def emit(self, event: str, *args) -> None:
        for callback in self._callbacks[event]:
            callback(*args)

    def authenticate(self, credential: str) -> Principal | None:
        for callback in self._callbacks["request_context"]:
            principal = callback(credential)
            if principal is not None:
                return principal
        return None

    def check(self, operation: Operation) -> None:
        if _internal.get():
            return
        principal = current_app.get()
        if principal is None or not self._callbacks["before_operation"]:
            raise AccessDenied("Application authorization required.")
        self.emit("before_operation", principal, operation)

    def visible(self, operation: Operation) -> bool:
        try:
            self.check(operation)
            return True
        except AccessDenied:
            return False
