from dataclasses import asdict
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ...cards import CardDefinition
from ...hooks import AccessDenied, current_app, internal_access
from ...module import DeleteResult, http_error


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_id: UUID
    module_id: str
    kind: Literal["card", "http", "mcp"]
    resource: str
    action: Literal["create", "read", "update", "delete", "invoke"]


class StoredGrant(Grant):
    id: UUID


class PermissionOperation(BaseModel):
    module_id: str
    kind: str
    resource: str
    action: str
    management: bool
    authenticated: bool
    description: str
    endpoints: list[tuple[str, str]]
    requires: list["PermissionOperation"] = Field(default_factory=list)


class PermissionResource(PermissionOperation):
    grantable: bool


class ApplicationPermissions(BaseModel):
    app_id: UUID | None
    admin: bool
    permissions: list[StoredGrant]


def register(module):
    grants = module.card(CardDefinition(
        Grant, "sys_app_permission",
        columns={
            "app_id": "uuid", "module_id": "text", "kind": "text",
            "resource": "text", "action": "text",
        },
        unique=("app_id", "module_id", "kind", "resource", "action"),
        name="grant", expose=False, management=True,
    ))

    @module.hooks.on("before_operation")
    def authorize(principal, operation):
        if principal.admin:
            return
        if operation.management:
            raise AccessDenied("Management access required.")
        if operation.authenticated:
            return
        with internal_access():
            grant = grants.find_one({
                "app_id": principal.app_id, "module_id": operation.module_id,
                "kind": operation.kind, "resource": operation.resource,
                "action": operation.action,
            })
        if grant is None:
            raise AccessDenied("Application permission denied.")

    @module.http("GET", "/resources", authenticated=True,
                 description="查看可申请的权限、接口路径及所需 Card 权限")
    def resources() -> list[PermissionResource]:
        principal = current_app.get()
        return [
            {**asdict(operation),
             "grantable": not operation.management and not operation.authenticated}
            for operation in module.hooks.resources
            if principal.admin or not operation.management
        ]

    @module.http("GET", "/me", authenticated=True,
                 description="查看当前应用的身份和已获授权")
    def my_permissions() -> ApplicationPermissions:
        principal = current_app.get()
        with internal_access():
            own_grants = grants.list_ids({"app_id": principal.app_id}) if principal.app_id else []
        return {"app_id": principal.app_id, "admin": principal.admin, "permissions": own_grants}

    @module.http("GET", "/grants", management=True)
    def list_grants() -> list[StoredGrant]:
        return grants.list_ids()

    @module.http("POST", "/grants", management=True)
    def grant_access(request: Grant) -> StoredGrant:
        return grants.create_or_get_id(request)

    @module.http("DELETE", "/grants/{grant_id}", management=True)
    def revoke_access(grant_id: UUID) -> DeleteResult:
        if not grants.delete(grant_id):
            raise http_error(404, "Grant not found.")
        return {"deleted": True}
