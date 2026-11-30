import gzip
import hashlib
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from card_promotions_monitor.documents import configure_capture, receipt_for_body
from card_promotions_monitor.cli import annotate_source_registration_coverage
from card_promotions_monitor.extractors import extract_sunny, extract_esun, _parse_period
from card_promotions_monitor.fetch import FetchResult
from card_promotions_monitor.sunny import campaign_cards
from card_promotions_monitor.v2 import compile_offer, validate_offer
from test_v2 import offer
from scripts.version_frontend_assets import versioned_html


def result(url, body):
    return FetchResult(url, url, 200, body, "text/html", hashlib.sha256(body.encode()).hexdigest())


class SourceRecoveryTests(unittest.TestCase):
    def tearDown(self):
        configure_capture(None)

    def test_frontend_changed_module_cannot_keep_the_previous_cache_key(self):
        with tempfile.TemporaryDirectory() as directory:
            docs = Path(directory)
            (docs / "assets").mkdir()
            (docs / "index.html").write_text('<script src="./assets/module.js?v=old"></script>')
            asset = docs / "assets/module.js"
            asset.write_text('const version = 1;')
            first = versioned_html(docs)
            (docs / "index.html").write_text(first)
            self.assertEqual(versioned_html(docs), first)
            asset.write_text('const version = 2;')
            self.assertNotEqual(versioned_html(docs), first)

    def test_actual_sunny_grid_counts_campaigns_and_navigation_separately(self):
        raw = gzip.decompress((Path(__file__).parent / "fixtures/v2/sunny-grid.html.gz").read_bytes()).decode()
        cards, total = campaign_cards(raw, "https://www.sunnybank.com.tw/net/Main/Page/6?onews=1")
        self.assertEqual((len(cards), total), (28, 39))
        self.assertEqual(len({c["url"] for c in cards}), 28)
        self.assertIn("冬季旅遊攻略", " ".join(c["title"] for c in cards))

    def test_sunny_grid_format_change_does_not_silently_drop_cards(self):
        with self.assertRaises(ValueError):
            campaign_cards('<h3>專案活動專區</h3><div class="card"><h5>活動甲</h5></div>', "https://www.sunnybank.com.tw")

    def test_paginated_same_endpoint_retains_each_body_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            configure_capture(Path(directory))
            first = result("https://bank.example/api", "第一頁")
            second = result("https://bank.example/api", "第二頁")
            self.assertEqual(receipt_for_body(first.text)["content_hash"], first.content_hash)
            self.assertEqual(receipt_for_body(second.text)["content_hash"], second.content_hash)
            self.assertNotEqual(first.content_hash, second.content_hash)

    def test_live_image_campaign_uses_listing_evidence_without_inventing_terms(self):
        source = {"id": "sunny", "bank_name": "陽信銀行", "entry_url": "https://www.sunnybank.com.tw/list", "official_domains": ["sunnybank.com.tw"]}
        grid = '<h3>專案活動專區</h3><div class="card"><a href="/detail">活動</a><h5>最高10%回饋</h5><p class="card-text">活動期間:115/11/1-115/12/31</p></div>'
        with tempfile.TemporaryDirectory() as directory:
            configure_capture(Path(directory))
            entry = result(source["entry_url"], grid)
            detail = result("https://www.sunnybank.com.tw/detail", '<title>圖片活動</title><img src="terms.jpg">')
            with patch("card_promotions_monitor.extractors.fetch_text", return_value=entry), patch("card_promotions_monitor.extractors._fetch_many", return_value={detail.final_url: detail}):
                rows, health, _ = extract_sunny(source, now=datetime(2026, 11, 15, tzinfo=ZoneInfo("Asia/Taipei")), percent_threshold=10, amount_threshold=500)
            self.assertEqual(health.status, "partial")
            item = compile_offer(rows[0].to_dict(), source_status=health.status)
            self.assertEqual((item["start_date"], item["end_date"]), ("2026-11-01", "2026-12-31"))
            self.assertIsNone(item["max_reward_percent"])
            self.assertNotIn("不支援", item["summary"])
            self.assertIn("尚未完成辨識", item["summary"])
            self.assertEqual(item["offer_v2"]["registration_actions"], [])
            proof = next(e for e in item["offer_v2"]["evidence"] if e["field"] == "spend_period")
            self.assertEqual(proof["url"], source["entry_url"])
            self.assertEqual(proof["source_document_hash"], receipt_for_body(grid)["content_hash"])
            validate_offer(item)

    def test_iso_periods_are_supported_without_borrowing_another_period(self):
        self.assertEqual(_parse_period("2026-09-01~2026-11-30", 2026), (date(2026, 9, 1), date(2026, 11, 30)))
        item = compile_offer(offer(terms_raw="活動期間\n2026-09-01~2026-11-30\n享5%現金回饋"))
        self.assertEqual((item["start_date"], item["end_date"]), ("2026-09-01", "2026-11-30"))
        validate_offer(item)

    def test_unqualified_closed_suffix_stops_registration_without_closing_spending(self):
        item = compile_offer(offer(title="日本指定商戶消費優惠_已額滿"))
        self.assertEqual(item["official_status"], "registration_closed")
        self.assertFalse(any(w["verification"] == "supported" for w in item["registration_windows"]))
        health = [{"id": item["bank_id"]}]
        annotate_source_registration_coverage([item], health)
        self.assertEqual(health[0]["registration_required_count"], 1)
        self.assertEqual(health[0]["registration_time_confirmed_count"], 0)

    def test_esun_official_redirect_is_retained_as_unverified_listing(self):
        source = {"id": "esun", "bank_name": "玉山銀行", "entry_url": "https://www.esunbank.com/list", "data_url": "https://www.esunbank.com/api", "official_domains": ["esunbank.com"], "item_id": "x", "detail_root": "/"}
        body = '<input id="total" value="1"><div class="paginationList"><a href="/discount/shopInfo?sno=100"><p class="l-cardDiscountAllContent__discount--title">旅遊優惠</p><p class="l-cardDiscountAllContent__discount--word">最高10%回饋</p></a></div>'
        with tempfile.TemporaryDirectory() as directory:
            configure_capture(Path(directory))
            entry, api = result(source["entry_url"], "入口"), result(source["data_url"], body)
            error = RuntimeError("Redirected outside official domains: https://mstr.cd/example")
            with patch("card_promotions_monitor.extractors.fetch_text", side_effect=[entry, api]), patch("card_promotions_monitor.extractors._fetch_many", return_value={"https://www.esunbank.com/discount/shopInfo?sno=100": error}):
                rows, health, _ = extract_esun(source, now=datetime(2026, 11, 15, tzinfo=ZoneInfo("Asia/Taipei")), percent_threshold=10, amount_threshold=500)
            self.assertEqual(len(rows), 1)
            self.assertEqual(health.status, "partial")
            self.assertIn("1/1 頁", health.message)
            item = compile_offer(rows[0].to_dict(), source_status=health.status)
            self.assertEqual(item["source_listing"]["external_url"], "https://mstr.cd/example")
            self.assertIsNone(item["max_reward_percent"])
            self.assertFalse(item["registration_windows"])
            validate_offer(item)
