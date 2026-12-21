import plistlib
import unittest
from unittest.mock import patch

from ops import daily


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(daily, "completed_today", return_value=False))
        self.enterContext(patch.object(daily, "APP", daily.Path("unused-test-path")))
        self.ack = self.enterContext(patch.object(daily, "acknowledge", return_value=daily.dt.date.today().isoformat()))


    def test_launch_agent(self):
        agent = plistlib.loads(plistlib.dumps(daily.agent()))
        self.assertEqual(agent["StartCalendarInterval"], {"Hour": 8, "Minute": 0})
        self.assertTrue(agent["RunAtLoad"])
        self.assertEqual(agent["EnvironmentVariables"]["GIT_TERMINAL_PROMPT"], "0")

    @patch.object(daily.traceback, "print_exc")
    @patch.object(daily.time, "sleep")
    @patch.object(daily, "verify")
    @patch.object(daily, "publish", side_effect=RuntimeError)
    def test_stops_after_three_retries(self, publish, verify, sleep, trace):
        with self.assertRaises(RuntimeError):
            daily.daily()
        self.assertEqual(publish.call_count, 4)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [60, 300, 900])
        verify.assert_not_called()
        self.ack.assert_not_called()

    @patch.object(daily.traceback, "print_exc")
    @patch.object(daily.time, "sleep")
    @patch.object(daily, "verify", side_effect=[RuntimeError, None])
    @patch.object(daily, "publish", return_value=("abc", {}))
    def test_deployment_delay_does_not_republish(self, publish, verify, sleep, trace):
        daily.daily()
        publish.assert_called_once()
        self.assertEqual(verify.call_count, 2)
        self.ack.assert_called_once_with("abc")


