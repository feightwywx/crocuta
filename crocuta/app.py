import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib import import_module
from uuid import UUID

import psycopg
from fastapi import FastAPI, HTTPException, Response
from starlette.concurrency import run_in_threadpool

from .hooks import Hooks, Operation
from .module import Module
from .tasks import RunResult, TaskDefinition, TaskRun, TaskStore
from .web import ApplicationAuth, PermissionMCP, guarded, install_card_routes, install_errors

ENABLED_MODULES = {
    "sys_3rdapplist": "crocuta.modules.sys_app_registry.api",
    "sys_permission": "crocuta.modules.sys_app_permission.api",
    "blog": "crocuta.modules.drwf.blog.api",
    "photography": "crocuta.modules.drwf.photography.api",
}
hooks = Hooks()


def load_modules(dsn: str) -> dict[str, Module]:
    modules = {}
    for module_id, path in ENABLED_MODULES.items():
        module = Module(module_id, dsn, hooks)
        import_module(path).register(module)
        modules[module_id] = module
    return modules


dsn = os.environ["DATABASE_URL"]
modules = load_modules(dsn)
tasks = TaskStore(dsn)
mcp = PermissionMCP("Crocuta blog demo", hooks)
logger = logging.getLogger(__name__)


def initialize_storage() -> None:
    with psycopg.connect(dsn) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('crocuta.storage'), hashtext(current_schema()))")
        for module in modules.values():
            logger.info("Initializing module %s", module.name)
            module.initialize_cards(conn)
        tasks.initialize(conn)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    await run_in_threadpool(initialize_storage)
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Crocuta blog demo", lifespan=lifespan)
app.add_middleware(ApplicationAuth, hooks=hooks)
install_errors(app)


@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok"}


def task_api(method, path, *, name, **options):
    operation = Operation("sys_task", "http", name, "invoke",
                          description=name, endpoints=((method, path),))
    hooks.resources.append(operation)

    def register(callback):
        app.add_api_route(path, guarded(hooks, operation, callback),
                          methods=[method], **options)
        return callback

    return register


@task_api("GET", "/tasks", name="list_tasks")
def list_tasks() -> list[TaskDefinition]:
    return tasks.list_definitions()


@task_api("POST", "/tasks/{task_key}/runs", name="trigger_task", status_code=202)
def trigger_task(task_key: str, response: Response) -> TaskRun:
    definition = tasks.get_definition(task_key)
    if definition is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    if not definition.payload:
        raise HTTPException(status_code=409, detail="This task has no executable payload.")
    if definition.type is None:
        raise HTTPException(status_code=409, detail="This task needs a type.")
    if definition.type == "command" and definition.entrypoint is None:
        raise HTTPException(status_code=409, detail="A command task needs an entrypoint.")

    run = tasks.start(definition.key)
    if run is None:
        raise HTTPException(status_code=409, detail="This task already has an active run.")
    response.headers["Location"] = f"/task-runs/{run.id}"
    return run


@task_api("GET", "/task-runs/{run_id}", name="get_task_run")
def get_task_run(run_id: UUID) -> TaskRun:
    run = tasks.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Task run not found.")
    return run


@task_api("POST", "/_runner/claim", name="claim_run", include_in_schema=False)
def claim_run() -> Response:
    claimed = tasks.claim()
    if claimed is None:
        return Response(status_code=204)
    run_id, payload, task_type, entrypoint = claimed
    headers = {"X-Task-Run-Id": str(run_id), "X-Task-Type": task_type or ""}
    if task_type == "command":
        headers["X-Task-Entrypoint"] = json.dumps(entrypoint, ensure_ascii=True, separators=(",", ":"))
    return Response(payload, media_type="application/zip", headers=headers)


@task_api("POST", "/_runner/runs/{run_id}/finish", name="finish_run",
          status_code=204, include_in_schema=False)
def finish_run(run_id: UUID, result: RunResult) -> Response:
    if bool(result.artifact) == bool(result.error):
        raise HTTPException(status_code=422, detail="Provide an artifact directory or an error.")
    if not tasks.finish(run_id, artifact=result.artifact, error=result.error):
        raise HTTPException(status_code=409, detail="This run is not active.")
    return Response(status_code=204)


@hooks.on("definition_registered")
def register_definition(kind, definition):
    if kind == "card":
        hooks.resources.extend(definition.operation(action)
                               for action in ("create", "read", "update", "delete"))
        if definition.definition.expose:
            install_card_routes(app, definition)


for module_id, module in modules.items():
    prefix = f"/api/{module_id}"
    for cards in module._cards:
        hooks.emit("definition_registered", "card", cards)
    for route in module.routes:
        path = f"{prefix}/{route.path.lstrip('/')}" if route.path else prefix
        options = {}
        if route.response_media_type:
            schema = {"type": "string"}
            if not route.response_media_type.startswith("text/"):
                schema["format"] = "binary"
            options = {
                "response_class": Response,
                "responses": {200: {"content": {
                    route.response_media_type: {"schema": schema},
                }}},
            }
        app.add_api_route(path, guarded(hooks, route.operation, route.callback),
                          methods=[route.method], tags=[module_id], status_code=route.status_code,
                          description=route.operation.description, **options)
        hooks.resources.append(route.operation)
        hooks.emit("definition_registered", "http", route)
    for name, callback, operation in module.tools:
        # One external tool name must map to exactly one authorization resource.
        if name in mcp.operations:
            raise ValueError(f"Duplicate MCP tool name: {name}")
        mcp.operations[name] = operation
        mcp.add_tool(callback, name=name)
        hooks.resources.append(operation)
        hooks.emit("definition_registered", "mcp", operation)

app.mount("/", mcp.streamable_http_app(json_response=True))


original_openapi = app.openapi


def secured_openapi():
    schema = original_openapi()
    schema.setdefault("components", {}).setdefault("securitySchemes", {})["ApplicationToken"] = {
        "type": "http", "scheme": "bearer",
    }
    schema["security"] = [{"ApplicationToken": []}]
    return schema


app.openapi = secured_openapi
