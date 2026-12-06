import hashlib
import hmac
import os
import secrets
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from ...cards import CardDefinition
from ...hooks import Principal, internal_access
from ...module import http_error


class AppRecord(BaseModel):
    name: str
    enabled: bool = True
    credential_hash: str


class AppCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


class AppUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    enabled: bool | None = None


class ApplicationInfo(BaseModel):
    id: UUID
    name: str
    enabled: bool


class ApplicationCredential(BaseModel):
    id: UUID
    credential: str


class CreatedApplication(ApplicationCredential):
    name: str


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def register(module):
    apps = module.card(CardDefinition(
        AppRecord, "sys_app_registry",
        columns={"name": "text", "enabled": "boolean", "credential_hash": "text"},
        name="application", expose=False, management=True,
    ))
    admin_token = os.environ["CROCUTA_ADMIN_TOKEN"]
    if len(admin_token) < 32:
        raise ValueError("CROCUTA_ADMIN_TOKEN must contain at least 32 characters.")
    admin_hash = digest(admin_token)

    @module.hooks.on("request_context")
    def authenticate(credential):
        if hmac.compare_digest(digest(credential), admin_hash):
            return Principal(None, admin=True)
        app_id, separator, _ = credential.partition(".")
        if not separator:
            return None
        try:
            identifier = UUID(app_id)
        except ValueError:
            return None
        with internal_access():
            saved = apps.get_id(identifier)
        if saved is None:
            return None
        if saved["enabled"] and hmac.compare_digest(digest(credential), saved["credential_hash"]):
            return Principal(identifier)
        return None

    @module.http("GET", "/apps", management=True)
    def list_apps() -> list[ApplicationInfo]:
        return [
            {"id": saved["id"], "name": saved["name"], "enabled": saved["enabled"]}
            for saved in apps.list_ids()
        ]

    @module.http("POST", "/apps", management=True)
    def create_app(request: AppCreate) -> CreatedApplication:
        app_id = uuid4()
        credential = f"{app_id}.{secrets.token_urlsafe(32)}"
        apps.create(AppRecord(
            name=request.name, credential_hash=digest(credential),
        ), record_id=app_id)
        return {"id": app_id, "name": request.name, "credential": credential}

    @module.http("PATCH", "/apps/{app_id}", management=True)
    def update_app(app_id: UUID, request: AppUpdate) -> ApplicationInfo:
        saved = apps.patch(app_id, request.model_dump(exclude_none=True))
        if saved is None:
            raise http_error(404, "Application not found.")
        return {"id": app_id, "name": saved.name, "enabled": saved.enabled}

    @module.http("POST", "/apps/{app_id}/credential", management=True)
    def reset_credential(app_id: UUID) -> ApplicationCredential:
        credential = f"{app_id}.{secrets.token_urlsafe(32)}"
        saved = apps.patch(app_id, {"credential_hash": digest(credential)})
        if saved is None:
            raise http_error(404, "Application not found.")
        return {"id": app_id, "credential": credential}
