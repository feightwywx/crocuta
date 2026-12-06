import asyncio
from copy import deepcopy
from functools import wraps
from uuid import UUID

from fastapi import Body, HTTPException, Request
from mcp.server import MCPServer
from pydantic import ConfigDict, ValidationError, create_model
from starlette.responses import JSONResponse

from .hooks import AccessDenied, current_app
from .module import DeleteResult


class ApplicationAuth:
    def __init__(self, app, hooks):
        self.app = app
        self.hooks = hooks

    async def __call__(self, scope, receive, send):
        public = {"/health", "/docs", "/openapi.json", "/docs/oauth2-redirect"}
        if scope["type"] != "http" or scope["path"] in public:
            await self.app(scope, receive, send)
            return
        credential = Request(scope).headers.get("Authorization", "")
        scheme, _, token = credential.partition(" ")
        principal = None
        if scheme.lower() == "bearer" and token:
            principal = await asyncio.to_thread(self.hooks.authenticate, token)
        if principal is None:
            await JSONResponse(
                {"detail": "Valid application credential required."}, status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )(scope, receive, send)
            return
        context_token = current_app.set(principal)
        scope["crocuta.principal"] = principal
        try:
            await self.app(scope, receive, send)
        finally:
            current_app.reset(context_token)


def guarded(hooks, operation, callback):
    if asyncio.iscoroutinefunction(callback):
        @wraps(callback)
        async def async_callback(*args, **kwargs):
            await asyncio.to_thread(hooks.check, operation)
            return await callback(*args, **kwargs)
        return async_callback

    @wraps(callback)
    def sync_callback(*args, **kwargs):
        hooks.check(operation)
        return callback(*args, **kwargs)
    return sync_callback


class PermissionMCP(MCPServer):
    def __init__(self, name, hooks):
        super().__init__(name)
        self.hooks = hooks
        self.operations = {}

    async def _handle_list_tools(self, context, params):
        token = current_app.set(context.request.scope["crocuta.principal"])
        try:
            return await super()._handle_list_tools(context, params)
        finally:
            current_app.reset(token)

    async def _handle_call_tool(self, context, params):
        token = current_app.set(context.request.scope["crocuta.principal"])
        try:
            return await super()._handle_call_tool(context, params)
        finally:
            current_app.reset(token)

    async def list_tools(self):
        tools = await super().list_tools()
        return [tool for tool in tools
                if await asyncio.to_thread(self.hooks.visible, self.operations[tool.name])]

    async def call_tool(self, name, arguments, context=None):
        # Calls also recheck the grant when a client already knows a tool name.
        await asyncio.to_thread(self.hooks.check, self.operations[name])
        return await super().call_tool(name, arguments, context)


def install_card_routes(app, cards):
    path = f"/api/{cards.module_id}/cards/{cards.definition.name}"
    model = cards.definition.model
    saved_model = create_model(f"{model.__name__}Saved", __base__=model, id=(UUID, ...))
    patch_fields = {}
    for name, original in model.model_fields.items():
        field = deepcopy(original)
        field.default = None
        field.default_factory = None
        patch_fields[name] = (original.annotation, field)

    def patch_schema(schema):
        # An omitted PATCH field keeps the stored value rather than assigning a default.
        for field in schema["properties"].values():
            field.pop("default", None)

    patch_model = create_model(
        f"{model.__name__}Patch", __base__=model,
        __config__=ConfigDict(json_schema_extra=patch_schema), **patch_fields,
    )

    def require(saved):
        if saved is None:
            raise HTTPException(404, "Card not found.")
        return saved

    def create(record):
        return cards.create(record)

    create.__annotations__["record"] = model

    def list_cards():
        return cards.list_ids()

    def get_card(record_id: UUID):
        return require(cards.get_id(record_id))

    def update_card(record_id: UUID, changes=Body()):
        return require(cards.update(record_id, changes.model_dump(exclude_unset=True)))

    update_card.__annotations__["changes"] = patch_model

    def delete_card(record_id: UUID) -> DeleteResult:
        if not cards.delete(record_id):
            raise HTTPException(404, "Card not found.")
        return {"deleted": True}

    tag = [cards.module_id]
    app.add_api_route(path, create, methods=["POST"], status_code=201,
                      response_model=saved_model, tags=tag)
    app.add_api_route(path, list_cards, methods=["GET"], response_model=list[saved_model], tags=tag)
    app.add_api_route(path + "/{record_id}", get_card, methods=["GET"],
                      response_model=saved_model, tags=tag)
    app.add_api_route(path + "/{record_id}", update_card, methods=["PATCH"],
                      response_model=saved_model, tags=tag)
    app.add_api_route(path + "/{record_id}", delete_card, methods=["DELETE"], tags=tag)


def install_errors(app):
    @app.exception_handler(AccessDenied)
    async def permission_denied(request, error):
        return JSONResponse({"detail": str(error)}, status_code=403)

    @app.exception_handler(ValidationError)
    async def invalid_card(request, error):
        return JSONResponse(
            {"detail": error.errors(include_input=False, include_context=False, include_url=False)},
            status_code=422,
        )
