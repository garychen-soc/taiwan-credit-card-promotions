"""Content-bound OCR evidence; changed images invalidate reviewed extraction."""
from __future__ import annotations

import hashlib
import json
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).replace("毎", "每")


def load_image_terms(url: str, html: str, *, root: Path = ROOT, fetch_current: bool = True) -> dict | None:
    # Imported here to keep offline test/validator imports free of network work.
    from scripts.collect_sunny_images import Images, download
    parser = Images(url)
    parser.feed(html)
    if not parser.images:
        return None
    reviews_path = root / "config/source_image_reviews.json"
    if not reviews_path.exists():
        return None
    policy = json.loads(reviews_path.read_text()).get(url)
    if not policy:
        return None
    documents = []
    for image_url in parser.images:
        if fetch_current:
            media = download(image_url)
            digest = media["sha256"]
        else:
            digest = policy["image_hashes"][parser.images.index(image_url)]
        image_path = root / "data/source_media" / (digest + ".image")
        ocr_path = root / "data/source_ocr" / (digest + ".json")
        if not image_path.is_file() or not ocr_path.is_file():
            return None
        if hashlib.sha256(image_path.read_bytes()).hexdigest() != digest:
            raise ValueError("source image hash mismatch")
        record = json.loads(ocr_path.read_text())
        if record["image_sha256"] != digest:
            raise ValueError("OCR/image binding mismatch")
        documents.append({"url": image_url, "image_sha256": digest,
            "ocr_sha256": hashlib.sha256(ocr_path.read_bytes()).hexdigest(),
            "text": normalize(record["text"]), "recognizer": record["recognizer"],
            "width": record["width"], "height": record["height"],
            "line_count": len(record["lines"])})
    if [d["image_sha256"] for d in documents] != policy["image_hashes"]:
        return None
    if any(d["ocr_sha256"] != expected for d, expected in zip(documents, policy["ocr_hashes"])):
        return None
    text = "\n".join(d["text"] for d in documents if d["text"])
    # Reviewed excerpts are literal pieces of the transcript, never generated
    # substitute terms. A mismatched policy cannot unlock numeric claims.
    for quote in policy.get("reward_excerpts", []):
        if quote not in text:
            raise ValueError("reviewed reward excerpt no longer matches OCR")
    return {"method": "image_ocr", "normalization": "Unicode NFKC; 每/毎 glyph normalization", "documents": documents,
            "text": text, "text_hash": hashlib.sha256(text.encode()).hexdigest(), "review": policy}
