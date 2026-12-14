"""Blog card models and their Markdown export format."""

from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, create_model

SLUG_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$"
Title = Annotated[str, StringConstraints(pattern=r"\S", max_length=500)]
CoverPath = Annotated[str, StringConstraints(pattern=r"^/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*$")]
ASSET_PATH_PATTERN = r"^/statics/blog/[0-9]{4}/[0-9]{2}/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(?:png|jpe?g|gif|webp|avif)$"
AssetPath = Annotated[str, StringConstraints(pattern=ASSET_PATH_PATTERN)]
BLOG_TIMEZONE = timezone(timedelta(hours=8))


def parse_blog_timestamp(value: str | date) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            value = value.replace(tzinfo=BLOG_TIMEZONE)
        return value.astimezone(UTC)
    if isinstance(value, date):
        return datetime.combine(value, time.min, BLOG_TIMEZONE).astimezone(UTC)
    raise ValueError("Expected an ISO date or timestamp.")


BlogTimestamp = Annotated[datetime, BeforeValidator(parse_blog_timestamp)]


class PreferredStyle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    font: Literal["sans", "serif"]


# "pass" is a Python keyword. Keep the same field name in YAML, JSON and storage.
ArticlePassword = create_model(
    "ArticlePassword",
    __config__=ConfigDict(extra="forbid"),
    hint=(str | None, None),
    **{"pass": (str, Field(min_length=1))},
)


class BlogMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    category: str
    created: BlogTimestamp
    modified: BlogTimestamp | None = None
    tags: list[str]
    cover: CoverPath | None = None
    is_publish: bool = True
    password: ArticlePassword | None = None
    preferred_style: PreferredStyle | None = None


class BlogPost(BlogMetadata):
    content: str
    asset_ids: list[UUID] = Field(default_factory=list)


class BlogCard(BlogPost):
    slug: str
    source_repo: str
    source_path: str


def export_markdown(card: BlogCard) -> str:
    fields = card.model_dump(include=set(BlogMetadata.model_fields), exclude_defaults=True)
    for name in ("created", "modified"):
        if name in fields:
            local = fields[name].astimezone(BLOG_TIMEZONE)
            fields[name] = local.replace(tzinfo=None).isoformat(sep=" ")
    header = yaml.safe_dump(fields, allow_unicode=True, sort_keys=False)
    return f"---\n{header}---\n{card.content}"
