"""Content-addressed receipts for public source documents, opt-in during updates."""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

_root: Path | None = None
_receipts: dict[str, dict] = {}
_lock = threading.RLock()


def configure_capture(root: Path | None) -> None:
    global _root
    with _lock:
        _root = root
        _receipts.clear()


def capture(result) -> None:
    with _lock:
        if _root is None:
            return
        content_hash = hashlib.sha256(result.text.encode("utf-8")).hexdigest()
        receipt = {"url": result.final_url, "requested_url": result.requested_url,
                   "status_code": result.status_code, "content_type": result.content_type,
                   "content_hash": content_hash,
                   "fetched_at": datetime.now(timezone.utc).isoformat()}
        _root.mkdir(parents=True, exist_ok=True)
        document_path = _root / f"{content_hash}.json"
        if not document_path.exists():
            temporary = document_path.with_suffix(".tmp")
            temporary.write_text(json.dumps({**receipt, "body": result.text}, ensure_ascii=False), encoding="utf-8")
            temporary.replace(document_path)
        _receipts[result.final_url] = receipt
        _receipts[result.requested_url] = receipt
        _receipts[content_hash] = receipt


def receipt_for(url: str) -> dict:
    with _lock:
        return dict(_receipts.get(url, {}))


def receipt_for_body(text: str) -> dict:
    return receipt_for(hashlib.sha256(text.encode("utf-8")).hexdigest())


def read_captured(receipt: dict) -> str:
    if _root is None or not receipt.get("content_hash"):
        return ""
    return json.loads((_root / f"{receipt['content_hash']}.json").read_text(encoding="utf-8"))["body"]


def load_receipts() -> None:
    """Recover public-document receipts for deterministic checkpoint replays."""
    with _lock:
        if _root is None:
            return
        for path in _root.glob("*.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            record.pop("body", None)
            for url in (record["url"], record["requested_url"], record["content_hash"]):
                if record.get("fetched_at", "") > _receipts.get(url, {}).get("fetched_at", ""):
                    _receipts[url] = record
