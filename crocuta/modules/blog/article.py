import hashlib
import re
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from ...cards import CardStore
from .cards import BlogCard, BlogMetadata, BlogPost, Title

SOURCE_REPO = "https://github.com/feightwywx/drwf.ink"
FRONT_MATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)^---[ \t]*(?:\r?\n|\Z)", re.M | re.S)


class InvalidMarkdown(ValueError):
    pass


class ImportConflict(ValueError):
    pass


class BlogRecord(BlogPost):
    slug: str
    source_sha256: str

    def to_card(self) -> BlogCard:
        return BlogCard(
            **self.model_dump(exclude={"source_sha256"}),
            source_repo=SOURCE_REPO,
            source_path=f"blog/{self.slug}.md",
        )


class TitleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title

    @field_validator("title")
    @classmethod
    def reject_null_character(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Title contains a null character.")
        return value


def parse_markdown(raw: bytes) -> BlogPost:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidMarkdown("Markdown must be UTF-8.") from exc
    if "\x00" in text:
        raise InvalidMarkdown("Markdown contains a null character.")
    header = FRONT_MATTER.match(text)
    if header is None:
        raise InvalidMarkdown("Expected YAML front matter between --- lines.")
    try:
        fields = yaml.safe_load(header[1])
        if isinstance(fields, dict):
            fields.pop("summary", None)
        metadata = BlogMetadata.model_validate(fields)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_context=False, include_url=False)
        fields = ", ".join(str(error["loc"][0]) for error in errors if error["loc"])
        detail = f"Invalid front matter fields: {fields}." if fields else "Expected a YAML mapping."
        raise InvalidMarkdown(detail) from exc
    except (yaml.YAMLError, ValueError) as exc:
        raise InvalidMarkdown("Invalid YAML front matter.") from exc
    if any("\x00" in value for value in (metadata.title, metadata.category, *metadata.tags)):
        raise InvalidMarkdown("Front matter contains a null character.")
    return BlogPost(**metadata.model_dump(), content=text[header.end():])


def import_article(cards: CardStore[BlogRecord], slug: str, raw: bytes,
                   asset_ids: list[UUID]) -> BlogCard:
    post = parse_markdown(raw)
    source_hash = hashlib.sha256(raw).hexdigest()
    record = cards.create_or_get(BlogRecord(
        slug=slug, source_sha256=source_hash, **post.model_copy(update={"asset_ids": asset_ids}).model_dump(),
    ))
    if record.source_sha256 != source_hash:
        raise ImportConflict("This slug was already imported from different Markdown.")
    return record.to_card()
