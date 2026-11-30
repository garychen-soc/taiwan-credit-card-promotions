#!/usr/bin/env python3
"""Validate the deployable layered GitHub Pages data set."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.version_frontend_assets import versioned_html
DATA_ROOT = ROOT / "docs" / "data"
INDEX_PATH = DATA_ROOT / "promotions.json"
REGISTRATION_FEED_PATH = ROOT / "docs" / "calendars" / "registration.ics"
MAX_INDEX_GZIP_BYTES = 100_000


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"Expected an object in {path}")
    return value


def validate(data_root: Path = DATA_ROOT) -> dict[str, int]:
    if (ROOT / "docs/index.html").read_text(encoding="utf-8") != versioned_html(ROOT / "docs"):
        raise ValueError("frontend asset cache versions do not match their content")
    sys.path.insert(0, str(ROOT / "src"))
    index_path = data_root / "promotions.json"
    index = load_json(index_path)
    schema_version = index.get("schema_version")
    if not isinstance(schema_version, int):
        raise ValueError("promotions.json must contain an integer schema_version")
    catalog = index.get("catalog")
    if not isinstance(catalog, dict):
        raise ValueError("promotions.json is missing catalog metadata")

    bank_files = catalog.get("bank_files")
    if not isinstance(bank_files, dict) or not bank_files:
        raise ValueError("catalog.bank_files must contain at least one bank shard")

    index_activities = index.get("activities")
    if not isinstance(index_activities, list):
        raise ValueError("promotions.json activities must be a list")
    if any(not item.get("registration_required") for item in index_activities):
        raise ValueError("the first-load index may only contain registration activities")
    expected_index_count = int(catalog.get("registration_index_count") or 0)
    if len(index_activities) != expected_index_count:
        raise ValueError(
            f"registration index count mismatch: {len(index_activities)} != "
            f"{expected_index_count}"
        )

    by_id: dict[str, dict] = {}
    activity_ids: set[str] = set()
    detail_refs: set[str] = set()
    bank_activity_count = 0
    for bank_id, reference in bank_files.items():
        if not isinstance(reference, str) or not reference.startswith("banks/"):
            raise ValueError(f"invalid bank shard reference for {bank_id}: {reference!r}")
        if not (data_root / reference).resolve().is_relative_to(data_root.resolve()):
            raise ValueError("bank reference escapes data root")
        bank = load_json(data_root / reference)
        if not index.get("generated_at") or bank.get("generated_at") != index["generated_at"]:
            raise ValueError(f"generation mismatch in {reference}")
        if bank.get("schema_version") != schema_version:
            raise ValueError(f"schema_version mismatch in {reference}")
        if bank.get("bank_id") != bank_id:
            raise ValueError(f"bank id mismatch in {reference}")
        activities = bank.get("activities")
        if not isinstance(activities, list):
            raise ValueError(f"activities must be a list in {reference}")
        if int(bank.get("activity_count") or 0) != len(activities):
            raise ValueError(f"activity_count mismatch in {reference}")
        bank_activity_count += len(activities)
        for activity in activities:
            timing_contracts = activity.get("registration_timing_contracts")
            if not isinstance(timing_contracts, list):
                raise ValueError(
                    f"registration_timing_contracts must be a list in {reference}"
                )
            activity_id = str(activity.get("id") or "")
            if not activity_id:
                raise ValueError(f"activity without id in {reference}")
            if activity_id in activity_ids:
                raise ValueError(f"duplicate activity id: {activity_id}")
            activity_ids.add(activity_id)
            by_id[activity_id] = activity
            detail_ref = activity.get("detail_ref")
            if isinstance(detail_ref, str) and detail_ref:
                if Path(detail_ref).stem != activity_id:
                    raise ValueError(f"detail reference does not match {activity_id}")
                detail_refs.add(detail_ref)

    index_ids = [item.get("id") for item in index_activities]
    if len(set(index_ids)) != len(index_ids) or any(by_id.get(item.get("id")) != item for item in index_activities):
        raise ValueError("registration index does not match bank shards")

    expected_activity_count = int(catalog.get("activity_count") or 0)
    if bank_activity_count != expected_activity_count:
        raise ValueError(
            f"catalog activity count mismatch: {bank_activity_count} != "
            f"{expected_activity_count}"
        )

    expected_reminders = {}
    for reference in detail_refs:
        if not reference.startswith("activities/"):
            raise ValueError(f"invalid detail reference: {reference!r}")
        if not (data_root / reference).resolve().is_relative_to(data_root.resolve()):
            raise ValueError("detail reference escapes data root")
        detail = load_json(data_root / reference)
        if detail.get("schema_version") != schema_version:
            raise ValueError(f"schema_version mismatch in {reference}")
        expected_id = Path(reference).stem
        if detail.get("activity_id") != expected_id:
            raise ValueError(f"activity id mismatch in {reference}")
        if index.get("data_model") == "evidence_bound_offers_v2":
            from card_promotions_monitor.v2 import validate_offer
            item = {**by_id[expected_id], **detail, "id": expected_id}
            validate_offer(item)
            if item["registration_required"] and item["official_status"] not in {"ended_by_official", "cancelled", "registration_closed"}:
                for window in detail["registration_windows"]:
                    if window["verification"] != "supported" or window["precision"] != "datetime":
                        continue
                    start = datetime.fromisoformat(window["start"])
                    if start < datetime.fromisoformat(index["generated_at"]):
                        continue
                    uid = window.get("calendar_uid") or window["action_id"] + "@card-promotion-radar"
                    if uid in expected_reminders:
                        raise ValueError(f"duplicate reminder identity: {uid}")
                    expected_reminders[uid] = start.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    compressed_size = len(gzip.compress(index_path.read_bytes()))
    if compressed_size >= MAX_INDEX_GZIP_BYTES:
        raise ValueError(
            f"first-load index is too large: {compressed_size} gzip bytes "
            f"(limit {MAX_INDEX_GZIP_BYTES - 1})"
        )

    feed = (data_root.parent / "calendars/registration.ics").read_text(encoding="utf-8")
    if not feed.startswith("BEGIN:VCALENDAR\n") and not feed.startswith("BEGIN:VCALENDAR\r\n"):
        raise ValueError("registration feed must start with BEGIN:VCALENDAR")
    if "X-WR-CALNAME:信用卡活動登錄提醒" not in feed:
        raise ValueError("registration feed is missing its calendar name")
    event_count = feed.count("BEGIN:VEVENT")
    if feed.count("BEGIN:VALARM") != event_count - feed.count("STATUS:CANCELLED"):
        raise ValueError("each registration feed event must have a reminder")
    uids = re.findall(r"^UID:(.+)$", feed, flags=re.MULTILINE)
    normalized_uids = [value.rstrip("\r") for value in uids]
    if len(normalized_uids) != event_count or len(set(normalized_uids)) != event_count:
        raise ValueError("registration feed event UIDs must be present and unique")
    if not feed.rstrip().endswith("END:VCALENDAR"):
        raise ValueError("registration feed must end with END:VCALENDAR")
    if any(len(line.encode("utf-8")) > 75 for line in feed.splitlines()):
        raise ValueError("registration feed contains a line longer than 75 octets")

    if index.get("data_model") == "evidence_bound_offers_v2":
        from card_promotions_monitor.cli import implementation_manifest
        if index.get("implementation_sha256") != implementation_manifest()["sha256"]:
            raise ValueError("candidate was built with different runtime sources")
        from card_promotions_monitor.calendar_feed import parse_feed_events
        actual_reminders = {event["UID"]: event["DTSTART"] for event in parse_feed_events(feed)
                            if event.get("STATUS") != "CANCELLED"}
        if actual_reminders != expected_reminders:
            raise ValueError("calendar differs from confirmed future registration times")
        pointer = load_json(data_root / "release.json")
        if not re.fullmatch(r"[a-f0-9]{20}", pointer.get("release_id", "")):
            raise ValueError("invalid release identity")
        release_root = data_root / "releases" / pointer["release_id"]
        manifest = load_json(release_root / "manifest.json")
        if manifest.get("release_id") != pointer["release_id"] or manifest.get("generated_at") != index.get("generated_at"):
            raise ValueError("release identity/generation mismatch")
        required_files = {"promotions.json", "registration.ics", *bank_files.values(), *detail_refs}
        if set(manifest["files"]) != required_files:
            raise ValueError("release manifest does not cover every published shard")
        for reference, expected_hash in manifest["files"].items():
            path = (release_root / reference).resolve()
            if reference.startswith(("banks/", "activities/")) and path.read_bytes() != (data_root / reference).read_bytes():
                raise ValueError(f"compatibility and release shard differ: {reference}")
            if not path.is_relative_to(release_root.resolve()) or hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
                raise ValueError(f"release integrity mismatch: {reference}")
        if (release_root / "promotions.json").read_bytes() != index_path.read_bytes():
            raise ValueError("release and compatibility index differ")
        if (release_root / "registration.ics").read_text() != feed:
            raise ValueError("release and subscription feed differ")
        validations = index.get("bank_validation", [])
        if {row["bank_id"] for row in validations} != {row["id"] for row in index["sources"]}:
            raise ValueError("bank validation coverage does not match published banks")

    return {
        "index_activities": len(index_activities),
        "catalog_activities": bank_activity_count,
        "detail_files": len(detail_refs),
        "index_gzip_bytes": compressed_size,
        "feed_events": event_count,
        "feed_rrules": feed.count("RRULE:"),
    }


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", type=Path, default=DATA_ROOT)
    result = validate(parser.parse_args().data_root)
    print(
        "Public artifacts valid: "
        f"index={result['index_activities']}, "
        f"catalog={result['catalog_activities']}, "
        f"details={result['detail_files']}, "
        f"index_gzip={result['index_gzip_bytes']} bytes, "
        f"feed_events={result['feed_events']}, "
        f"feed_rrules={result['feed_rrules']}"
    )
