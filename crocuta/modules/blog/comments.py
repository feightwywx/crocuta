from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Request
from pydantic import (
    AfterValidator, AnyHttpUrl, AwareDatetime, BaseModel, EmailStr, IPvAnyAddress, StringConstraints,
)

from ...cards import CardDefinition
from ...module import Module, http_error
from .cards import SLUG_PATTERN

Slug = Annotated[str, StringConstraints(pattern=SLUG_PATTERN)]
CommentBody = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)]
CommentTimestamp = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(UTC))]


class CommentInput(BaseModel):
    body: CommentBody
    display_name: DisplayName = ""
    email: EmailStr | None = None
    website: AnyHttpUrl | None = None
    parent_id: UUID | None = None


class CommentFields(BaseModel):
    post_slug: str
    parent_id: UUID | None
    display_name: str
    website: str | None
    body: str
    created: CommentTimestamp
    modified: CommentTimestamp | None = None


class CommentRecord(CommentFields):
    email: str | None
    ua: str | None = None
    ip: IPvAnyAddress | None = None


class PublicComment(CommentFields):
    id: UUID


def register_comments(module: Module) -> None:
    cards = module.card(CardDefinition(
        model=CommentRecord,
        table="blog_comment",
        columns={
            "post_slug": "text", "parent_id": "uuid", "display_name": "text",
            "email": "text", "website": "text", "body": "text",
            "created": "timestamptz", "modified": "timestamptz", "ua": "text", "ip": "inet",
        },
        nullable=("parent_id", "email", "website", "modified", "ua", "ip"),
        name="comment",
        expose=False,
    ))

    @module.http("GET", "/{slug}/comments", requires=(cards.operation("read"),))
    def list_comments(slug: Slug) -> list[PublicComment]:
        comments = [
            PublicComment.model_validate(record)
            for record in cards.list_ids({"post_slug": slug})
        ]
        return sorted(comments, key=lambda comment: (comment.created, comment.id))

    @module.http("POST", "/{slug}/comments", status_code=201,
                 requires=(cards.operation("create"), cards.operation("read")))
    def create_comment(slug: Slug, comment: CommentInput, request: Request) -> PublicComment:
        if comment.parent_id is not None:
            parent = cards.get_id(comment.parent_id)
            if parent is None or parent["post_slug"] != slug:
                raise http_error(422, "Reply target must belong to the same article.")

        saved = cards.create(CommentRecord(
            post_slug=slug,
            parent_id=comment.parent_id,
            display_name=comment.display_name or "匿名",
            email=comment.email,
            website=str(comment.website) if comment.website else None,
            body=comment.body,
            created=datetime.now(UTC),
            ua=request.headers.get("user-agent"),
            ip=request.client.host if request.client else None,
        ))
        return PublicComment.model_validate(saved)
