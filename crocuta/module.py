from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from fastapi import Body, HTTPException, Response
from psycopg import Connection
from pydantic import BaseModel

from .cards import CardDefinition, CardStore, Record
from .hooks import Hooks, Operation

_Callback = TypeVar("_Callback", bound=Callable[..., Any])


@dataclass
class Route:
    method: str
    path: str
    callback: Callable[..., Any]
    operation: Operation
    response_media_type: str | None = None
    status_code: int | None = None


class DeleteResult(BaseModel):
    deleted: bool


class Module:
    def __init__(self, name: str, dsn: str, hooks: Hooks):
        self.name = name
        self._dsn = dsn
        self.hooks = hooks
        self._cards: list[CardStore[Any]] = []
        self.routes: list[Route] = []
        self.tools: list[tuple[str, Callable[..., Any], Operation]] = []

    def card(self, definition: CardDefinition[Record]) -> CardStore[Record]:
        cards = CardStore(self._dsn, definition, self.name, self.hooks)
        self._cards.append(cards)
        return cards

    def initialize_cards(self, conn: Connection) -> None:
        for cards in self._cards:
            cards._initialize(conn)

    def http(self, method: str, path: str, *, management: bool = False,
             authenticated: bool = False, description: str = "",
             requires: tuple[Operation, ...] = (), response_media_type: str | None = None,
             status_code: int | None = None):
        def register(callback: _Callback) -> _Callback:
            prefix = f"/api/{self.name}"
            full_path = f"{prefix}/{path.lstrip('/')}" if path else prefix
            operation = Operation(
                self.name, "http", callback.__name__, "invoke",
                management=management, authenticated=authenticated,
                description=description or callback.__doc__ or callback.__name__,
                endpoints=((method, full_path),), requires=requires,
            )
            self.routes.append(Route(method, path, callback, operation, response_media_type, status_code))
            return callback

        return register

    def mcp(self, name: str, *, requires: tuple[Operation, ...] = ()):
        def register(callback: _Callback) -> _Callback:
            operation = Operation(self.name, "mcp", name, "invoke",
                                  description=callback.__doc__ or name, requires=requires)
            self.tools.append((name, callback, operation))
            return callback

        return register


def request_body(media_type: str):
    return Body(media_type=media_type)


def http_error(status: int, detail: str) -> Exception:
    return HTTPException(status_code=status, detail=detail)


def text_response(content: str, *, media_type: str, headers: dict[str, str]) -> Response:
    return Response(content, media_type=media_type, headers=headers)