class FreshCheckoutTests(unittest.TestCase):
    def test_download_creates_missing_media_directory(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from scripts import collect_sunny_images as images

        with TemporaryDirectory() as folder, patch.object(images, "ROOT", Path(folder)), \
                patch.object(images.urllib.request, "build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.headers.get_content_type.return_value = "image/png"
            response.read.return_value = b"test image"
            result = images.download("https://www.sunnybank.com.tw/activityevent/test.png")
            self.assertEqual(Path(result["path"]).read_bytes(), b"test image")


class DocumentCacheTests(unittest.TestCase):
    def test_saved_body_must_match_hash_to_reuse_fingerprint(self):
        import contextlib
        import hashlib
        import json
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory), \
                patch.object(daily, "APP", Path(directory) / "agent"):
            daily.APP.mkdir()
            details = Path("docs/data/activities")
            details.mkdir(parents=True)
            root = Path("data/source_documents")
            root.mkdir(parents=True)
            digest = hashlib.sha256(b"body").hexdigest()
            source = root / (digest + ".json")
            source.write_text(json.dumps({"body": "body"}))
            daily.save_documents()
            source.unlink()
            ledger = Path("data/activity_cache.json")
            for key, value in [("valid", digest), ("missing", "b"*64), ("invalid", "c"*64)]:
                (details / (key + ".json")).write_text(json.dumps({"source_document": {"content_hash": value}}))
            (daily.APP / "documents" / ("c"*64 + ".json")).write_text(json.dumps({"body": "wrong"}))
            ledger.write_text(json.dumps({"activities": {k: {"fingerprint": "fp"} for k in
                                                         ("valid", "missing", "invalid")}}))
            daily.prepare_documents()
            rows = json.loads(ledger.read_bytes())["activities"]
            self.assertEqual(rows["valid"]["fingerprint"], "fp")
            self.assertEqual(rows["missing"]["fingerprint"], "")
            self.assertEqual(rows["invalid"]["fingerprint"], "")
            self.assertEqual(json.loads(source.read_bytes())["body"], "body")


class ReviewTests(unittest.TestCase):
    def setUp(self):
        import contextlib
        import tempfile
        import sqlite3
        from ops import review
        self.review = review
        self.base = daily.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(contextlib.chdir(self.base))
        self.db = self.enterContext(contextlib.closing(sqlite3.connect("queue.sqlite")))
        self.data = self.base / "data"
        self.audit = self.base / "audit.json"
        review.save(self.audit, {})
        review.save(self.base / "capped-batch.json", {"selected": ["b0-0"], "complete": False})
        self.data.mkdir()
        for name in ("banks", "activities"):
            (self.data / name).mkdir()
        files = {}
        def put(name, value):
            path = self.data / name
            review.save(path, value)
            files[name] = review.queue.hashed(path.read_bytes())
        for i in range(18):
            rows = []
            for j in range(10 if i == 0 else 0):
                key = f"b{i}-{j}"
                ref = f"activities/{key}.json"
                rows.append(dict(id=key, bank_id=f"b{i}", title=key, source_url="https://example.com/",
                                 detail_ref=ref, official_status="active", verification={"reward":"unknown"}))
                put(ref, dict(activity_id=key, terms_raw="review terms"))
            put(f"banks/b{i}.json", {"activities":rows})
        review.save(self.data / "release.json", dict(release_id="r", manifest="manifest.json"))
        review.save(self.data / "manifest.json", dict(release_id="r", files=files))
        self.db.execute("CREATE TABLE audit(id TEXT PRIMARY KEY, fingerprint TEXT, due REAL, note TEXT)")
        self.db.execute("INSERT INTO audit VALUES ('b0-0','old',0,'[\"reward\"]')")
        self.db.commit()

    def prepare(self):
        plan = self.review.prepare(self.base, self.data, self.audit)
        self.review.bind(plan, self.data)
        return plan

    def finish(self, plan):
        self.review.finish(self.base, self.data, plan, "2026-12-21", "sha")

    def test_queue_isolation_history_and_resume(self):
        plan = self.prepare()
        self.assertEqual([r["id"] for r in plan["decisions"]], ["b0-0"])
        self.assertEqual(self.db.execute("SELECT fingerprint FROM audit").fetchone()[0], "old")
        self.finish(plan)
        due = self.db.execute("SELECT due FROM audit").fetchone()[0]
        self.assertAlmostEqual(due - daily.time.time(), 3 * 86400, delta=5)
        self.finish(plan)
        self.assertEqual(self.db.execute("SELECT due FROM audit").fetchone()[0], due)
        self.assertEqual(self.db.execute("SELECT fingerprint FROM prior_reviews").fetchall(), [("old",)])
        second = self.prepare()
        self.assertEqual(len(second["decisions"]), 8)
        self.assertEqual(len(second["carry_forward"]), 1)
        self.assertNotIn("b0-0", [r["id"] for r in second["decisions"]])

    def test_changed_fingerprint_rolls_back_sync_and_ack(self):
        plan = self.prepare()
        plan["decisions"][0]["fingerprint"] = "other"
        with self.assertRaises(ValueError):
            self.finish(plan)
        self.assertEqual(self.db.execute("SELECT fingerprint FROM audit").fetchall(), [("old",)])
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='indexed_release'").fetchone())

    def test_failed_readback_never_acknowledges(self):
        plan = self.prepare()
        self.review.save(self.base / "pending.json", dict(sha="abc", folder="candidate", plan=plan))
        with patch.object(daily, "APP", self.base), patch.object(daily, "get", return_value=b"wrong"), \
                patch.object(self.review, "finish") as finish, self.assertRaises(RuntimeError):
            daily.acknowledge("abc")
        finish.assert_not_called()
        self.assertTrue((self.base / "pending.json").exists())

    def test_restart_after_push_never_collects_or_pushes_again(self):
        self.review.save(self.base / "pending.json", dict(sha="abc", folder=".", base="old"))
        with patch.object(daily, "APP", self.base), patch.object(daily, "FILES", ()), \
                patch.object(daily, "run", return_value="abc refs/heads/main") as run, \
                patch.object(daily, "prepare_run") as prepare:
            self.assertEqual(daily.publish(), ("abc", {}))
        prepare.assert_not_called()
        run.assert_called_once_with("git", "ls-remote", "origin", "refs/heads/main", capture=True)

    def test_changed_evidence_uses_offline_replay_and_one_commit(self):
        from unittest.mock import Mock
        daily.Path("reports").mkdir()
        self.review.save(daily.Path("reports/latest.json"), {"publish_guard": {"blocked": False}})
        daily.Path("data/activity_cache.json").write_text("{}")
        run = Mock()
        with patch.object(daily, "run", run), patch.object(daily, "validate", return_value="today"), \
                patch.object(daily, "save_documents"), patch.object(self.review, "bind"), \
                patch.object(self.review, "prepare", return_value={"changed":["b0-0"]}):
            daily.build("previous")
        calls = [c.args for c in run.call_args_list]
        updates = [c for c in calls if c[1] == "scripts/update_data.py"]
        self.assertEqual(len(updates), 2)
        self.assertNotIn("--from-checkpoints", updates[0])
        self.assertIn("--from-checkpoints", updates[1])
        self.assertEqual(sum(c[:2] == ("git", "commit") for c in calls), 1)
        self.assertFalse(any(c[:2] == ("git", "push") for c in calls))

    def test_completed_day_skips_refresh(self):
        with patch.object(daily, "APP", self.base), patch.object(daily, "AUDIT", self.base), \
                patch.object(daily, "publish") as publish:
            self.review.finish(self.base, self.data, self.prepare(), daily.dt.date.today().isoformat(), "sha")
            daily.daily()
            publish.assert_not_called()
