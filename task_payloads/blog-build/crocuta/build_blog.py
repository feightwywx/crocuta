"""Build drwf.ink with the current cards from the Crocuta HTTP API."""

import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

from pydantic import TypeAdapter

from .modules.blog.cards import SLUG_PATTERN, BlogCard, export_markdown

SITE_REVISION = "c23bcbfad5f1307cb32874fab723a2078220ae97"
SITE_ARCHIVE = f"https://codeload.github.com/feightwywx/drwf.ink/tar.gz/{SITE_REVISION}"


def build_blog(api_url: str, output: Path) -> None:
    cards_url = f"{api_url.rstrip('/')}/api/blog"
    print(f"Reading blog cards from {cards_url}.", flush=True)
    request = Request(cards_url, headers={"Authorization": f"Bearer {os.environ['CROCUTA_API_TOKEN']}"})
    with urlopen(request, timeout=30) as response:
        cards = TypeAdapter(list[BlogCard]).validate_json(response.read())
    if not cards:
        raise ValueError("Import at least one blog card before building.")

    with TemporaryDirectory(prefix="crocuta-blog-") as workspace:
        root = Path(workspace)
        print(f"Preparing drwf.ink at {SITE_REVISION[:7]}.", flush=True)
        with urlopen(SITE_ARCHIVE, timeout=60) as response:
            with tarfile.open(fileobj=response, mode="r|gz") as archive:
                archive.extractall(root, filter="data")
        site = root / f"drwf.ink-{SITE_REVISION}"

        for card in cards:
            if not re.fullmatch(SLUG_PATTERN, card.slug):
                raise ValueError(f"Invalid blog slug: {card.slug!r}")
            (site / "blog" / f"{card.slug}.md").write_bytes(export_markdown(card).encode("utf-8"))
        print(f"Exported {len(cards)} blog cards. Building the site.", flush=True)

        env = {**os.environ, "NEXT_TELEMETRY_DISABLED": "1"}
        subprocess.run(
            ["corepack", "yarn", "install", "--immutable"], cwd=site, env=env, check=True, timeout=300
        )
        subprocess.run(["corepack", "yarn", "build"], cwd=site, env=env, check=True, timeout=300)

        output.mkdir(parents=True, exist_ok=True)
        shutil.copytree(site / ".next", output / ".next", ignore=shutil.ignore_patterns("cache"))


if __name__ == "__main__":
    build_blog(os.environ["CROCUTA_API_URL"], Path(os.environ["TASK_OUTPUT_DIR"]))
