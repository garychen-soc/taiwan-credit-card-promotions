from __future__ import annotations

import gzip
import hashlib
import json
import tempfile
import unittest
from copy import deepcopy
from datetime import date
from pathlib import Path

from card_promotions_monitor.calendar_feed import build_registration_feed, cancellation_records, prepare_calendar_migration, parse_feed_events
from card_promotions_monitor.cli import _write_public_artifacts
from card_promotions_monitor.extractors import _registration_windows, _subactivity_period, _terms_content, _chb_cards
from card_promotions_monitor.html_tools import parse_page
from card_promotions_monitor.semantics import reward_values
from card_promotions_monitor.v2 import compile_catalog, compile_offer, registration_relevant, validate_offer, expand_offers


def offer(**changes):
    data = dict(id="bank-offer", bank_id="esun", bank_name="玉山銀行", title="組隊加碼4%",
                merchant="momo", categories=["網購"], start_date="2026-11-10", end_date="2026-11-11",
                summary="舊摘要", source_url="https://www.esunbank.com/offer", source_entry_url="https://www.esunbank.com/",
                observed_at="2026-11-14T12:00:00+08:00", last_detail_checked_at="2026-11-14T12:00:00+08:00",
                registration_required=True, registration_windows=[], registration_timing_contracts=[],
                terms_raw="活動日期：2026/11/10~2026/11/11\n單筆滿15,000元，享加碼4%玉山e point回饋。\n登錄辦法：2026/11/17 15:00 開放登錄，於momo指定網頁登錄。",
                max_reward_percent=80, max_reward_amount_twd=9800)
    data.update(changes)
    return data


