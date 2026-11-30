import gzip
import json
import unittest
from copy import deepcopy
from datetime import date
from pathlib import Path

from card_promotions_monitor.html_components import native_offers
from card_promotions_monitor.extractors import _registration_windows
from card_promotions_monitor.v2 import compile_offer, validate_offer


class EsunNativeComponentsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sources = json.loads(gzip.decompress((Path(__file__).parent / 'fixtures/v2/esun-components.json.gz').read_bytes()))
        cls.inputs = [row for s in cls.sources for row in native_offers(s['base'], s['html'], s['receipt'], s['plan'])]
        cls.rows = [compile_offer(row) for row in cls.inputs]
        cls.byid = {r['id']: r for r in cls.rows}

    def test_all_reviewed_native_scopes_validate(self):
        self.assertEqual(len(self.sources), 21)
        self.assertEqual(len(self.rows), 61)
        self.assertEqual(len(self.byid), 61)
        for row in self.rows:
            validate_offer(row)
            self.assertEqual(row['verification']['scope'], 'supported')
        unknown = [r['id'] for r in self.rows if r['verification']['spend_period'] == 'unknown']
        self.assertEqual(unknown, ['esun-20c98e573efd'])

    def test_daimaru_cash_is_five_not_tax_discount_and_card_ads(self):
        row = self.byid['esun-2600bd39e2b6']
        self.assertEqual(row['max_reward_percent'], 5)
        self.assertEqual(row['reward_label'], '5%')
        self.assertEqual((row['start_date'], row['end_date']), ('2026-07-01', '2026-12-31'))
        self.assertNotIn('立即辦卡', row['terms_raw'])
        self.assertIn('立即辦卡', row['source_extraction']['text'])
        self.assertNotIn('優惠達人', row['title'])

    def test_snow_peak_coupon_has_its_own_cross_year_period(self):
        row = self.byid['esun-5339e0fcb50d']
        self.assertEqual((row['start_date'], row['end_date']), ('2026-04-01', '2027-03-31'))
        self.assertEqual(row['verification']['benefit_kind'], 'discount')
        self.assertIsNone(row['max_reward_percent'])
        self.assertFalse(row['offer_v2']['reward_rules'])
        self.assertIn('7%', row['summary'])

    def test_happy_go_points_do_not_become_ntd_or_card_rate(self):
        row = self.byid['esun-bce5bd6fcc4e']
        self.assertEqual(row['verification']['period_kind'], 'application')
        self.assertEqual(row['verification']['spend_period'], 'not_applicable')
        self.assertIsNone(row['max_reward_amount_twd'])
        self.assertIsNone(row['max_reward_percent'])
        self.assertIn('500 點', row['reward_label'])
        self.assertFalse(row['registration_required'])
        self.assertFalse(row['offer_v2']['registration_actions'])

    def test_vouchers_do_not_become_cash_or_point_rates(self):
        for id in ['esun-602f42cd2047', 'esun-c748e8aa5ff0', 'esun-978945074e74', 'esun-6a7a158bff6c', 'esun-b63d6f298914']:
            row = self.byid[id]
            self.assertEqual(row['verification']['benefit_kind'], 'voucher')
            self.assertIsNone(row['max_reward_amount_twd'])
            self.assertIsNone(row['max_reward_percent'])
        self.assertIn('100元悠遊付', self.byid['esun-6a7a158bff6c']['summary'])

    def test_gogoro_purchase_and_battery_dates_do_not_cross(self):
        purchase = self.byid['esun-8a3c0bf8d91d']
        battery = self.byid['esun-20c98e573efd']
        self.assertEqual(purchase['verification']['spend_period'], 'supported')
        self.assertEqual(battery['verification']['spend_period'], 'unknown')
        self.assertEqual(purchase['registration_windows'][0]['start'], '2026-12-05T10:00:00+08:00')
        self.assertEqual(purchase['registration_windows'][-1]['start'], '2027-04-05T10:00:00+08:00')
        self.assertEqual(len(purchase['registration_windows']), 5)
        self.assertTrue(purchase['registration_required'])
        self.assertFalse(battery['registration_windows'])

    def test_same_month_rules_expand_all_months_not_only_example(self):
        for id, count, first in [('esun-bb24823aba3c', 4, '2026-09-15'), ('esun-dab92a144100', 6, '2026-07-15')]:
            windows = self.byid[id]['registration_windows']
            self.assertEqual(len(windows), count)
            self.assertEqual(windows[0]['start'][:10], first)
            self.assertEqual(windows[-1]['start'], '2026-12-15T10:00:00+08:00')
            self.assertEqual(windows[-1]['end'], '2026-12-31T23:59:00+08:00')
            self.assertTrue(all(w['verification'] == 'supported' for w in windows))

    def test_travel_booking_period_is_not_spending_or_departure(self):
        rows = [r for r in self.rows if r['verification']['period_kind'] == 'booking']
        self.assertEqual(len(rows), 39)
        for row in rows:
            self.assertEqual(row['verification']['spend_period'], 'not_applicable')
            self.assertFalse(row['offer_v2']['reward_rules'])
            self.assertFalse(row['offer_v2']['registration_actions'])
        for id in ['esun-18ffa8cfaea9', 'esun-3f633d3ff823']:
            self.assertEqual(self.byid[id]['start_date'], '2026-03-20')
        south = [r for r in rows if '中南美洲' in r['title']]
        self.assertEqual(len(south), 2)
        self.assertEqual({r['start_date'] for r in south}, {'2026-07-01', '2026-07-25'})
        self.assertEqual({r['end_date'] for r in south}, {'2026-12-31'})
        antarctic = [r for r in rows if '南極郵輪' in r['title']]
        self.assertEqual(len(antarctic), 2)
        self.assertTrue(all(r['end_date'] == '2026-12-31' for r in antarctic))

    def test_visa_requires_registration_and_receipt_not_just_card_binding(self):
        row = next(r for r in self.rows if r['title'].startswith('日本Visa Select'))
        self.assertTrue(row['registration_required'])
        self.assertEqual(row['verification']['registration_requirement'], 'required')
        self.assertIn('registration_time_unknown', row['verification']['issues'])
        self.assertFalse(row['registration_windows'])
        self.assertIsNone(row['max_reward_amount_twd'])
        self.assertIn('15天內', row['summary'])
        self.assertEqual(row['registration_url_kind'], 'official_instructions')
        self.assertEqual(row['registration_url'], row['source_url'])

    def test_phoenix_combination_conflict_is_kept_visible(self):
        rows = [r for r in self.rows if r['source_url'].endswith('sno=3276')]
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertIn('source_terms_conflict', row['verification']['issues'])
            self.assertTrue(row['needs_review'])
            self.assertIn('說法不一致', row['summary'])

    def test_agoda_booking_dates_do_not_expand_to_stay_dates(self):
        rows = [r for r in self.rows if r['source_url'].endswith('sno=3300')]
        self.assertEqual(len(rows), 5)
        expected = [('2026-04-01', '2027-03-31'), ('2026-07-01', '2027-03-31'), ('2026-01-01', '2027-03-31'), ('2026-05-16', '2027-03-31'), ('2026-01-01', '2026-12-31')]
        for row, period in zip(rows, expected):
            self.assertEqual((row['start_date'], row['end_date']), period)
            self.assertEqual(row['verification']['period_kind'], 'booking')
            self.assertIsNone(row['max_reward_amount_twd'])
            self.assertIsNone(row['max_reward_percent'])

    def test_fuel_discounts_and_exclusive_point_schemes_do_not_add_up(self):
        rows = [r for r in self.rows if r['source_url'].endswith('sno=7013')]
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(r['max_reward_percent'] is None and r['max_reward_amount_twd'] is None for r in rows))
        taiya = next(r for r in rows if '台亞' in r['title'])
        self.assertIn('不能與降價、F幣或優惠券併用', taiya['summary'])
        cpc = [r for r in rows if r['title'].startswith('中油加油')]
        self.assertEqual({r['end_date'] for r in cpc}, {'2026-12-31', '2027-02-28'})
        shanlong = next(r for r in rows if '山隆' in r['title'])
        self.assertIn('不再享卡片一般消費基本回饋', shanlong['summary'])

    def test_registration_requirement_quote_cannot_be_fabricated(self):
        row = deepcopy(self.inputs[0])
        row['source_extraction']['review']['registration_requirement_excerpt'] = '須登錄虛構活動'
        with self.assertRaisesRegex(ValueError, 'registration requirement lacks'):
            compile_offer(row)

    def test_native_binding_fails_when_document_or_subscope_changes(self):
        source = self.sources[0]
        plan = deepcopy(source['plan'])
        plan['offers'][0]['text_hash'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'component changed'):
            native_offers(source['base'], source['html'], source['receipt'], plan)
        plan = deepcopy(source['plan'])
        plan['offers'][0]['segments'] = ['fabricated official terms']
        with self.assertRaisesRegex(ValueError, 'sub-scope absent'):
            native_offers(source['base'], source['html'], source['receipt'], plan)

    def test_monthly_opening_cannot_fall_after_activity_end(self):
        rule = '每月限量1,200名，開放登錄時間：當月15日早上10:00:00~當月最後一日23:59:59止。'
        self.assertEqual(_registration_windows(rule, 2026, date(2026, 9, 1), date(2026, 9, 10)), [])

    def test_relative_schedule_requires_both_bounds_monthly_and_same_offset(self):
        literal = '每月限量1,200名，開放登錄時間：當月15日早上10:00:00~當月最後一日23:59:59止。'
        for text, start, end in [(literal, None, None), (literal.replace('每月', '總計'), date(2026, 9, 1), date(2026, 12, 31)), (literal.replace('~當月', '~次月'), date(2026, 9, 1), date(2026, 12, 31)), (literal.replace('早上10:00:00', '早上25:00:00'), date(2026, 9, 1), date(2026, 12, 31)), (literal.replace('止。', '，遇假日順延。'), date(2026, 9, 1), date(2026, 12, 31))]:
            self.assertEqual(_registration_windows(text, 2026, start, end), [])


if __name__ == '__main__':
    unittest.main()
