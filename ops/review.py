"""One bounded field review per Taipei day, committed after public readback."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import time
import zlib

from . import review_queue as queue
from .review_rules import defer_review, require, review


def read(path):
    return json.loads(path.read_bytes())


def save(path, obj):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)


def connect(base):
    # Never silently start a new queue if macOS denies access to the old one.
    return sqlite3.connect((base / "queue.sqlite").as_uri() + "?mode=rw", uri=True, timeout=30)


def previous(db, base):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_reviews'").fetchone():
        last = db.execute("SELECT result FROM daily_reviews ORDER BY day DESC LIMIT 1").fetchone()
        if last:
            return json.loads(last[0])["carry_forward"]
    state = read(base / "capped-batch.json")
    return state.get("carry_forward" if state.get("complete") else "selected", [])


def prepare(base, data, audit_path):
    """Preview against an isolated SQLite copy. No writes to the real queue."""
    with closing(sqlite3.connect(":memory:")) as db:
        with closing(connect(base)) as live:
            live.backup(db)
        queue.sync(db, data)
        pinned = previous(db, base)
        selection = queue.selection(db, True, time.time(), pinned, allow_unavailable=True)
        unavailable = selection.get("unavailable", [])
        if not selection["groups"] and pinned:
            selection = queue.selection(db, True, time.time())
        rows = [r for group in selection["groups"] for r in group["activities"]]
        audit = read(audit_path)
        updated = deepcopy(audit)
        decisions, documents = [], {}
        for item in rows[:8]:
            key = item["id"]
            summary, blob, pending = db.execute(
                "SELECT row_json,detail_blob,pending_fields FROM activity WHERE id=?", (key,)
            ).fetchone()
            row, detail = json.loads(summary), json.loads(zlib.decompress(blob))
            fields = item["previous"]
            requested = fields if isinstance(fields, list) and fields else json.loads(pending)
            packet = dict(id=key, source=row["source_url"], requested=requested)
            try:
                decision = review(packet, updated, documents, row, detail, base / "issuer-evidence")
            except (StopIteration, FileNotFoundError):
                decision = defer_review(packet, row, {}, "待核對。缺少可重現的分項證據。")
            if not decision["fields"] and key in audit:
                updated[key] = audit[key]
            decision.update(fingerprint=item["fingerprint"], requested_fields=requested)
            decisions.append(decision)
        changed = sorted(k for k in updated if audit.get(k) != updated[k])
        if changed:
            tmp = audit_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(updated, ensure_ascii=False, separators=(",", ":")) + "\n")
            tmp.replace(audit_path)
        return dict(decisions=decisions, changed=changed, unavailable=unavailable,
                    carry_forward=[item["id"] for item in rows[8:]])


def bind(plan, data):
    """Bind the reviewed rows to the final, immutable release after any replay."""
    pointer = read(data / "release.json")
    plan["release"] = pointer["release_id"]
    manifest = read(data / pointer["manifest"])
    files = manifest["files"]
    expected = {pointer["manifest"]: queue.hashed((data / pointer["manifest"]).read_bytes())}
    with closing(sqlite3.connect(":memory:")) as db:
        queue.sync(db, data)
        for entry in plan["decisions"]:
            key = entry["id"]
            found = db.execute("SELECT fingerprint,bank,row_json FROM activity WHERE id=?", (key,)).fetchone()
            require(found and found[0] == entry["fingerprint"], "Review inputs changed: " + key)
            row = json.loads(found[2])
            require(row["source_url"] == entry["source"], "Review source changed")
            detail = read(data / row["detail_ref"])
            if entry["quote"]:
                require(entry["quote"] in detail["terms_raw"], "Review quote changed")
            if key in plan["changed"]:
                proof = detail["offer_v2"].get("issuer_review", {})
                visible = json.dumps(proof, ensure_ascii=False)
                for text in entry["visible"]:
                    require(text in visible, "Reviewed proof absent from published detail: " + key)
            for ref in (found[1], row["detail_ref"]):
                expected[str(Path(pointer["manifest"]).parent / ref)] = files[ref]
    plan["expected"] = expected


def finish(base, data, plan, day, sha):
    """Sync, preserve superseded notes, and acknowledge as one idempotent transaction."""
    with closing(connect(base)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS daily_reviews(day TEXT PRIMARY KEY, sha TEXT, result TEXT)")
        prior = db.execute("SELECT sha FROM daily_reviews WHERE day=?", (day,)).fetchone()
        if prior:
            require(prior[0] == sha, "Already reviewed another revision this day")
            return
        require(queue.sync(db, data)["release"] == plan["release"], "Unexpected release")
        receipts = plan["decisions"]
        db.execute("""CREATE TABLE IF NOT EXISTS prior_reviews(
            day TEXT, id TEXT, fingerprint TEXT, due REAL, note TEXT, PRIMARY KEY(day,id))""")
        for entry in receipts:
            entry["batch_run"] = "daily-" + day
            db.execute("INSERT INTO prior_reviews SELECT ?,id,fingerprint,due,note FROM audit WHERE id=?",
                       (day, entry["id"]))
        queue.acknowledge(db, receipts)
        plan["queue_due"] = db.execute("SELECT count(*) " + queue.DUE, (time.time(),)).fetchone()[0]
        db.execute("INSERT INTO daily_reviews VALUES (?,?,?)", (day, sha, json.dumps(plan, ensure_ascii=False)))
