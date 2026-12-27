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

from .modules.drwf.blog.cards import ASSET_PATH_PATTERN, SLUG_PATTERN, BlogCard, export_markdown
from .modules.drwf.photography.cards import Photo

SITE_REVISION = "5891af25e145c3e3d2e00732acab5321628c4f14"
SITE_ARCHIVE = f"https://codeload.github.com/feightwywx/drwf.ink/tar.gz/{SITE_REVISION}"


def export_content(site: Path, cards: list[BlogCard], api_url: str, headers: dict[str, str]) -> None:
    blog = site / "blog"
    for source in blog.glob("*.md"):
        source.unlink()
    cards = [card for card in cards if card.is_publish]
    for card in cards:
        if not re.fullmatch(SLUG_PATTERN, card.slug):
            raise ValueError(f"Invalid blog slug: {card.slug!r}")
        (blog / f"{card.slug}.md").write_text(export_markdown(card), encoding="utf-8")

    ids = dict.fromkeys(asset_id for card in cards for asset_id in card.asset_ids)
    for asset_id in ids:
        request = Request(f"{api_url}/api/blog/assets/{asset_id}", headers=headers)
        with urlopen(request, timeout=30) as response:
            path = response.headers.get("X-Blog-Asset-Path", "")
            if not re.fullmatch(ASSET_PATH_PATTERN, path):
                raise ValueError(f"Invalid blog asset path: {path!r}")
            destination = site / "public" / path.lstrip("/")
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("wb") as output:
                shutil.copyfileobj(response, output)
    print(f"Exported {len(cards)} articles and {len(ids)} images. Building the site.", flush=True)


def export_photos(directory: Path, api_url: str, headers: dict[str, str]) -> list[Photo]:
    url = f"{api_url}/api/photography/photos"
    manifest = TypeAdapter(list[Photo])
    with urlopen(Request(url, headers=headers), timeout=30) as response:
        photos = manifest.validate_json(response.read())
    directory.mkdir()
    for photo in photos:
        request = Request(f"{url}/{photo.id}/image", headers=headers)
        with urlopen(request, timeout=60) as response, (directory / f"{photo.id}.jpg").open("wb") as out:
            shutil.copyfileobj(response, out)
    (directory / "manifest.json").write_bytes(manifest.dump_json(photos))
    print(f"Exported {len(photos)} photos.", flush=True)
    return photos


def verify_photos(site: Path, photos: list[Photo]) -> None:
    dist = site / "dist"
    wall = dist / "photography"
    images = dist / "statics" / "photography"
    ids = {str(photo.id) for photo in photos}
    pages = {path.parent.name for path in wall.glob("*/index.html")}
    expected = {images / id / name for id in ids for name in ("tile.webp", "view.webp")}
    files = {file for file in images.rglob("*") if file.is_file()}
    if not (wall / "index.html").is_file() or pages != ids or expected != files:
        raise ValueError("Photography output does not match the manifest.")


def build_blog(api_url: str, output: Path) -> None:
    api_url = api_url.rstrip("/")
    cards_url = f"{api_url}/api/blog"
    print(f"Reading blog cards from {cards_url}.", flush=True)
    headers = {"Authorization": f"Bearer {os.environ['CROCUTA_API_TOKEN']}"}
    request = Request(cards_url, headers=headers)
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
        if (site / "frontend").is_dir():
            site = site / "frontend"

        bundled_images = site / "public" / "statics" / "blog"
        if bundled_images.is_dir():
            shutil.rmtree(bundled_images)
        export_content(site, cards, api_url, headers)
        photos = export_photos(root / "photos", api_url, headers)

        env = {**os.environ, "ASTRO_TELEMETRY_DISABLED": "1"}
        subprocess.run(
            ["corepack", "yarn", "install", "--immutable"], cwd=site, env=env, check=True, timeout=300
        )
        subprocess.run(
            ["node", "scripts/prepare-photography.mjs", str(root / "photos")],
            cwd=site, env=env, check=True, timeout=600,
        )
        subprocess.run(["corepack", "yarn", "build"], cwd=site, env=env, check=True, timeout=300)

        verify_photos(site, photos)
        output.mkdir(parents=True, exist_ok=True)
        shutil.copytree(site / "dist", output / "dist")


if __name__ == "__main__":
    build_blog(os.environ["CROCUTA_API_URL"], Path(os.environ["TASK_OUTPUT_DIR"]))
