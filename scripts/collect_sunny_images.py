"""Archive all primary campaign images from Sunny's captured official pages."""
import hashlib
import json
import ssl
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit, quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from card_promotions_monitor.fetch import _SafeRedirectHandler, is_allowed_url, USER_AGENT


class Images(HTMLParser):
    def __init__(self, url):
        super().__init__()
        self.url, self.images = url, []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag != "img" or not attrs.get("src"):
            return
        url = urljoin(self.url, attrs["src"])
        path = urlsplit(url).path
        if ("/activityevent/" in path and "/activityevent/card/" not in path) or "/public/share/" in path:
            if not is_allowed_url(url, ["sunnybank.com.tw"]):
                raise ValueError("Campaign image left the official domain")
            if url not in self.images:
                self.images.append(url)


def download(url):
    parts = urlsplit(url)
    request_url = urlunsplit((parts.scheme, parts.netloc, quote(parts.path, safe="/%()_-.'"), parts.query, ""))
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl.create_default_context()), _SafeRedirectHandler(["sunnybank.com.tw"]))
    with opener.open(urllib.request.Request(request_url, headers={"User-Agent": USER_AGENT}), timeout=30) as response:
        raw = response.read(30_000_001)
        if len(raw) > 30_000_000 or not response.headers.get_content_type().startswith("image/"):
            raise ValueError("Invalid campaign image")
        digest = hashlib.sha256(raw).hexdigest()
        path = ROOT / "data/source_media" / (digest + ".image")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return {"url": url, "resolved_url": response.geturl(), "status_code": response.status,
                "content_type": response.headers.get_content_type(), "sha256": digest,
                "fetched_at": datetime.now(timezone.utc).isoformat(), "bytes": len(raw), "path": str(path)}


if __name__ == "__main__":
    (ROOT / "data/source_media").mkdir(parents=True, exist_ok=True)
    rows = json.loads((ROOT / "reports/v2-staging/sunny.json").read_text())["activities"]
    pages = []
    for row in rows:
        if row["source_document"].get("text_coverage") != "image_only":
            continue
        document = json.loads((ROOT / "data/source_documents" / (row["source_document"]["content_hash"] + ".json")).read_text())
        parser = Images(row["source_url"])
        parser.feed(document["body"])
        if not parser.images:
            raise ValueError(f"No primary images found: {row['id']}")
        pages.append({"offer_id": row["id"], "title": row["title"], "source_url": row["source_url"],
                      "html_hash": row["source_document"]["content_hash"], "image_urls": parser.images})
    urls = list(dict.fromkeys(url for page in pages for url in page["image_urls"]))
    with ThreadPoolExecutor(max_workers=6) as pool:
        media = list(pool.map(download, urls))
    by_url = {item["url"]: item for item in media}
    for page in pages:
        page["images"] = [by_url[url] for url in page.pop("image_urls")]
    output = ROOT / "data/source_media/sunny-images.json"
    output.write_text(json.dumps({"pages": pages, "images": media}, ensure_ascii=False, indent=2) + "\n")
    (ROOT / "data/source_media/ocr-input.json").write_text(json.dumps(media, ensure_ascii=False))
    print(json.dumps({"pages": len(pages), "images": len(media), "bytes": sum(m["bytes"] for m in media)}))
