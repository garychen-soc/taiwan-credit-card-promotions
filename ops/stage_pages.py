"""Bound the Pages artifact while keeping all historical releases in Git."""
import json
from pathlib import Path
import shutil


def stage(source, destination):
    releases = source / "data/releases"
    current = json.loads((source / "data/release.json").read_bytes())["release_id"]
    snapshots = sorted((json.loads(p.read_bytes())["generated_at"], p.parent.name)
                       for p in releases.glob("*/manifest.json") if p.parent.name != current)
    keep = {current, *(name for _, name in snapshots[-6:])}
    if not (releases / current / "manifest.json").is_file():
        raise ValueError("Missing current release")
    shutil.copytree(source, destination, ignore=lambda path, names:
                    set(names) - keep if Path(path) == releases else set())


if __name__ == "__main__":
    stage(Path("docs"), Path("_site"))
