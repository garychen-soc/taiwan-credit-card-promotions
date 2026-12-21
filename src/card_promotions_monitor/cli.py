from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import re
import sys
import tempfile
from collections import Counter
from copy import deepcopy
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from math import ceil
from pathlib import Path
from zoneinfo import ZoneInfo

from .cache import activity_cache, bookkeeping_payload, new_cache_stats
from .calendar_feed import build_registration_feed, prepare_calendar_migration
from .extractors import (
    REGISTRATION_URL_DEFAULTS,
    _promotion_invariants,
    extract_cathay,
    extract_chb,
    extract_ctbc,
    extract_dbs,
    extract_esun,
    extract_first,
    extract_hncb,
    extract_kgi,
    extract_megabank,
    extract_obank,
    extract_scsb,
    extract_sinopac,
    extract_sunny,
    extract_taipei_fubon,
    extract_taishin,
    extract_tcbbank,
    extract_ubot,
    extract_yuanta,
    normalize_registration_url,
)
from .models import Promotion
from .v2 import compile_public_catalog, bank_validation, registration_relevant, action_is_supported, restore_pending_offers, refresh_pending_documents


ROOT = Path(__file__).resolve().parents[2]
SCHEMA_VERSION = 10
PUBLISH_GUARD_EXIT_CODE = 4
UPDATE_ALREADY_RUNNING_EXIT_CODE = 3
DNS_FAILURE_MARKERS = (
    "nodename nor servname provided",
    "name or service not known",
    "temporary failure in name resolution",
    "could not resolve host",
    "getaddrinfo failed",
)


def load_json(path: Path):
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def implementation_manifest() -> dict:
    """Bind a candidate to the actual local runtime, adapters and UI sources."""
    paths = set()
    for pattern in ("src/card_promotions_monitor/*.py", "docs/assets/*.js", "docs/assets/*.css",
                    "docs/index.html", "config/*.json", "scripts/update_data.py",
                    "scripts/validate_public_artifacts.py", "scripts/verify_candidate.py", "scripts/version_frontend_assets.py",
                    "scripts/recognize_source_images.swift", "scripts/collect_sunny_images.py"):
        paths.update(ROOT.glob(pattern))
    files = {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in sorted(paths) if path.is_file()}
    encoded = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {"sha256": hashlib.sha256(encoded).hexdigest(), "files": files}


