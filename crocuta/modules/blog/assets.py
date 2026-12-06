from base64 import urlsafe_b64encode
from mimetypes import guess_type
from typing import Annotated
from uuid import UUID

from fastapi import Response
from pydantic import BaseModel, ConfigDict

from ...cards import CardDefinition, CardStore
from ...module import Module, http_error, request_body
from .cards import AssetPath


class BlogAsset(BaseModel):
    model_config = ConfigDict(ser_json_bytes="base64")

    path: AssetPath
    data: bytes


class AssetReference(BaseModel):
    id: UUID
    path: AssetPath


def register_assets(module: Module) -> CardStore[BlogAsset]:
    assets = module.card(CardDefinition(
        model=BlogAsset, table="blog_assets", unique=("path",),
        columns={"path": "text", "data": "bytea"}, name="asset", expose=False,
    ))

    @module.http("PUT", "/assets", requires=(assets.operation("create"), assets.operation("read")),
                 description="按站内路径保存博客图片")
    def put_asset(path: AssetPath, data: Annotated[bytes, request_body("application/octet-stream")]) -> AssetReference:
        if not data:
            raise http_error(422, "Blog asset is empty.")
        saved = assets.create_or_get_id(BlogAsset(path=path, data=data))
        if saved["data"] != urlsafe_b64encode(data).decode("ascii"):
            raise http_error(409, "This path already contains a different blog asset.")
        return AssetReference(id=saved["id"], path=saved["path"])

    @module.http("GET", "/assets/{asset_id}", requires=(assets.operation("read"),),
                 description="按 ID 下载博客图片", response_media_type="application/octet-stream")
    def read_asset(asset_id: UUID):
        asset = assets.get(asset_id)
        if asset is None:
            raise http_error(404, "Blog asset not found.")
        return Response(asset.data, media_type=guess_type(asset.path)[0] or "application/octet-stream",
                        headers={"X-Blog-Asset-Path": asset.path})

    return assets
