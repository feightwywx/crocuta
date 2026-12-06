from base64 import urlsafe_b64decode
from hashlib import sha256
import re
from typing import Annotated
from uuid import UUID

from fastapi import Header, Response
from pydantic import BaseModel

from ...cards import CardConflict, CardStore
from ...module import Module, http_error, request_body
from .article import BlogRecord, InvalidMarkdown, parse_markdown
from .assets import BlogAsset
from .cards import ASSET_PATH_PATTERN, SLUG_PATTERN, BlogPost, export_markdown

ARTICLE = re.compile(SLUG_PATTERN.removesuffix("$") + r"\.md$")
ASSET = re.compile(ASSET_PATH_PATTERN)
REFERENCE = re.compile(r"(?<![A-Za-z0-9_.:/-])" + ASSET_PATH_PATTERN[1:-1] + r"""(?=$|[\s)"'<>\]])""")


class SyncFile(BaseModel):
    path: str
    revision: str


def revision(data: bytes) -> str:
    return sha256(data).hexdigest()


def markdown_bytes(article: BlogRecord) -> bytes:
    return export_markdown(article.to_card()).encode("utf-8")


def resource_ids(article: BlogPost, assets: CardStore[BlogAsset], *, required: bool) -> list[UUID]:
    paths = dict.fromkeys(REFERENCE.findall(article.content + "\n" + (article.cover or "")))
    ids = []
    for path in paths:
        asset_id = assets.find_id({"path": path})
        if asset_id is not None:
            ids.append(asset_id)
        elif required:
            raise http_error(422, f"Referenced file is missing: {path}")
    return list(dict.fromkeys(ids))


def register_sync(module: Module, articles: CardStore[BlogRecord], assets: CardStore[BlogAsset]) -> None:
    reads = (articles.operation("read"), assets.operation("read"))

    @module.http("GET", "/obsidian/files", requires=reads, description="列出 Obsidian 同步文件及其版本")
    def list_sync_files() -> list[SyncFile]:
        return [
            *(SyncFile(path=f"{article.slug}.md", revision=revision(markdown_bytes(article)))
              for article in articles.list()),
            *(SyncFile(path=asset.path[1:], revision=revision(asset.data)) for asset in assets.list()),
        ]

    @module.http("GET", "/obsidian/files/{path:path}", requires=reads, description="下载 Obsidian 同步文件",
                 response_media_type="application/octet-stream")
    def read_sync_file(path: str):
        if ARTICLE.fullmatch(path):
            article = articles.get(path.removesuffix(".md"))
            if article is not None:
                data = markdown_bytes(article)
                return Response(data, media_type="text/markdown",
                                headers={"ETag": f'"{revision(data)}"', "Cache-Control": "no-store"})
        elif ASSET.fullmatch("/" + path):
            asset = assets.find_one({"path": "/" + path})
            if asset is not None:
                return Response(asset.data, media_type="application/octet-stream",
                                headers={"ETag": f'"{revision(asset.data)}"', "Cache-Control": "no-store"})
        raise http_error(404, "Sync file not found.")

    @module.http("PUT", "/obsidian/files/{path:path}", requires=reads, description="按文件版本写入文章或图片")
    def write_sync_file(path: str, data: Annotated[bytes, request_body("application/octet-stream")],
                        if_match: Annotated[str | None, Header()] = None,
                        if_none_match: Annotated[str | None, Header()] = None) -> SyncFile:
        adding = if_none_match == "*" and if_match is None
        if not adding and (if_none_match is not None or not re.fullmatch(r'"[0-9a-f]{64}"', if_match or "")):
            raise http_error(428, "Supply If-Match for an update or If-None-Match: * for a new file.")
        expected = if_match.strip('"') if if_match else None

        try:
            if ARTICLE.fullmatch(path):
                slug = path.removesuffix(".md")
                try:
                    post = parse_markdown(data)
                except InvalidMarkdown as exc:
                    raise http_error(422, str(exc)) from exc
                ids = resource_ids(post, assets, required=True)
                if adding:
                    requested = BlogRecord(slug=slug, source_sha256=revision(data),
                                           **post.model_copy(update={"asset_ids": ids}).model_dump())
                    saved = articles.create_or_get(requested)
                    if markdown_bytes(saved) != markdown_bytes(requested):
                        raise CardConflict
                else:
                    existing = articles.get(slug)
                    if existing is None or revision(markdown_bytes(existing)) != expected:
                        raise CardConflict
                    previous_refs = set(resource_ids(existing, assets, required=False))
                    ids.extend(item for item in existing.asset_ids if item not in previous_refs and item not in ids)
                    saved = articles.patch(
                        slug, {**post.model_dump(), "asset_ids": ids},
                        matches=lambda current: (revision(markdown_bytes(current)) == expected
                                                 and current.asset_ids == existing.asset_ids),
                    )
                    if saved is None:
                        raise CardConflict
                return SyncFile(path=path, revision=revision(markdown_bytes(saved)))

            if ASSET.fullmatch("/" + path):
                if not data:
                    raise http_error(422, "Blog asset is empty.")
                if adding:
                    saved = assets.create_or_get_id(BlogAsset(path="/" + path, data=data))
                    if urlsafe_b64decode(saved["data"]) != data:
                        raise CardConflict
                else:
                    asset_id = assets.find_id({"path": "/" + path})
                    if asset_id is None or assets.patch(asset_id, {"data": data},
                                                       matches=lambda current: revision(current.data) == expected) is None:
                        raise CardConflict
                return SyncFile(path=path, revision=revision(data))
        except CardConflict as exc:
            raise http_error(412, "The file changed in Crocuta. Sync again before applying a conflict decision.") from exc
        raise http_error(422, "Use a slug.md file or a dated image under statics/blog/.")
