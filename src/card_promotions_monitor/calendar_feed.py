from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone


CALENDAR_EVENT_MINUTES = 15
CALENDAR_REMINDER_MINUTES = 10


def _escape_ics(value: object) -> str:
    return (
        str(value or "").replace("\r\n", "\n").replace("\r", "\n")
        .replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _utc_ics(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _parse_datetime(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _stable_uid(activity_id: str, start: datetime, suffix: str = "") -> str:
    identity = f"{activity_id}|{start.isoformat()}|{suffix}"
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return f"{digest}@card-promotion-radar"


def _fold_ics_line(line: str) -> str:
    """Fold content lines to the RFC 5545 limit without splitting UTF-8."""
    physical: list[str] = []
    current = ""
    for character in line:
        candidate = current + character
        if current and len(candidate.encode("utf-8")) > 75:
            # Move boundary whitespace with the content, in addition to the
            # continuation marker. Unfolding must preserve every original byte.
            prefix = current.rstrip(" \t")
            tail = current[len(prefix):]
            continuation = " " + tail + character
            if prefix and len(continuation.encode("utf-8")) <= 75:
                physical.append(prefix)
                current = continuation
            else:
                physical.append(current)
                current = " " + character
        else:
            current = candidate
    physical.append(current)
    return "\r\n".join(physical)


def _consecutive_monthly(starts: list[datetime]) -> bool:
    if len(starts) < 2:
        return False
    first = starts[0]
    if any(
        (
            item.day,
            item.hour,
            item.minute,
            item.second,
            item.utcoffset(),
        )
        != (
            first.day,
            first.hour,
            first.minute,
            first.second,
            first.utcoffset(),
        )
        for item in starts[1:]
    ):
        return False
    for previous, current in zip(starts, starts[1:]):
        expected_year = previous.year + (1 if previous.month == 12 else 0)
        expected_month = 1 if previous.month == 12 else previous.month + 1
        if (current.year, current.month) != (expected_year, expected_month):
            return False
    return True


def _event_lines(
    activity: dict,
    start: datetime,
    generated_at: datetime,
    *,
    recurrence_count: int | None = None,
    label: str = "登錄",
    action_id: str = "",
    calendar_uid: str = "",
) -> list[str]:
    title = f"[{label}] {activity.get('bank_name', '')}｜{activity.get('title', '')}"
    official_url = str(activity.get("source_url") or "")
    registration_url = str(activity.get("registration_url") or official_url)
    timing_note = (
        f"每期需重新登錄；此循環包含 {recurrence_count} 個已解析的官方時點。"
        if recurrence_count
        else "登錄提醒事件固定為開始後 15 分鐘。"
    )
    description = (
        f"{timing_note}\n"
        f"官方活動頁：{official_url}\n"
        f"登錄入口：{registration_url}"
    )
    end = start + timedelta(minutes=CALENDAR_EVENT_MINUTES)
    lines = [
        "BEGIN:VEVENT",
        f"UID:{calendar_uid or (action_id + '@card-promotion-radar' if action_id else _stable_uid(str(activity.get('id') or ''), start, 'monthly' if recurrence_count else 'single'))}",
        f"DTSTAMP:{_utc_ics(generated_at)}",
        f"LAST-MODIFIED:{_utc_ics(generated_at)}",
        f"SEQUENCE:{int(generated_at.timestamp())}",
        f"DTSTART:{_utc_ics(start)}",
        f"DTEND:{_utc_ics(end)}",
        f"SUMMARY:{_escape_ics(title)}",
        f"DESCRIPTION:{_escape_ics(description)}",
        f"URL:{_escape_ics(registration_url)}",
    ]
    if recurrence_count:
        lines.append(f"RRULE:FREQ=MONTHLY;COUNT={recurrence_count}")
    lines.extend([
        "BEGIN:VALARM",
        f"TRIGGER:-PT{CALENDAR_REMINDER_MINUTES}M",
        "ACTION:DISPLAY",
        f"DESCRIPTION:{_escape_ics(title)}",
        "END:VALARM",
        "END:VEVENT",
    ])
    return lines


def build_registration_feed(payload: dict) -> str:
    """Build a stable subscription feed from confirmed official registration times."""
    generated_at = _parse_datetime(payload.get("generated_at")) or datetime.now(timezone.utc)
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Card Promotion Radar//Registration Feed//ZH-TW",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:信用卡活動登錄提醒",
        "X-WR-TIMEZONE:Asia/Taipei",
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
        "X-PUBLISHED-TTL:PT6H",
    ]
    for activity in payload.get("activities", []):
        if not isinstance(activity, dict) or not activity.get("registration_required") or activity.get("official_status") in {"ended_by_official", "cancelled", "registration_closed"}:
            continue
        windows: list[tuple[dict, datetime, datetime | None]] = []
        for window in activity.get("registration_windows", []):
            if not isinstance(window, dict):
                continue
            if activity.get("verification", {}).get("version") == 2 and (window.get("verification") != "supported" or window.get("precision") != "datetime"):
                continue
            start = _parse_datetime(window.get("start"))
            end = _parse_datetime(window.get("end"))
            if start:
                windows.append((window, start, end))
        windows.sort(key=lambda item: item[1])
        starts = [item[1] for item in windows]
        is_monthly = (
            activity.get("verification", {}).get("version") != 2
            and
            "per_period_reregister"
            in activity.get("registration_timing_contracts", [])
            and _consecutive_monthly(starts)
            and len({item[0].get("label") for item in windows}) == 1
        )
        if is_monthly:
            if starts[-1] >= generated_at:
                lines.extend(_event_lines(
                    activity,
                    starts[0],
                    generated_at,
                    recurrence_count=len(starts),
                    label=str(windows[0][0].get("label") or "登錄"),
                ))
            continue
        for window, start, _ in windows:
            if start < generated_at:
                continue
            lines.extend(_event_lines(activity, start, generated_at, label=str(window.get("label") or "登錄"), action_id=str(window.get("action_id") or ""), calendar_uid=str(window.get("calendar_uid") or "")))
    for cancelled in payload.get("calendar_cancellations", []):
        lines.extend([
            "BEGIN:VEVENT", f"UID:{cancelled['uid']}",
            f"DTSTAMP:{_utc_ics(generated_at)}", f"LAST-MODIFIED:{_utc_ics(generated_at)}",
            f"SEQUENCE:{int(generated_at.timestamp())}", "STATUS:CANCELLED",
            f"DTSTART:{cancelled['start']}",
            f"SUMMARY:{_escape_ics(cancelled.get('summary', '已取消的登錄提醒'))}",
        ])
        if cancelled.get("rrule"):
            lines.append(f"RRULE:{cancelled['rrule']}")
        if cancelled.get("end"):
            lines.append(f"DTEND:{cancelled['end']}")
        lines.append("END:VEVENT")
    lines.extend(["END:VCALENDAR", ""])
    return "\r\n".join(_fold_ics_line(line) for line in lines)


def cancellation_records(previous_feed: str, current_feed: str) -> list[dict]:
    """Retain tombstones so subscribers remove corrected or quarantined events."""
    current_uids = {event["UID"] for event in parse_feed_events(current_feed)}
    records = []
    for fields in parse_feed_events(previous_feed):
        if fields["UID"] not in current_uids:
            records.append({"uid": fields["UID"], "start": fields["DTSTART"],
                            "end": fields.get("DTEND"), "rrule": fields.get("RRULE"),
                            "summary": "已取消或更正的登錄提醒"})
    return list({record["uid"]: record for record in records}.values())


def parse_feed_events(feed: str) -> list[dict[str, str]]:
    """Read VEVENT properties without confusing nested VALARM descriptions."""
    unfolded = re.sub(r"\r?\n[ \t]", "", feed).replace("\r\n", "\n")
    events, stack, current = [], [], None
    for line in unfolded.splitlines():
        if line.startswith("BEGIN:"):
            stack.append(line[6:])
            if line == "BEGIN:VEVENT":
                current = {}
        elif line.startswith("END:"):
            if not stack or stack[-1] != line[4:]:
                raise ValueError("unbalanced calendar component")
            if line == "END:VEVENT":
                if current is None or not current.get("UID") or not current.get("DTSTART"):
                    raise ValueError("calendar event missing UID/DTSTART")
                events.append(current)
                current = None
            stack.pop()
        elif stack and stack[-1] == "VEVENT" and current is not None and ":" in line:
            key, value = line.split(":", 1)
            key = key.split(";", 1)[0]
            if key in {"UID", "DTSTART", "DTEND", "RRULE", "STATUS", "SEQUENCE", "DTSTAMP", "SUMMARY", "URL"}:
                if key in current:
                    raise ValueError(f"duplicate calendar property: {key}")
                current[key] = value
    if stack:
        raise ValueError("unterminated calendar component")
    if len({event["UID"] for event in events}) != len(events):
        raise ValueError("duplicate calendar UID")
    return events


def prepare_calendar_migration(payload: dict, previous_feed: str) -> None:
    """Bind unchanged legacy single events and cancel only the chosen baseline.

    Recurring masters that are replaced by individual validated actions retain
    their original RRULE in the cancellation, retiring every old occurrence.
    """
    baseline = {event["UID"]: event for event in parse_feed_events(previous_feed)}
    payload["calendar_cancellations"] = []
    for activity in payload.get("activities", []):
        for window in activity.get("registration_windows", []):
            start = _parse_datetime(window.get("start"))
            if not start or window.get("verification") != "supported":
                continue
            old_uid = _stable_uid(activity["id"], start, "single")
            old = baseline.get(old_uid)
            if old and not old.get("RRULE") and old["DTSTART"] == _utc_ics(start):
                window["calendar_uid"] = old_uid
            elif window.get("calendar_uid") not in baseline:
                window.pop("calendar_uid", None)
            for action in activity.get("offer_v2", {}).get("registration_actions", []):
                if action["id"] == window.get("action_id"):
                    action["calendar_uid"] = window.get("calendar_uid") or f"{window['action_id']}@card-promotion-radar"
    live_feed = build_registration_feed(payload)
    live = {event["UID"]: event for event in parse_feed_events(live_feed)}
    payload["calendar_cancellations"] = cancellation_records(previous_feed, live_feed)
    payload["calendar_migration"] = {
        "baseline_sha256": hashlib.sha256(previous_feed.encode("utf-8")).hexdigest(),
        "baseline_events": len(baseline), "retained_uids": len(set(baseline) & set(live)),
        "new_uids": len(set(live) - set(baseline)),
        "cancelled_uids": len(payload["calendar_cancellations"]),
        "cancelled_recurring_masters": sum(bool(record.get("rrule")) for record in payload["calendar_cancellations"]),
    }
