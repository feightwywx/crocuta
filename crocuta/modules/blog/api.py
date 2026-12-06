from asyncio import to_thread
from typing import Annotated

from ...cards import CardDefinition
from ...module import Module, http_error, request_body, text_response
from .article import BlogRecord, ImportConflict, InvalidMarkdown, TitleUpdate, import_article
from .cards import BlogCard, export_markdown
from .comments import Slug, register_comments


def require_card(record: BlogRecord | None) -> BlogCard:
    if record is None:
        raise http_error(404, "Blog card not found.")
    return record.to_card()


def register(module: Module) -> None:
    cards = module.card(CardDefinition(
        model=BlogRecord,
        table="blog_article",
        key="slug",
        columns={
            "slug": "text", "source_sha256": "text", "title": "text",
            "category": "text", "created": "timestamptz", "modified": "timestamptz",
            "tags": "text[]", "content": "text",
        },
        nullable=("modified",),
        name="article",
    ))

    @module.http("PUT", "/{slug}/import", requires=(cards.operation("create"),),
                 description="导入 Markdown，重复导入返回已有文章时还需要 article/read")
    def import_post(slug: Slug, markdown: Annotated[bytes, request_body("text/markdown")]) -> BlogCard:
        try:
            return import_article(cards, slug, markdown)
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