class CriticalSemanticRegressions(unittest.TestCase):
    def test_replaying_fubon_child_keeps_registration_inside_offer(self):
        from scripts.verify_candidate import has_parent_context
        raw = "【活動一】滿6000元享600元刷卡金\n【活動二】滿15000元享1500元刷卡金\n【活動三】滿30000元享4500元刷卡金\n注意事項\n上述各活動請點選【活動登錄】勾選活動即可完成登錄。\n【活動一至活動三】採分別登錄制。"
        parent = offer(bank_id="taipei_fubon", terms_raw=raw)
        children = expand_offers(parent)
        self.assertEqual(len(children), 3)
        root_child = dict(children[0], id=parent['id'])
        siblings = expand_offers(root_child)
        self.assertEqual({s['id'] for s in siblings[1:]}, {c['id'] for c in children[1:]})
        self.assertTrue(has_parent_context(siblings[1], siblings[1]['source_extraction'], [root_child]))
        for child in children:
            self.assertIn("勾選活動", child["terms_raw"])
            self.assertEqual(expand_offers(child), [child])
            context = child["source_extraction"]
            self.assertTrue(has_parent_context(child, context, [parent]))
            self.assertTrue(has_parent_context(child, context, [deepcopy(child)]))
            self.assertFalse(has_parent_context(child, context, [dict(child, parent_activity_id="other")]))
            self.assertFalse(has_parent_context(child, context, [dict(child, terms_raw="other")]))

    def test_chb_numbered_official_titles_are_not_lost(self):
        html = '<a class="editor_link" href="bonusDetail.jsp?id=3771">25.【百貨購物】信用卡專屬禮遇</a>'
        cards = _chb_cards(html, "https://www.bankchb.com/frontend/bonusDetail.jsp?id=3655", "chb", date(2026, 11, 15))
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["title"], "【百貨購物】信用卡專屬禮遇")

    def test_undated_next_offer_is_still_a_boundary(self):
        rows = expand_offers(offer(title="momo活動", terms_raw=(
            "【活動四】組隊加碼4%\n活動日期：2026/11/10~2026/11/11\n享4%回饋\n11/17 15:00開放登錄\n"
            "【活動五】指定品類優惠\n11/2消費享500點回饋\n11/10 15:00開放登錄")))
        first = compile_offer(rows[0])
        self.assertEqual([w["start"] for w in first["registration_windows"]], ["2026-11-17T15:00:00+08:00"])

    def test_duplicate_notes_do_not_create_duplicate_offers(self):
        rows = expand_offers(offer(title="購物優惠", terms_raw=(
            "【活動一】方案甲\n活動期間：2026/11/1~2026/11/30\n享5%回饋\n"
            "【活動二】方案乙\n活動期間：2026/11/1~2026/11/30\n享10%回饋\n"
            "【活動一】方案甲\n活動期間：2026/11/1~2026/11/30\n享5%回饋")))
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({row["id"] for row in rows}), 2)

    def test_points_without_official_parity_are_not_taiwan_dollars(self):
        item = compile_offer(offer(terms_raw="活動期間：2026/11/1~2026/11/30\n最高享1,500點小樹點回饋"))
        self.assertIsNone(item["max_reward_amount_twd"])
        self.assertIn("點／幣", item["reward_label"])
        self.assertNotIn("NT$", item["reward_label"])

    def test_shared_document_listing_aliases_do_not_cross_prefix_offers(self):
        from scripts.verify_candidate import has_parent_context

        raw = "官方旅遊優惠\n【活動一】機場接送\n活動期間：2026/11/1~2026/11/30\n機場接送最高享10%回饋\n【活動二】飯店優惠\n活動期間：2026/11/1~2026/11/30\n飯店最高享5%回饋\n" + "共同條款\n" * 10
        rows = [offer(id="a", title="機場接送", terms_raw=raw), offer(id="b", title="飯店特價", terms_raw=raw)]
        compiled = compile_catalog(rows, [{"id": "esun", "status": "complete"}])
        self.assertEqual(len(compiled), 2)
        self.assertTrue(all(a["title"].startswith("官方旅遊優惠｜") for a in compiled))
        self.assertTrue(all(len(a["offer_v2"]["source"]["listing_aliases"]) == 2 for a in compiled))
        for child in compiled:
            context = child["source_extraction"]
            self.assertTrue(has_parent_context(child, context, rows))
            self.assertFalse(has_parent_context(child, context, [rows[0], rows[0]]))
            self.assertFalse(has_parent_context(child, context, [rows[0], dict(rows[1], source_url="https://wrong.example/")]))
            self.assertFalse(has_parent_context(dict(child, terms_raw="別筆活動條款"), context, rows))
            self.assertFalse(has_parent_context(dict(child, parent_activity_id="wrong"), context, rows))

    def test_negation_stays_attached_to_excluded_cards(self):
        _, sections = _terms_content("不適用卡別：公司卡、Debit卡。")
        self.assertNotIn("適用卡別：公司卡、Debit卡。", list(sections.values()))
        self.assertIn("不適用卡別", "\n".join(sections.values()))

    def test_numbers_keep_their_business_role(self):
        cases = [
            ("支付80%以上團費，即可享有旅遊平安險保障。", (None, None)),
            ("分期0%利率", (None, None)),
            ("加碼6% mo幣，未出帳消費最高可折抵30%。", (6.0, None)),
            ("最高享12%回饋，另贈NT$1,500刷卡金", (12.0, 1500)),
            ("滿20,000元，享1,000元刷卡金", (None, 1000)),
            ("最高享2,200元刷卡金", (None, 2200)),
            ("旅平險保障2,000萬元", (None, None)),
            ("現折NT$800", (None, 800)),
            ("台灣Pay信用卡華南同樂會_回饋刷卡金1.5%", (1.5, None)),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(reward_values(text), expected)

    def test_range_does_not_collapse_to_first_day(self):
        self.assertEqual(_subactivity_period("活動日期：2026/11/10~2026/11/11", date(2026, 11, 1), date(2026, 11, 30), date(2026, 11, 14)),
                         (date(2026, 11, 10), date(2026, 11, 11)))

    def test_explicit_month_list_is_not_lost_or_extended(self):
        values = _registration_windows("10/15、11/15、12/15的15:00開放登錄", 2026, date(2026, 10, 1), date(2026, 12, 31))
        self.assertEqual([w.start for w in values], [f"2026-{m:02d}-15T15:00:00+08:00" for m in (10, 11, 12)])

    def test_post_spend_registration_remains_actionable(self):
        compiled = compile_offer(offer())
        self.assertTrue(registration_relevant(compiled, date(2026, 11, 14)))
        self.assertFalse(registration_relevant(compiled, date(2026, 11, 18)))
        self.assertEqual(compiled["max_reward_percent"], 4)
        self.assertIsNone(compiled["max_reward_amount_twd"])
        self.assertNotIn("晚於活動期間", compiled["review_message"])

    def test_cancellation_overrides_future_registration(self):
        compiled = compile_offer(offer(official_status="cancelled"))
        self.assertFalse(registration_relevant(compiled, date(2026, 11, 14)))

    def test_merchant_instruction_never_becomes_wrong_bank_portal(self):
        compiled = compile_offer(offer(registration_url="https://www.esunbank.com/portal"))
        self.assertEqual(compiled["registration_url_kind"], "official_instructions")
        self.assertEqual(compiled["registration_url"], compiled["source_url"])

    def test_official_observed_merchant_anchor_is_preserved(self):
        compiled = compile_offer(offer(source_links=[{"text": "momo指定網頁登錄", "url": "https://www.momoshop.com.tw/register"}]))
        self.assertEqual(compiled["registration_url_kind"], "merchant")
        self.assertEqual(compiled["registration_url"], "https://www.momoshop.com.tw/register")
        spoof = compile_offer(offer(source_links=[{"text": "momo指定網頁登錄", "url": "https://www.momoshop.com.tw.evil.example/register"}]))
        self.assertNotEqual(spoof["registration_url_kind"], "merchant")

    def test_verbatim_official_merchant_registration_url_overrides_bank_portal(self):
        compiled = compile_offer(offer(bank_id="ubot", registration_url="https://card.ubot.com.tw/portal",
            terms_raw="活動期間：2026/1/1~2026/12/31\n活動登錄網頁：https://www.taodining.com.tw/26japan/，於活動期間之每月1日15:00起開放登錄。"))
        self.assertEqual(compiled["registration_url"], "https://www.taodining.com.tw/26japan/")
        self.assertEqual(compiled["registration_url_kind"], "merchant")
        proof = next(e for e in compiled["offer_v2"]["evidence"] if e["field"] == "registration_destination")
        self.assertEqual(proof["target_url"], compiled["registration_url"])

    def test_holiday_adjusted_explicit_dates_override_monthly_rule(self):
        raw = "活動期間：2026/10/01~2026/12/31\n本活動於每月01日中午12 : 00起開放登錄，若遇假日順延至次一營業日。(登錄日期如: 10月01日、11月02日、12月01日)"
        compiled = compile_offer(offer(terms_raw=raw))
        self.assertEqual([w["start"] for w in compiled["registration_windows"]],
                         ["2026-10-01T12:00:00+08:00", "2026-11-02T12:00:00+08:00", "2026-12-01T12:00:00+08:00"])
        validate_offer(compiled)

    def test_unannounced_bank_holidays_do_not_create_guessed_reminders(self):
        compiled = compile_offer(offer(terms_raw="活動期間：2026/10/1~2026/12/31\n本活動於每月1日中午12:00起開放登錄，若遇假日順延至次一營業日。"))
        self.assertEqual(compiled["registration_windows"], [])
        self.assertIn("registration_time_unknown", compiled["verification"]["issues"])

    def test_offer_title_quota_exhaustion_disables_reminders_but_not_spending(self):
        compiled = compile_offer(offer(title="【已額滿】指定消費回饋"))
        self.assertEqual(compiled["official_status"], "registration_closed")
        self.assertFalse(registration_relevant(compiled, date(2026, 11, 14)))
        self.assertTrue(all(w["verification"] != "supported" for w in compiled["registration_windows"]))
        self.assertNotIn("BEGIN:VEVENT", build_registration_feed({"generated_at": "2026-11-14T12:00:00+08:00", "activities": [compiled]}))

    def test_monthly_quota_notice_does_not_close_all_registration(self):
        compiled = compile_offer(offer(terms_raw=offer()["terms_raw"] + "\n10月名額已額滿，11月仍可登錄。"))
        self.assertNotEqual(compiled["official_status"], "registration_closed")
        self.assertTrue(registration_relevant(compiled, date(2026, 11, 14)))

    def test_other_numbered_offer_notes_cannot_add_its_registration_time(self):
        compiled = compile_offer(offer(title="PChome｜活動２：累積加碼", terms_raw=(
            "【活動２：累積加碼】2026/11/1~2026/11/30 享1%點數回饋。"
            "※2026/11/30 16:00至2026/11/30 23:59開放登錄。"
            "參加活動一之持卡人須於2026/11/27 16:00至2026/11/30 23:59完成活動登錄。"
            "1.參加本活動須於2026/11/27 16:00至2026/11/30 23:59完成活動登錄。享6%回饋。"
            "CUBE信用卡權益活動期間：2026/7/1~2026/12/31。")))
        self.assertEqual([w["start"] for w in compiled["registration_windows"]], ["2026-11-30T16:00:00+08:00"])
        self.assertNotEqual(compiled["max_reward_percent"], 6)
        self.assertEqual((compiled["start_date"], compiled["end_date"]), ("2026-11-01", "2026-11-30"))
        validate_offer(compiled)

    def test_partial_source_does_not_send_timed_calendar_event(self):
        compiled = compile_offer(offer(), source_status="partial")
        self.assertTrue(compiled["registration_windows"])
        self.assertNotIn("BEGIN:VEVENT", build_registration_feed({"generated_at": "2026-11-14T12:00:00+08:00", "activities": [compiled]}))

    def test_claims_and_evidence_survive_round_trip_and_detect_tampering(self):
        compiled = json.loads(json.dumps(compile_offer(offer())))
        validate_offer(compiled)
        compiled["offer_v2"]["evidence"][0]["quote"] = "tampered"
        with self.assertRaises(ValueError):
            validate_offer(compiled)

    def test_changed_reward_or_time_cannot_reuse_valid_evidence(self):
        compiled = compile_offer(offer())
        changed = deepcopy(compiled)
        changed["offer_v2"]["reward_rules"][0]["value"] = 80
        with self.assertRaises(ValueError):
            validate_offer(changed)
        changed = deepcopy(compiled)
        changed["registration_windows"][0]["start"] = "2026-11-18T15:00:00+08:00"
        with self.assertRaises(ValueError):
            validate_offer(changed)

    def test_changed_reward_unit_or_period_cannot_reuse_valid_evidence(self):
        compiled = compile_offer(offer(terms_raw="活動期間：2026/11/1~2026/11/30\n最高享1,500點小樹點回饋"))
        changed = deepcopy(compiled)
        changed["offer_v2"]["reward_rules"][0]["unit"] = "TWD"
        changed["max_reward_amount_twd"] = 1500
        with self.assertRaises(ValueError):
            validate_offer(changed)
        changed = deepcopy(compiled)
        changed["end_date"] = "2026-12-31"
        changed["offer_v2"]["spend_period"]["end"] = "2026-12-31"
        with self.assertRaises(ValueError):
            validate_offer(changed)
    def test_time_correction_preserves_uid_and_removal_has_tombstone(self):
        payload = {"generated_at": "2026-11-14T12:00:00+08:00", "activities": [compile_offer(offer())]}
        previous = build_registration_feed(payload)
        changed = offer()
        changed["terms_raw"] = changed["terms_raw"].replace("15:00", "16:00")
        current = build_registration_feed({**payload, "activities": [compile_offer(changed)]})
        import re
        self.assertEqual(re.search(r"UID:(.+)", previous).group(1), re.search(r"UID:(.+)", current).group(1))
        self.assertFalse(cancellation_records(previous, current))
        removed = build_registration_feed({**payload, "activities": []})
        records = cancellation_records(previous, removed)
        cancelled = build_registration_feed({**payload, "activities": [], "calendar_cancellations": records})
        self.assertIn("STATUS:CANCELLED", cancelled)
        self.assertIn("SEQUENCE:", current)

    def test_migration_keeps_unchanged_published_uid(self):
        compiled = compile_offer(offer())
        legacy = deepcopy(compiled)
        legacy.pop("verification")
        for window in legacy["registration_windows"]:
            window.pop("action_id", None)
        baseline = build_registration_feed({"generated_at": "2026-11-14T11:00:00+08:00", "activities": [legacy]})
        payload = {"generated_at": "2026-11-14T12:00:00+08:00", "activities": [compiled]}
        prepare_calendar_migration(payload, baseline)
        migrated = parse_feed_events(build_registration_feed(payload))
        self.assertEqual(migrated[0]["UID"], parse_feed_events(baseline)[0]["UID"])
        self.assertEqual(payload["calendar_migration"]["retained_uids"], 1)
        self.assertFalse(payload["calendar_cancellations"])

    def test_migration_uses_explicit_baseline_without_candidate_tombstones(self):
        payload = {"generated_at": "2026-11-14T12:00:00+08:00", "activities": [compile_offer(offer())]}
        baseline = build_registration_feed({"generated_at": "2026-11-14T11:00:00+08:00", "activities": []})
        payload["calendar_cancellations"] = [{"uid": "never-published", "start": "20261117T070000Z"}]
        prepare_calendar_migration(payload, baseline)
        once = build_registration_feed(payload)
        prepare_calendar_migration(payload, baseline)
        self.assertEqual(once, build_registration_feed(payload))
        self.assertNotIn("never-published", once)

    def test_cancelled_recurring_master_preserves_its_original_rule(self):
        baseline = "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "BEGIN:VEVENT", "UID:old-monthly", "DTSTART:20261017T070000Z", "DTEND:20261017T071500Z", "RRULE:FREQ=MONTHLY;COUNT=3", "END:VEVENT", "END:VCALENDAR", ""])
        payload = {"generated_at": "2026-11-14T12:00:00+08:00", "activities": []}
        prepare_calendar_migration(payload, baseline)
        event = parse_feed_events(build_registration_feed(payload))[0]
        self.assertEqual(event["STATUS"], "CANCELLED")
        self.assertEqual(event["RRULE"], "FREQ=MONTHLY;COUNT=3")
        self.assertEqual(payload["calendar_migration"]["cancelled_recurring_masters"], 1)

    def test_calendar_parser_rejects_duplicate_uid(self):
        feed = build_registration_feed({"generated_at": "2026-11-14T12:00:00+08:00", "activities": [compile_offer(offer())]})
        import re
        event = re.search(r"BEGIN:VEVENT.*?END:VEVENT", feed, re.S).group()
        with self.assertRaises(ValueError):
            parse_feed_events(feed.replace("END:VCALENDAR", event + "\r\nEND:VCALENDAR"))

    def test_ambiguous_scope_has_no_invented_reward_or_reminder(self):
        compiled = compile_offer(offer(terms_raw="【活動一】\n活動期間：2026/11/1~2026/11/10\n享10%回饋\n【活動二】\n活動期間：2026/11/11~2026/11/30\n11/20 10:00開放登錄，享20%回饋"))
        self.assertEqual(compiled["verification"]["scope"], "needs_review")
        self.assertIsNone(compiled["max_reward_percent"])
        self.assertFalse(compiled["registration_windows"])

    def test_html_preserves_h4_boundaries_and_separates_table_cells(self):
        page = parse_page("<h4>方案甲</h4><p>活動期間：11/1~11/2</p><table><tr><td>10,000</td><td>1,000</td></tr></table>", "https://bank.example/")
        self.assertIn("方案甲", page.heading_records)
        self.assertIn("10,000 1,000", page.text)


class BankMigrationRegressions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).parent / "fixtures/v2/bank_inputs.json.gz"
        cls.snapshot = json.loads(gzip.decompress(path.read_bytes()))
        cls.compiled = compile_catalog(deepcopy(cls.snapshot["activities"]), cls.snapshot["source_health"])

    def test_all_18_banks_are_accounted_for(self):
        self.assertEqual(len(self.snapshot["activities"]), 54)
        self.assertEqual({a["bank_id"] for a in self.compiled}, {h["id"] for h in self.snapshot["source_health"]})
        self.assertEqual(len({a["bank_id"] for a in self.compiled}), 18)
        self.assertEqual(len({a["id"] for a in self.compiled}), len(self.compiled))
        for item in self.compiled:
            with self.subTest(bank=item["bank_id"], activity=item["id"]):
                validate_offer(item)

    def test_esun_six_does_not_inherit_motorcycle_time_or_parent_reward(self):
        item = next(a for a in self.compiled if a["id"] == "esun-59e0d8fea33b")
        self.assertEqual(item["max_reward_amount_twd"], 1000)
        self.assertIsNone(item["max_reward_percent"])
        self.assertEqual([w["start"] for w in item["registration_windows"]], ["2026-11-25T17:00:00+08:00"])
        self.assertNotIn("機車館限定", item["terms_raw"])

    def test_actual_momo_four_keeps_date_range_and_late_registration(self):
        item = next(a for a in self.compiled if a["id"] == "esun-d0142cd3650e")
        self.assertEqual(item["end_date"], "2026-11-11")
        self.assertEqual(item["max_reward_percent"], 4)
        self.assertTrue(registration_relevant(item, date(2026, 11, 14)))

    def test_immutable_release_hashes_and_source_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = {"schema_version": 10, "data_model": "evidence_bound_offers_v2", "generated_at": "2026-11-14T12:00:00+08:00",
                       "sources": self.snapshot["source_health"], "activities": self.compiled}
            _write_public_artifacts(payload, root / "promotions.json")
            public = json.loads((root / "promotions.json").read_text())
            bank_rows = {}
            for ref in public['catalog']['bank_files'].values():
                bank_rows.update({r['id']: r for r in json.loads((root / ref).read_text())['activities']})
            self.assertEqual(len(bank_rows), len(self.compiled))
            self.assertTrue(all(row == bank_rows[row['id']] for row in public['activities']))
            pointer = json.loads((root / "release.json").read_text())
            manifest_path = root / pointer["manifest"]
            manifest = json.loads(manifest_path.read_text())
            self.assertEqual(pointer["release_id"], manifest["release_id"])
            for reference, expected in manifest["files"].items():
                self.assertEqual(hashlib.sha256((manifest_path.parent / reference).read_bytes()).hexdigest(), expected)


if __name__ == "__main__":
    unittest.main()


class FailedSourceTests(unittest.TestCase):
    def test_missing_prior_document_stays_listing_only(self):
        from card_promotions_monitor import documents
        from card_promotions_monitor.v2 import compile_public_catalog
        row = offer()
        row["source_document"] = dict(content_hash="a" * 64, url=row["source_url"], status_code=200)
        with tempfile.TemporaryDirectory() as folder:
            documents.configure_capture(Path(folder))
            try:
                result, = compile_public_catalog([row], [{"id": "esun", "status": "failed"}])
            finally:
                documents.configure_capture(None)
        self.assertEqual(result["verification"]["title"], "listing_only")
        self.assertFalse(result["registration_required"])
        self.assertEqual(result["registration_windows"], [])
        validate_offer(result)
