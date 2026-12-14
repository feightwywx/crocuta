from asyncio import to_thread
from typing import Annotated
from uuid import UUID

from fastapi import Body, Query

from ...cards import CardDefinition
from ...module import Module, http_error, request_body, text_response
from .article import BlogRecord, ImportConflict, InvalidMarkdown, TitleUpdate, import_article
from .assets import register_assets
from .cards import BlogCard, export_markdown
from .comments import Slug, register_comments
from .sync import register_sync


def require_card(record: BlogRecord | None) -> BlogCard:
    if record is None:
        raise http_error(404, "Blog card not found.")
    return record.to_card()


def register(module: Module) -> None:
    assets = register_assets(module)
    cards = module.card(CardDefinition(
        model=BlogRecord,
        table="blog_article",
        key="slug",
        columns={
            "slug": "text", "title": "text",
            "category": "text", "created": "timestamptz", "modified": "timestamptz",
            "tags": "text[]", "cover": "text", "content": "text", "asset_ids": "uuid[]",
            "is_publish": "boolean", "password": "jsonb", "preferred_style": "jsonb",
        },
        nullable=("modified", "cover", "password", "preferred_style"),
        name="article",
    ))
    register_sync(module, cards, assets)

    def validate_assets(asset_ids: list[UUID]) -> list[UUID]:
        ids = list(dict.fromkeys(asset_ids))
        for asset_id in ids:
            if assets.get(asset_id) is None:
                raise http_error(422, f"Unknown blog asset: {asset_id}")
        return ids

    @module.http("PUT", "/{slug}/import", requires=(cards.operation("create"),),
                 description="导入 Markdown，重复导入需要 article/read，元数据或正文与当前文章不同时返回 409")
    def import_post(slug: Slug, markdown: Annotated[bytes, request_body("text/markdown")],
                    asset_ids: Annotated[list[UUID] | None, Query()] = None) -> BlogCard:
        try:
            return import_article(cards, slug, markdown, validate_assets(asset_ids or []))
        except InvalidMarkdown as exc:
            raise http_error(422, str(exc)) from exc
        except ImportConflict as exc:
            raise http_error(409, str(exc)) from exc

    @module.http("GET", "", requires=(cards.operation("read"),), description="列出博客文章")
    def list_posts() -> list[BlogCard]:
        return [record.to_card() for record in cards.list()]

    @module.http("GET", "/{slug}", requires=(cards.operation("read"),), description="按 slug 读取文章")
    def get_post(slug: Slug) -> BlogCard:
        return require_card(cards.get(slug))

    @module.http("PATCH", "/{slug}", requires=(cards.operation("update"),), description="修改文章标题")
    def update_title(slug: Slug, update: TitleUpdate) -> BlogCard:
        return require_card(cards.patch(slug, {"title": update.title}))

    @module.http("PUT", "/{slug}/assets", requires=(cards.operation("update"), assets.operation("read")),
                 description="设置文章使用的博客图片 ID 列表")
    def update_asset_ids(slug: Slug, asset_ids: Annotated[list[UUID], Body()]) -> BlogCard:
        return require_card(cards.patch(slug, {"asset_ids": validate_assets(asset_ids)}))

    @module.http("GET", "/{slug}/export", requires=(cards.operation("read"),),
                 description="导出单篇文章为 Markdown", response_media_type="text/markdown")
    def export_post(slug: Slug):
        card = require_card(cards.get(slug))
        return text_response(
            export_markdown(card),
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="{slug}.md"'},
        )

    @module.mcp("read_blog_post", requires=(cards.operation("read"),))
    async def read_blog_post(slug: str) -> BlogCard:
        """Read one imported drwf.ink article by its filename without .md."""
        record = await to_thread(cards.get, slug)
        if record is None:
            raise ValueError("Blog card not found.")
        return record.to_card()

    register_comments(module)
