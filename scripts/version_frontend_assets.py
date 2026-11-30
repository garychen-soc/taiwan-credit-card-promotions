"""Pin local JS/CSS URLs to content hashes to prevent mixed cached modules."""
import argparse
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def versioned_html(docs: Path) -> str:
    html = (docs / "index.html").read_text(encoding="utf-8")
    def replace(match):
        asset = docs / "assets" / match.group(1)
        version = hashlib.sha256(asset.read_bytes()).hexdigest()[:12]
        return f"./assets/{match.group(1)}?v={version}"
    return re.sub(r"\./assets/([A-Za-z0-9_.-]+\.(?:js|css))(?:\?v=[A-Za-z0-9_.-]+)?", replace, html)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    path = ROOT / "docs/index.html"
    expected = versioned_html(path.parent)
    if args.check:
        if path.read_text(encoding="utf-8") != expected:
            raise SystemExit("Stale frontend asset versions; run python3 scripts/version_frontend_assets.py")
    else:
        path.write_text(expected, encoding="utf-8")
