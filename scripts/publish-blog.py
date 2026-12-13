"""Publish a completed blog build to the static site's release directory."""

import argparse
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID


def publish(root: Path, dist: Path, run_id: UUID) -> None:
    index = dist / "index.html"
    if not index.is_file() or index.stat().st_size == 0:
        raise ValueError("The build is missing a nonempty dist/index.html.")

    current = root / "current"
    if current.exists() and not current.is_symlink():
        raise ValueError(f"{current} must be a symbolic link.")
    releases = root / "releases"
    releases.mkdir(exist_ok=True)
    release = releases / str(run_id)
    if release.exists() or release.is_symlink():
        raise FileExistsError(f"Release already exists: {release}")

    with TemporaryDirectory(prefix=".staging-", dir=releases) as stage:
        staged_release = Path(stage) / "site"
        shutil.copytree(dist, staged_release)
        os.rename(staged_release, release)

    with TemporaryDirectory(prefix=".publishing-", dir=root) as stage:
        link = Path(stage) / "current"
        link.symlink_to(release.relative_to(root), target_is_directory=True)
        os.replace(link, current)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("dist", type=Path)
    parser.add_argument("run_id", type=UUID)
    args = parser.parse_args()
    publish(args.root, args.dist, args.run_id)
