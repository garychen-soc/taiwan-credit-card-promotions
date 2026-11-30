import gzip
import hashlib
import json
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from card_promotions_monitor.documents import configure_capture
from card_promotions_monitor.external_offers import verify_external_offer, FLYWIRE_LINK, valid_redirect
from card_promotions_monitor.fetch import FetchResult
from card_promotions_monitor.image_terms import load_image_terms
from card_promotions_monitor.models import Promotion
from card_promotions_monitor.sunny import scoped_new_card_terms
from card_promotions_monitor.semantics import reward_values
from card_promotions_monitor.v2 import compile_catalog, compile_offer, validate_offer, bank_validation
from test_v2 import offer

FIXTURES = Path(__file__).parent / "fixtures/v2"


class OCRTermsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snapshot = json.loads(gzip.decompress((FIXTURES / "sunny-ocr.json.gz").read_bytes()))
        configure_capture(None)
        cls.compiled = compile_catalog(deepcopy(cls.snapshot["activities"]), [cls.snapshot["health"]])

    def test_all_27_pages_and_57_images_have_bound_transcriptions(self):
        self.assertEqual(len(self.snapshot["activities"]), 27)
        images = [d for a in self.snapshot["activities"] for d in a["source_extraction"]["documents"]]
        self.assertEqual(len(images), 57)
        for item in self.compiled:
            validate_offer(item)
            for proof in item["offer_v2"]["evidence"]:
                if proof.get("image_sha256"):
                    self.assertTrue(proof["ocr_sha256"])

    def test_bank_review_totals_include_adapter_review_flags(self):
        item = compile_offer(offer())
        item["needs_review"] = True
        report = bank_validation([item], [{"id":"esun","bank_name":"玉山","status":"complete"}])
        self.assertEqual(report[0]["review_offers"], 1)

    def test_new_card_html_does_not_inherit_all_other_card_benefits(self):
        scoped = scoped_new_card_terms("鑫世界卡新卡首刷禮", "卡片權益\n─ 新卡首刷禮 ─\n活動期間：115/7/1~115/12/31\n核卡後60天消費滿8萬元贈現金紅利點數 2,000點。\n｜ 現金紅利 累積無限\n其他消費享8%回饋")
        self.assertNotIn("8%", scoped["text"])
        self.assertEqual(scoped["review"]["period_kind"], "application")

    def test_seven_shopping_days_never_share_the_wrong_opening_time(self):
        rows = [a for a in self.compiled if a.get("parent_activity_id") == "sunny-dae897f408d2"]
        self.assertEqual(len(rows), 7)
        for item in rows:
            policy = item["source_extraction"]["review"]
            self.assertEqual(item["max_reward_amount_twd"], policy["expected_reward_twd"])
            self.assertIn("VISA金融卡不適用分期", item["terms_raw"])
            windows = item["registration_windows"]
            self.assertEqual(len(windows), 6)
            for window in windows:
                start = datetime.fromisoformat(window["start"])
                self.assertEqual((start.day, start.hour), (policy["expected_open_day"], policy["expected_open_hour"]))
                self.assertEqual(window["precision"], "datetime")

    def test_new_card_application_period_is_not_a_spending_calendar(self):
        item = next(a for a in self.compiled if a["id"] == "sunny-9818696bbc3c")
        self.assertEqual(item["verification"]["period_kind"], "application")
        self.assertEqual(item["offer_v2"]["spend_period"]["verification"], "not_applicable")
        self.assertEqual(item["max_reward_amount_twd"], 300)
        self.assertIn("分三次", item["summary"])

    def test_official_inconsistent_reward_is_not_silently_resolved(self):
        item = next(a for a in self.compiled if a["id"] == "sunny-4a02078018c6")
        self.assertIn("source_terms_conflict", item["verification"]["issues"])
        self.assertIsNone(item["max_reward_percent"])
        self.assertTrue(any(w["start"] == "2026-12-10T10:00:00+08:00" for w in item["registration_windows"]))

    def test_points_and_setup_flow_do_not_become_cash_or_campaign_registration(self):
        points = next(a for a in self.compiled if a["id"] == "sunny-a4d1483b388d")
        self.assertIsNone(points["max_reward_amount_twd"])
        self.assertIn("20,000", points["reward_label"])
        setup = next(a for a in self.compiled if a["id"] == "sunny-5c505aec2174")
        self.assertFalse(setup["registration_required"])
        self.assertEqual(setup["verification"]["registration_requirement"], "not_applicable")
        self.assertEqual(setup["registration_windows"], [])

    def test_unvalued_points_percentage_is_not_ranked_as_cashback(self):
        item = compile_offer(offer(terms_raw="活動期間：2026/11/1~2026/11/30\n最高享10% OPENPOINT點數回饋"))
        self.assertIn("點數回饋", item["reward_label"])
        self.assertFalse(item["high_return"])

    def test_loan_cost_discount_foreign_currency_and_draw_are_not_twd_rewards(self):
        for text in ("最高享18%OFF", "分期利率4.88%", "有機會抽中10,000元刷卡金", "最高享65元人民幣回饋"):
            with self.subTest(text=text):
                self.assertEqual(reward_values(text), (None, None))
        item = compile_offer(offer(terms_raw="活動期間：2026/11/1~2026/11/30\n最高享65元人民幣回饋"))
        self.assertIsNone(item["max_reward_amount_twd"])
        self.assertIn("CNY", item["reward_label"])

    def test_changed_image_cannot_unlock_a_reviewed_transcript(self):
        activity = self.snapshot["activities"][0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            policy = deepcopy(activity["source_extraction"]["review"])
            policy["image_hashes"] = policy["image_hashes"][:1]
            policy["ocr_hashes"] = policy["ocr_hashes"][:1]
            (root / "config/source_image_reviews.json").write_text(json.dumps({activity["source_url"]: policy}))
            image_url = activity["source_extraction"]["documents"][0]["url"]
            html = f'<img src="{image_url}">'
            digest = hashlib.sha256(b"changed-image").hexdigest()
            (root / "data/source_media").mkdir(parents=True)
            (root / "data/source_ocr").mkdir(parents=True)
            (root / "data/source_media" / (digest+".image")).write_bytes(b"changed-image")
            (root / "data/source_ocr" / (digest+".json")).write_text(json.dumps({"image_sha256":digest,"text":"changed","recognizer":"test","width":1,"height":1,"lines":[]}))
            with patch("scripts.collect_sunny_images.download", return_value={"sha256": digest}):
                self.assertIsNone(load_image_terms(activity["source_url"], html, root=root))

    def test_changed_point_unit_and_ocr_text_are_detected(self):
        item = deepcopy(next(a for a in self.compiled if a["id"] == "sunny-a4d1483b388d"))
        item["offer_v2"]["reward_rules"][0]["unit"] = "TWD"
        item["max_reward_amount_twd"] = 20000
        with self.assertRaises(ValueError): validate_offer(item)
        item = deepcopy(next(a for a in self.compiled if a["id"] == "sunny-a4d1483b388d"))
        item["source_extraction"]["documents"][0]["text"] = "tampered OCR"
        with self.assertRaises(ValueError): validate_offer(item)


class ExternalOfferTests(unittest.TestCase):
    def test_shortlink_cannot_switch_oid_issuer_or_host(self):
        target="https://specials.priceless.com/zh-tw/offers/Flywire?Oid=202610210001&issuerId=&productId="
        self.assertTrue(valid_redirect(target))
        self.assertFalse(valid_redirect(target.replace("202610210001", "202610010003")))
        self.assertFalse(valid_redirect(target.replace("issuerId=", "issuerId=another-bank")))
        self.assertFalse(valid_redirect(target.replace("specials.priceless.com", "specials.priceless.com.evil.example")))

    @patch("card_promotions_monitor.external_offers.verify_shortlink", return_value="https://specials.priceless.com/zh-tw/offers/Flywire?Oid=202610210001&issuerId=&productId=")
    def test_exact_taiwan_oid_and_taipei_midnight_are_required(self, redirect):
        payload = json.loads((FIXTURES / "flywire-tw.json").read_text())
        class Session:
            def __init__(self, domains): pass
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def fetch_json(self, url, **kwargs):
                self.request = kwargs["json_body"]
                raw = json.dumps(payload, ensure_ascii=False)
                return FetchResult(url, url, 200, raw, "application/json", hashlib.sha256(raw.encode()).hexdigest()), payload
        with tempfile.TemporaryDirectory() as directory:
            configure_capture(Path(directory))
            promotion = Promotion.from_dict(offer())
            self.assertTrue(verify_external_offer(promotion, FLYWIRE_LINK, session_factory=Session))
            self.assertEqual((promotion.start_date, promotion.end_date), ("2026-10-01", "2027-04-05"))
            item = compile_offer(promotion.to_dict())
            self.assertIsNone(item["max_reward_percent"])
            self.assertIsNone(item["max_reward_amount_twd"])
            self.assertFalse(item["registration_required"])
            validate_offer(item)
            payload["data"]["offerId"] = "another-bank-offer"
            self.assertFalse(verify_external_offer(promotion, FLYWIRE_LINK, session_factory=Session))
            payload["data"]["offerId"] = "202610210001"
            payload["data"]["sourceMarketNameList"] = ["香港地區"]
            self.assertFalse(verify_external_offer(promotion, FLYWIRE_LINK, session_factory=Session))
        configure_capture(None)