@contextmanager
def update_lock(path: Path):
    """Prevent scheduled and manual refreshes from writing the same snapshot."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("promotion refresh already in progress") from exc
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _is_current_activity(item: dict, today: date) -> bool:
    if item.get("official_status") in {"ended_by_official", "cancelled"}:
        return False
    if registration_relevant(item, today):
        return True
    if item.get("verification", {}).get("spend_period") == "unknown":
        return True
    end_text = str(item.get("end_date") or "")
    if end_text:
        try:
            if date.fromisoformat(end_text) < today:
                return False
        except ValueError:
            pass
    return True


def _lifecycle_for(item: dict, today: date) -> str:
    if item.get("official_status") in {"ended_by_official", "cancelled"}:
        return "ended"
    if item.get("verification", {}).get("spend_period") == "unknown":
        return "unknown"
    start_text = str(item.get("start_date") or "")
    end_text = str(item.get("end_date") or "")
    try:
        if start_text and date.fromisoformat(start_text) > today:
            return "upcoming"
        if end_text and date.fromisoformat(end_text) < today:
            return "ended"
    except ValueError:
        return str(item.get("lifecycle") or "active")
    return "active"


def retain_failed_source_activities(
    activities: list[dict],
    health: list[dict],
    previous_payload: dict | None,
    now: datetime,
    cache_stats: dict,
) -> None:
    """Keep still-current verified activities when an entire source is unavailable."""
    if not isinstance(previous_payload, dict):
        return
    failed_source_ids = {
        item.get("id")
        for item in health
        if item.get("status") == "failed" and int(item.get("activity_count") or 0) == 0
    }
    if not failed_source_ids:
        return

    existing_ids = {item.get("id") for item in activities}
    retained_by_source: dict[str, int] = {}
    for cached in previous_payload.get("activities", []):
        if not isinstance(cached, dict):
            continue
        source_id = cached.get("bank_id")
        if source_id not in failed_source_ids or cached.get("id") in existing_ids:
            continue
        if not _is_current_activity(cached, now.date()):
            continue
        retained = deepcopy(cached)
        retained["lifecycle"] = _lifecycle_for(retained, now.date())
        activities.append(retained)
        existing_ids.add(retained.get("id"))
        retained_by_source[source_id] = retained_by_source.get(source_id, 0) + 1

    retained_total = sum(retained_by_source.values())
    cache_stats["source_fallback_activities"] = retained_total
    for item in health:
        retained_count = retained_by_source.get(item.get("id"), 0)
        if not retained_count:
            continue
        item["retained_activity_count"] = retained_count
        suffix = f"沿用上一版 {retained_count} 筆仍在效期內的活動；未視為本次成功讀取。"
        item["message"] = f"{item.get('message', '').strip()} {suffix}".strip()


def assess_publish_guard(payload: dict, previous_payload: dict | None) -> dict:
    raw_health = payload.get("source_health", [])
    health = [item for item in raw_health if isinstance(item, dict)] if isinstance(raw_health, list) else []
    invalid_health = not health or len(health) != len(raw_health) or any(
        item.get("status") not in {"complete", "partial", "failed"} for item in health)
    source_total = len(health)
    source_failed = sum(1 for item in health if item.get("status") == "failed")
    dns_failures = sum(
        1
        for item in health
        if any(
            marker in str(item.get("message") or "").lower()
            for marker in DNS_FAILURE_MARKERS
        )
    )
    candidate_fallback = int(
        payload.get("cache", {}).get("source_fallback_activities") or 0
    )
    candidate_active = max(
        0,
        int(payload.get("summary", {}).get("active_or_upcoming") or 0)
        - candidate_fallback,
    )
    previous_active = 0
    if isinstance(previous_payload, dict):
        previous_fallback = int(
            previous_payload.get("cache", {}).get("source_fallback_activities") or 0
        )
        previous_active = max(
            0,
            int(previous_payload.get("summary", {}).get("active_or_upcoming") or 0)
            - previous_fallback,
        )
    drop_ratio = (
        max(0.0, 1 - (candidate_active / previous_active))
        if previous_active
        else 0.0
    )

    previous_source_counts = {
        str(item.get("id")): int(item.get("activity_count") or 0)
        for item in (
            previous_payload.get("source_health", [])
            if isinstance(previous_payload, dict)
            else []
        )
        if isinstance(item, dict) and item.get("id")
    }
    # Activities that expired since the last publish are expected to disappear;
    # compare against the previous snapshot's still-current activities only.
    previous_activities = (
        previous_payload.get("activities", [])
        if isinstance(previous_payload, dict)
        else []
    )
    try:
        guard_today = datetime.fromisoformat(str(payload.get("generated_at") or "")).date()
    except ValueError:
        guard_today = None
    if previous_activities and guard_today is not None:
        current_counts = Counter(
            str(item.get("bank_id"))
            for item in previous_activities
            if isinstance(item, dict) and _is_current_activity(item, guard_today)
        )
        previous_source_counts = {
            source_id: current_counts.get(source_id, 0)
            for source_id in previous_source_counts
        }
    def intact_fallback(source: dict, expected: int) -> bool:
        # Only a single unavailable bank can use a complete, non-actionable
        # listing. Never treat retained rows as fresh in health or global counts.
        if (source_failed != 1 or dns_failures or source.get("status") != "failed"
                or source.get("activity_count") != 0 or guard_today is None
                or source.get("retained_activity_count") != expected or candidate_fallback != expected):
            return False
        old = [a for a in previous_activities if a.get("bank_id") == source["id"]
               and _is_current_activity(a, guard_today)]
        new = [a for a in payload.get("activities", []) if a.get("bank_id") == source["id"]]
        if len(old) != expected or len(new) != expected or len({a["id"] for a in old}) != expected:
            return False
        if any(a.get("registration_required") or a.get("registration_windows")
               or a.get("verification", {}).get("title") != "listing_only" for a in new):
            return False
        def identity(row):
            return tuple(row.get(k) for k in ("id", "source_url", "title", "terms_raw"))
        return all(a.get("source_url") and a.get("title") for a in old) and (
            {identity(a) for a in old} == {identity(a) for a in new})

    has_source_activity_regression = any(
        previous_count > 0
        and (1 - (int(item.get("activity_count") or 0) / previous_count)) > 0.4
        and not intact_fallback(item, previous_count)
        for item in health
        if (previous_count := previous_source_counts.get(str(item.get("id"))))
        is not None
    )

    reason_codes: list[str] = ["invalid_source_health"] if invalid_health else []
    if source_total and dns_failures >= max(3, ceil(source_total * 0.5)):
        reason_codes.append("systemic_dns_failure")
    if source_total and source_failed >= ceil(source_total * 0.8):
        reason_codes.append("catastrophic_source_failure")
    if previous_active and source_failed >= 2 and drop_ratio >= 0.5:
        reason_codes.append("catastrophic_activity_regression")
    if has_source_activity_regression:
        reason_codes.append("source_activity_regression")

    blocked = bool(reason_codes)
    return {
        "status": "blocked" if blocked else "passed",
        "blocked": blocked,
        "reason_codes": reason_codes,
        "source_total": source_total,
        "source_failed": source_failed,
        "dns_failures": dns_failures,
        "candidate_active_or_upcoming": candidate_active,
        "previous_active_or_upcoming": previous_active,
        "activity_drop_percent": round(drop_ratio * 100, 1),
        "published_snapshot_preserved": blocked and isinstance(previous_payload, dict),
    }


def write_json_atomic(path: Path, payload: dict, *, compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, ensure_ascii=False, **({"separators": (",", ":")} if compact else {"indent": 2})) + "\n"
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            handle.write(encoded)
            temporary_path = Path(handle.name)
        temporary_path.replace(path)
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()


def write_text_atomic(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            handle.write(value)
            temporary_path = Path(handle.name)
        temporary_path.replace(path)
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()


INTERNAL_ACTIVITY_FIELDS = {
    "source_entry_url",
    "source_fingerprint",
    "observed_at",
    "last_detail_checked_at",
}
DERIVED_ACTIVITY_FIELDS = {"lifecycle", "high_return"}
DETAIL_ACTIVITY_FIELDS = {"registration_text", "terms_raw", "terms_sections", "offer_v2", "source_links", "source_headings", "source_document", "source_aliases", "source_listing", "source_extraction", "source_alternate_evidence"}
DEDUPLICATION_IGNORED_FIELDS = {
    "id",
    "source_url",
    "source_entry_url",
    "source_fingerprint",
    "observed_at",
    "last_detail_checked_at",
    "official_status",
    "lifecycle",
    "high_return",
    "parent_activity_id",
}


def _deduplication_signature(activity: dict) -> str:
    visible = {
        key: value
        for key, value in activity.items()
        if key not in DEDUPLICATION_IGNORED_FIELDS
    }
    encoded = json.dumps(
        visible,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _has_deduplication_evidence(activity: dict) -> bool:
    return bool(
        len(str(activity.get("terms_raw") or "")) >= 100
        or activity.get("registration_windows")
        or len(str(activity.get("summary") or "")) >= 40
        or activity.get("reward_tiers")
        or float(activity.get("max_reward_percent") or 0) > 0
        or int(activity.get("max_reward_amount_twd") or 0) > 0
    )


def deduplicate_exact_promotions(activities: list[dict]) -> list[dict]:
    """Merge only evidence-rich activities whose complete visible content matches.

    Cross-URL matches must also come from pages with the same complete activity
    list.  This prevents sparse or partially parsed pages from being collapsed
    merely because their titles happen to match.
    """
    page_signatures: dict[tuple[str, str], str] = {}
    page_items: dict[tuple[str, str], list[str]] = {}
    for activity in activities:
        page_key = (
            str(activity.get("bank_id") or ""),
            str(activity.get("source_url") or ""),
        )
        page_items.setdefault(page_key, []).append(
            _deduplication_signature(activity)
        )
    for page_key, signatures in page_items.items():
        value = "|".join(sorted(signatures))
        page_signatures[page_key] = hashlib.sha256(value.encode("utf-8")).hexdigest()

    seen: set[tuple[str, str, str]] = set()
    deduplicated: list[dict] = []
    for activity in sorted(
        activities,
        key=lambda item: (
            str(item.get("source_url") or ""),
            str(item.get("id") or ""),
        ),
    ):
        if not _has_deduplication_evidence(activity):
            deduplicated.append(activity)
            continue
        bank_id = str(activity.get("bank_id") or "")
        source_url = str(activity.get("source_url") or "")
        identity = (
            bank_id,
            _deduplication_signature(activity),
            page_signatures[(bank_id, source_url)],
        )
        if identity in seen:
            continue
        seen.add(identity)
        deduplicated.append(activity)
    return deduplicated


def apply_published_source_counts(
    activities: list[dict],
    source_health: list[dict],
) -> None:
    """Reflect deduped counts without masking a failed source behind fallback."""
    published_counts = Counter(
        str(activity.get("bank_id") or "")
        for activity in activities
    )
    for source in source_health:
        if source.get("status") == "failed":
            continue
        source["activity_count"] = published_counts.get(
            str(source.get("id") or ""),
            0,
        )


def _registration_feed_path(output_path: Path) -> Path:
    site_root = (
        output_path.parent.parent
        if output_path.parent.name == "data"
        else output_path.parent
    )
    return site_root / "calendars" / "registration.ics"


def _artifact_filename(activity_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", activity_id):
        raise ValueError(f"Unsafe activity id for public artifact: {activity_id}")
    return f"{activity_id}.json"


def _lightweight_activity(activity: dict, detail_ref: str = "") -> dict:
    value = deepcopy(activity)
    if len(value.get('summary', '')) > 220:
        value['summary'] = value['summary'][:220] + '…（完整條件請展開條款）'
    for field_name in (
        INTERNAL_ACTIVITY_FIELDS
        | DERIVED_ACTIVITY_FIELDS
        | DETAIL_ACTIVITY_FIELDS
        | {"external_detail_url", "external_detail_label"}
    ):
        value.pop(field_name, None)
    if detail_ref:
        value["detail_ref"] = detail_ref
    if activity.get("verification", {}).get("version") == 2:
        value["registration_windows"] = [
            {key: field for key, field in window.items()
             if key in {"start", "end", "label", "precision", "kind", "verification"}}
            for window in value.get("registration_windows", [])
        ]
    return value


def _write_public_artifacts(payload: dict, output_path: Path, *, versioned: bool = True) -> dict:
    """Write a small registration index plus lazy bank and detail shards."""
    data_root = output_path.parent
    bank_root = data_root / "banks"
    detail_root = data_root / "activities"
    generated_at = str(payload.get("generated_at") or "")
    schema_version = int(payload.get("schema_version") or SCHEMA_VERSION)
    sources = {
        str(item.get("id")): item
        for item in payload.get("sources", [])
        if isinstance(item, dict) and item.get("id")
    }
    activities_by_bank: dict[str, list[dict]] = {}
    detail_names: set[str] = set()
    lightweight: list[dict] = []

    for activity in payload.get("activities", []):
        if not isinstance(activity, dict):
            continue
        activity_id = str(activity.get("id") or "")
        if not activity_id:
            continue
        filename = _artifact_filename(activity_id)
        has_detail = any(activity.get(field) for field in DETAIL_ACTIVITY_FIELDS)
        detail_ref = f"activities/{filename}" if has_detail else ""
        light = _lightweight_activity(activity, detail_ref)
        lightweight.append(light)
        bank_id = str(light.get("bank_id") or "unknown")
        activities_by_bank.setdefault(bank_id, []).append(light)
        if not has_detail:
            continue
        detail_names.add(filename)
        detail_path = detail_root / filename
        detail_payload = {
            "schema_version": schema_version,
            "generated_at": generated_at,
            "activity_id": activity_id,
            "bank_id": activity.get("bank_id", ""),
            "title": activity.get("title", ""),
            "source_url": activity.get("source_url", ""),
            "registration_text": activity.get("registration_text", ""),
            "registration_windows": activity.get("registration_windows", []),
            "terms_raw": activity.get("terms_raw", ""),
            "terms_sections": activity.get("terms_sections", {}),
            "offer_v2": activity.get("offer_v2", {}),
            "source_links": activity.get("source_links", []),
            "source_headings": activity.get("source_headings", []),
            "source_document": activity.get("source_document", {}),
            "source_listing": activity.get("source_listing", {}),
            "source_extraction": activity.get("source_extraction", {}),
            "source_aliases": activity.get("source_aliases", []),
            "source_alternate_evidence": activity.get("source_alternate_evidence", []),
        }
        if detail_path.exists():
            try:
                previous_detail = load_json(detail_path)
            except (json.JSONDecodeError, OSError):
                previous_detail = {}
            comparable_previous = {
                key: value for key, value in previous_detail.items()
                if key != "generated_at"
            }
            comparable_current = {
                key: value for key, value in detail_payload.items()
                if key != "generated_at"
            }
            if comparable_previous == comparable_current:
                detail_payload["generated_at"] = previous_detail.get(
                    "generated_at", generated_at,
                )
        write_json_atomic(detail_path, detail_payload)

    bank_files: dict[str, str] = {}
    bank_names: set[str] = set()
    for bank_id, activities in sorted(activities_by_bank.items()):
        filename = f"{bank_id}.json"
        bank_files[bank_id] = f"banks/{filename}"
        bank_names.add(filename)
        source = sources.get(bank_id, {})
        write_json_atomic(bank_root / filename, {
            "schema_version": schema_version,
            "generated_at": generated_at,
            "bank_id": bank_id,
            "bank_name": source.get("bank_name")
            or (activities[0].get("bank_name") if activities else ""),
            "activity_count": len(activities),
            "activities": activities,
        })

    public_payload = deepcopy(payload)
    public_payload.pop("calendar_cancellations", None)
    public_payload["activities"] = [
        activity for activity in lightweight
        if activity.get("registration_required")
    ]
    public_payload["catalog"] = {
        "default_filter": "all",
        "activity_count": len(lightweight),
        "registration_index_count": len(public_payload["activities"]),
        "bank_files": bank_files,
        "categories": sorted({
            category
            for activity in lightweight
            for category in activity.get("categories", [])
            if isinstance(category, str) and category
        }),
    }
    # The initial registration index retains every field; omit only JSON
    # formatting whitespace to keep transport size within the existing gate.
    write_json_atomic(output_path, public_payload, compact=True)

    if versioned and payload.get("data_model") == "evidence_bound_offers_v2":
        # All lazy-loaded files are bound to one immutable release. Switch the
        # pointer only after the content and its manifest have been written.
        references = [output_path.name, *bank_files.values(), *("activities/" + name for name in sorted(detail_names))]
        feed_text = build_registration_feed(payload)
        manifest_files = {ref: hashlib.sha256((data_root / ref).read_bytes()).hexdigest() for ref in references}
        manifest_files["registration.ics"] = hashlib.sha256(feed_text.encode("utf-8")).hexdigest()
        identity = json.dumps(manifest_files, sort_keys=True, separators=(",", ":"))
        release_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
        release_root = data_root / "releases" / release_id
        for ref in references:
            write_text_atomic(release_root / ref, (data_root / ref).read_text(encoding="utf-8"))
        write_text_atomic(release_root / "registration.ics", feed_text)
        write_json_atomic(release_root / "manifest.json", {
            "schema_version": 2, "release_id": release_id,
            "generated_at": generated_at, "files": manifest_files,
        })
        write_json_atomic(data_root / "release.json", {
            "schema_version": 2, "release_id": release_id,
            "generated_at": generated_at,
            "index": f"releases/{release_id}/promotions.json",
            "manifest": f"releases/{release_id}/manifest.json",
        })

    for directory, expected in ((bank_root, bank_names), (detail_root, detail_names)):
        if not directory.exists():
            continue
        for path in directory.glob("*.json"):
            if path.name not in expected:
                path.unlink()
    return public_payload


def load_previous_public_payload(output_path: Path) -> dict | None:
    """Rehydrate a layered public snapshot for cache reuse and guard comparison."""
    if not output_path.exists():
        return None
    try:
        payload = load_json(output_path)
    except (json.JSONDecodeError, OSError):
        return None
    catalog = payload.get("catalog")
    if not isinstance(catalog, dict) or not isinstance(catalog.get("bank_files"), dict):
        return payload

    activities: list[dict] = []
    for reference in catalog["bank_files"].values():
        if not isinstance(reference, str):
            continue
        bank_path = output_path.parent / reference
        try:
            bank_payload = load_json(bank_path)
        except (json.JSONDecodeError, OSError):
            continue
        for light in bank_payload.get("activities", []):
            if not isinstance(light, dict):
                continue
            activity = dict(light)
            detail_ref = activity.pop("detail_ref", "")
            if isinstance(detail_ref, str) and detail_ref:
                try:
                    detail = load_json(output_path.parent / detail_ref)
                except (json.JSONDecodeError, OSError):
                    detail = {}
                for field_name in DETAIL_ACTIVITY_FIELDS:
                    if field_name in detail:
                        activity[field_name] = detail[field_name]
                if "registration_windows" in detail:
                    activity["registration_windows"] = detail["registration_windows"]
            activities.append(activity)
    if activities:
        payload["activities"] = activities
    return payload


def classify_registration_urls(activities: list[dict]) -> None:
    counts = Counter(
        (item.get("bank_id", ""), item.get("registration_url", ""))
        for item in activities
        if item.get("registration_required") and item.get("registration_url")
    )
    for activity in activities:
        url = activity.get("registration_url", "")
        if activity.get("registration_url_kind") in {"merchant", "official_instructions"}:
            continue
        if not activity.get("registration_required") or not url:
            activity["registration_url_kind"] = "unknown"
        elif url in REGISTRATION_URL_DEFAULTS.values() or counts[(activity.get("bank_id", ""), url)] > 1:
            activity["registration_url_kind"] = "bank_portal"
        elif url != activity.get("source_url"):
            activity["registration_url_kind"] = "activity_specific"
        else:
            activity["registration_url_kind"] = "unknown"


def annotate_source_registration_coverage(
    activities: list[dict],
    source_health: list[dict],
) -> None:
    """Expose how much each source answers the core registration-time question."""
    by_source: dict[str, list[dict]] = {}
    for activity in activities:
        by_source.setdefault(str(activity.get("bank_id") or ""), []).append(activity)
    for source in source_health:
        values = by_source.get(str(source.get("id") or ""), [])
        required = [item for item in values if item.get("registration_required")]
        def precise(window):
            if window.get("precision") != "datetime":
                return False
            try:
                return datetime.fromisoformat(str(window.get("start"))).utcoffset() is not None
            except (ValueError, TypeError):
                return False
        confirmed = [item for item in required if any(precise(w) and (
            item.get("verification", {}).get("version") != 2 or w.get("verification") == "supported"
        ) for w in item.get("registration_windows", []))]
        source["registration_required_count"] = len(required)
        source["registration_time_confirmed_count"] = len(confirmed)
        source["registration_time_coverage_percent"] = (
            round(len(confirmed) / len(required) * 100, 1)
            if required
            else None
        )


def annotate_source_update_times(
    activities: list[dict],
    source_health: list[dict],
    previous_payload: dict | None,
) -> None:
    """Record successful data refreshes separately from source-check attempts."""
    previous_health = {
        str(item.get("id") or ""): item
        for item in (
            previous_payload.get("source_health", [])
            if isinstance(previous_payload, dict)
            else []
        )
        if isinstance(item, dict)
    }
    timestamps: dict[str, list[tuple[datetime, str]]] = {}
    for activity in activities:
        value = str(activity.get("last_detail_checked_at") or "")
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            continue
        if parsed.utcoffset() is None:
            continue
        timestamps.setdefault(str(activity.get("bank_id") or ""), []).append(
            (parsed, value)
        )

    for source in source_health:
        source_id = str(source.get("id") or "")
        if source.get("status") == "complete":
            source["last_updated_at"] = str(source.get("checked_at") or "")
            continue
        candidates = timestamps.get(source_id, [])
        if candidates:
            source["last_updated_at"] = max(candidates, key=lambda item: item[0])[1]
            continue
        previous = previous_health.get(source_id, {})
        source["last_updated_at"] = str(
            previous.get("last_updated_at")
            or (
                previous.get("checked_at")
                if previous.get("status") == "complete"
                else ""
            )
            or ""
        )


def persist_payload(
    payload: dict,
    previous_payload: dict | None,
    output_path: Path,
    report_path: Path,
    cache_path: Path | None = None,
    *,
    previous_feed_path: Path | None = None,
) -> int:
    feed_path = previous_feed_path or _registration_feed_path(output_path)
    if previous_feed_path is not None and not previous_feed_path.is_file():
        raise ValueError("explicit calendar migration baseline does not exist")
    if payload.get("data_model") == "evidence_bound_offers_v2" and feed_path.exists():
        prepare_calendar_migration(payload, feed_path.read_bytes().decode("utf-8"))
    guard = assess_publish_guard(payload, previous_payload)
    payload["publish_guard"] = guard
    write_json_atomic(report_path, payload)
    if guard["blocked"]:
        print(json.dumps({"summary": payload["summary"], "publish_guard": guard}, ensure_ascii=False))
        return PUBLISH_GUARD_EXIT_CODE
    _write_public_artifacts(payload, output_path)
    write_text_atomic(
        _registration_feed_path(output_path),
        build_registration_feed(payload),
    )
    if cache_path is not None:
        write_json_atomic(
            cache_path,
            bookkeeping_payload(payload.get("activities", []), payload.get("generated_at", "")),
        )
    print(json.dumps(payload["summary"], ensure_ascii=False))
    return 0 if all(item["status"] != "failed" for item in payload["source_health"]) else 2


def build_payload(
    config: dict,
    now: datetime,
    previous_payload: dict | None = None,
    cache_ledger: dict | None = None,
    checkpoint_dir: Path | None = None,
    from_checkpoints: bool = False,
) -> dict:
    thresholds = config["high_return"]
    previous_schema = (
        int(previous_payload.get("schema_version") or 0)
        if isinstance(previous_payload, dict)
        else 0
    )
    cached_activities = (
        activity_cache(previous_payload, cache_ledger)
        if previous_schema >= 5
        else {}
    )
    cache_stats = new_cache_stats(
        previous_payload.get("generated_at", "")
        if isinstance(previous_payload, dict)
        else ""
    )
    activities = []
    health = []
    alerts = []
    for source in config["sources"]:
        if from_checkpoints:
            if checkpoint_dir is None:
                raise ValueError("checkpoint directory required")
            checkpoint = load_json(checkpoint_dir / f"{source['id']}.json")
            checked = datetime.fromisoformat(checkpoint["generated_at"])
            if not timedelta(0) <= now - checked <= timedelta(days=1):
                raise ValueError(f"checkpoint expired: {source['id']}")
            if checkpoint["source_health"]["id"] != source["id"]:
                raise ValueError("checkpoint bank mismatch")
            activities.extend(checkpoint["activities"])
            health.append(checkpoint["source_health"])
            alerts.extend(checkpoint["alerts"])
            continue
        print(f"Reading {source['id']} ({source['bank_name']})", file=sys.stderr, flush=True)
        adapter = source["adapter"]
        kwargs = {
            "now": now,
            "percent_threshold": float(thresholds["percent_at_least"]),
            "amount_threshold": int(thresholds["amount_twd_at_least"]),
            "activity_cache": cached_activities,
            "cache_stats": cache_stats,
        }
        if adapter == "dbs_shopping":
            found, source_health, source_alerts = extract_dbs(source, **kwargs)
        elif adapter == "cathay_online_shopping":
            found, source_health, source_alerts = extract_cathay(source, **kwargs)
        elif adapter == "ctbc_linepay":
            found, source_health, source_alerts = extract_ctbc(source, **kwargs)
        elif adapter == "sinopac_discounts":
            found, source_health, source_alerts = extract_sinopac(source, **kwargs)
        elif adapter == "scsb_hotlist":
            found, source_health, source_alerts = extract_scsb(source, **kwargs)
        elif adapter == "obank_debit_card":
            found, source_health, source_alerts = extract_obank(source, **kwargs)
        elif adapter == "yuanta_promotions":
            found, source_health, source_alerts = extract_yuanta(source, **kwargs)
        elif adapter == "esun_discounts":
            found, source_health, source_alerts = extract_esun(source, **kwargs)
        elif adapter == "sunny_card_promotions":
            found, source_health, source_alerts = extract_sunny(source, **kwargs)
        elif adapter == "tcbbank_card_promotions":
            found, source_health, source_alerts = extract_tcbbank(source, **kwargs)
        elif adapter == "kgi_card_campaigns":
            found, source_health, source_alerts = extract_kgi(source, **kwargs)
        elif adapter == "hncb_credit_card_tab":
            found, source_health, source_alerts = extract_hncb(source, **kwargs)
        elif adapter == "taipei_fubon_wicket_promotions":
            found, source_health, source_alerts = extract_taipei_fubon(source, **kwargs)
        elif adapter == "taishin_offer_categories":
            found, source_health, source_alerts = extract_taishin(source, **kwargs)
        elif adapter == "firstbank_touch_promotions":
            found, source_health, source_alerts = extract_first(source, **kwargs)
        elif adapter == "chb_credit_card_categories":
            found, source_health, source_alerts = extract_chb(source, **kwargs)
        elif adapter == "ubot_reward_categories":
            found, source_health, source_alerts = extract_ubot(source, **kwargs)
        elif adapter == "megabank_registration_promotions":
            found, source_health, source_alerts = extract_megabank(source, **kwargs)
        else:
            raise ValueError(f"Unknown adapter: {adapter}")
        activities.extend(item.to_dict() for item in found)
        if checkpoint_dir is not None:
            from .documents import receipt_for, read_captured
            from .html_tools import parse_page
            records = []
            for item in found:
                record = item.to_dict()
                receipt = receipt_for(item.source_url)
                if receipt:
                    page = parse_page(read_captured(receipt), item.source_url)
                    record.update(source_document={**record.get("source_document", {}), **receipt}, source_links=page.links, source_headings=page.heading_records)
                records.append(record)
            write_json_atomic(checkpoint_dir / f"{source['id']}.json", {
                "generated_at": now.isoformat(), "activities": records,
                "source_health": source_health.to_dict(),
                "alerts": [item.to_dict() for item in source_alerts],
            })
        print(f"Read {source['id']}: {source_health.status}, {len(found)} activities", file=sys.stderr, flush=True)
        health.append(source_health.to_dict())
        alerts.extend(item.to_dict() for item in source_alerts)

    if not from_checkpoints:
        refresh_pending_documents(activities, previous_payload, config["sources"], now)
    retain_failed_source_activities(
        activities,
        health,
        previous_payload,
        now,
        cache_stats,
    )
    for activity in activities:
        promotion = Promotion.from_dict(activity)
        _promotion_invariants(promotion)
        activity.update(promotion.to_dict())
        if activity.get("registration_required"):
            activity["registration_url"] = normalize_registration_url(
                str(activity.get("bank_id") or ""),
                str(activity.get("registration_url") or ""),
            )
        else:
            activity["registration_url"] = ""

    activities = compile_public_catalog(activities, health)
    # The live source may generate children only during compilation. Restore
    # missing registration records after those current identities are known.
    current_ids = {a["id"] for a in activities}
    current_ids.update(alias.get("id") for row in activities for alias in row.get("source_aliases", []))
    pending = []
    remaining = [a for a in (previous_payload or {}).get("activities", [])
                 if a["id"] not in current_ids]
    restore_pending_offers(pending, {"activities": remaining}, now)
    if pending:
        activities.extend(a for a in compile_public_catalog(pending, health) if a["id"] not in current_ids)
    activities = deduplicate_exact_promotions(activities)
    for activity in activities:
        activity["lifecycle"] = _lifecycle_for(activity, now.date())
    apply_published_source_counts(activities, health)

    classify_registration_urls(activities)
    annotate_source_registration_coverage(activities, health)
    annotate_source_update_times(activities, health, previous_payload)

    activities.sort(
        key=lambda item: (
            0 if item["registration_required"] else 1,
            0 if item["lifecycle"] == "upcoming" else 1,
            item["end_date"] or "9999-12-31",
            item["bank_name"],
            item["title"],
        )
    )
    active = [item for item in activities if _is_current_activity(item, now.date())]
    today = now.date()
    tomorrow = today + timedelta(days=1)

    def agenda_for(day: date) -> list[dict]:
        prefix = day.isoformat()
        values: list[dict] = []
        for item in activities:
            if item.get("official_status") in {"ended_by_official", "cancelled"}:
                continue
            for window in item["registration_windows"]:
                if not action_is_supported(window):
                    continue
                if not window["start"].startswith(prefix):
                    continue
                values.append({
                    "activity_id": item["id"],
                    "bank_name": item["bank_name"],
                    "title": item["title"],
                    "merchant": item["merchant"],
                    "start": window["start"],
                    "end": window["end"],
                    "label": window["label"],
                    "precision": window.get("precision", "datetime"),
                    "registration_url": item["registration_url"],
                    "source_url": item["source_url"],
                })
        return sorted(values, key=lambda item: (item["start"], item["bank_name"], item["title"]))

    active_registration = [item for item in active if item["registration_required"]]
    active_registration_confirmed = [
        item for item in active_registration if any(action_is_supported(w) and w.get("precision") == "datetime" for w in item["registration_windows"])
    ]

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now.replace(microsecond=0).isoformat(),
        "timezone": config["timezone"],
        "data_model": "evidence_bound_offers_v2",
        "implementation_sha256": implementation_manifest()["sha256"],
        "bank_validation": bank_validation(activities, health),
        "thresholds": thresholds,
        "sources": [
            {
                "id": source["id"],
                "bank_name": source["bank_name"],
                "source_entry_url": source["entry_url"],
            }
            for source in config["sources"]
        ],
        "cache": cache_stats,
        "summary": {
            "total": len(activities),
            "active_or_upcoming": len(active),
            "registration_required": len(active_registration),
            "registration_times_confirmed": len(active_registration_confirmed),
            "registration_time_coverage_percent": round(
                len(active_registration_confirmed) / len(active_registration) * 100,
                1,
            ) if active_registration else None,
            "needs_review": sum(1 for item in active if item["needs_review"]),
            "high_return": sum(1 for item in active if item["high_return"]),
            "alerts": len(alerts),
        },
        "source_health": health,
        "alerts": alerts,
        "registration_agenda": {
            "today": {
                "date": today.isoformat(),
                "items": agenda_for(today),
            },
            "tomorrow": {
                "date": tomorrow.isoformat(),
                "items": agenda_for(tomorrow),
            },
        },
        "activities": activities,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh official credit-card promotions.")
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "sources.json")
    parser.add_argument("--output", type=Path, default=ROOT / "docs" / "data" / "promotions.json")
    parser.add_argument("--report", type=Path, default=ROOT / "reports" / "latest.json")
    parser.add_argument("--cache", type=Path, default=ROOT / "data" / "activity_cache.json")
    parser.add_argument("--lock", type=Path, default=ROOT / "reports" / "update.lock")
    parser.add_argument("--checkpoint-dir", type=Path, default=ROOT / "reports" / "v2-staging")
    parser.add_argument("--from-checkpoints", action="store_true", help="Reparse a complete set of less-than-one-day-old bank captures without network access")
    parser.add_argument("--previous-data", type=Path, help="Published baseline to compare and preserve pending registration offers while staging a candidate")
    parser.add_argument("--previous-feed", type=Path, help="Explicit published ICS migration baseline; never use intermediate candidate feeds")
    args = parser.parse_args(argv)

    try:
        with update_lock(args.lock):
            config = load_json(args.config)
            previous_payload = load_previous_public_payload(args.previous_data or args.output)
            cache_ledger = None
            if args.cache.exists():
                try:
                    cache_ledger = load_json(args.cache)
                except (json.JSONDecodeError, OSError):
                    cache_ledger = None
            now = datetime.now(ZoneInfo(config.get("timezone", "Asia/Taipei")))
            from .documents import configure_capture, load_receipts
            configure_capture(ROOT / "data" / "source_documents")
            if args.from_checkpoints:
                load_receipts()
            payload = build_payload(config, now, previous_payload, cache_ledger, args.checkpoint_dir, args.from_checkpoints)
            return persist_payload(
                payload, previous_payload, args.output, args.report, args.cache,
                previous_feed_path=args.previous_feed,
            )
    except RuntimeError as exc:
        if str(exc) != "promotion refresh already in progress":
            raise
        print(json.dumps({
            "status": "skipped",
            "reason": "update_already_running",
            "message": "已有信用卡活動更新正在執行，本次未讀取或寫入資料。",
        }, ensure_ascii=False))
        return UPDATE_ALREADY_RUNNING_EXIT_CODE


if __name__ == "__main__":
    sys.exit(main())
