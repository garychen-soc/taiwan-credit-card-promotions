import gzip
import json
import unittest
from copy import deepcopy
from pathlib import Path
from card_promotions_monitor.html_components import native_offers
from card_promotions_monitor.html_tools import parse_page
from card_promotions_monitor.v2 import compile_offer, validate_offer

FIX = Path(__file__).parent/'fixtures/v2'
def fixture(name): return json.loads(gzip.decompress((FIX/name).read_bytes()))

class TravelDiningEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.travel = fixture('travel-components.json.gz')
        cls.travel_inputs = [r for s in cls.travel for r in native_offers(s['base'], s['html'], s['receipt'], s['plan'])]
        cls.travel_rows = [compile_offer(r) for r in cls.travel_inputs]
        cls.dining = fixture('dining-scopes.json.gz')
        cls.dining_rows = [compile_offer(s['base']) for s in cls.dining]
        cls.drugstore = fixture('drugstore-scopes.json.gz')
        cls.drug_rows = [compile_offer(s['base']) for s in cls.drugstore]
        cls.rows = cls.travel_rows + cls.dining_rows + cls.drug_rows

    def test_all_42_offers_follow_exact_official_source_scopes(self):
        self.assertEqual(len(self.rows), 42)
        for r in self.rows:
            validate_offer(r)
            self.assertNotEqual(r['verification']['spend_period'], 'unknown')
        for group in [self.dining, self.drugstore]:
            for s in group:
                full = parse_page(s['source_html'], s['base']['source_url']).text
                self.assertTrue(all(part in full for part in s['segments']))

    def test_lottery_is_not_guaranteed_cash_or_card_spending(self):
        row = next(r for r in self.travel_rows if '抽獎' in r['title'])
        self.assertEqual(row['verification']['period_kind'], 'program')
        self.assertEqual(row['verification']['spend_period'], 'not_applicable')
        self.assertIsNone(row['max_reward_amount_twd'])
        self.assertTrue(row['registration_required'])
        self.assertFalse(row['offer_v2']['registration_actions'])
        self.assertIn('抽出3名', row['summary'])

    def test_klook_esim_card_requirement_does_not_leak_to_hotel_coupon(self):
        hotel = next(r for r in self.travel_rows if r['title']=='Klook｜優惠一：海外飯店89折')
        esim = next(r for r in self.travel_rows if 'Klook eSIM 5折' in r['title'])
        self.assertIn('ESUNHOT26Q489', hotel['terms_raw'])
        self.assertNotIn('ESUSIM100', hotel['terms_raw'])
        self.assertIn('ESUSIM100', esim['terms_raw'])
        self.assertNotIn('ESUNHOT26Q489', esim['terms_raw'])
        self.assertIn('適用卡別：玉山公務人員國民旅遊卡', esim['terms_raw'])
        self.assertTrue(all(r['max_reward_percent'] is None for r in [hotel, esim]))

    def test_bonus_coupons_keep_prerequisite_and_second_purchase(self):
        bonus = next(r for r in self.travel_rows if r['title']=='Klook｜優惠二：全站商品單筆滿2,000元享95折')
        self.assertIn('須先完成本頁優惠一交易', bonus['summary'])
        self.assertIn('單筆滿3,000元享94折', bonus['terms_raw'])
        self.assertIn('單筆滿2,000元享95折', bonus['terms_raw'])
        wed = next(r for r in self.travel_rows if r['title']=='Klook｜【結帳完成加碼贈】')
        self.assertIn('須先於週三完成滿4,000元折333元交易', wed['summary'])
        self.assertIn('下週二23:59', wed['terms_raw'])
        self.assertFalse(wed['registration_windows'])

    def test_monthly_coupon_dates_do_not_replace_campaign_dates(self):
        row = next(r for r in self.travel_rows if '海外一日遊＆日韓滑雪' in r['title'])
        self.assertEqual((row['start_date'], row['end_date']), ('2026-10-01','2027-03-31'))
        self.assertIn('ESUNTU27903', row['terms_raw'])
        self.assertEqual(row['verification']['period_kind'], 'booking')
        self.assertFalse(row['registration_windows'])

    def test_official_headline_and_exclusion_conflicts_stay_visible(self):
        conflicts = [r for r in self.travel_rows if 'source_terms_conflict' in r['verification']['issues']]
        self.assertEqual(len(conflicts), 4)
        kk = next(r for r in conflicts if r['title'].startswith('KKday'))
        self.assertIn('1,600', kk['terms_raw'])
        self.assertIn('1,400', kk['terms_raw'])
        self.assertIn('標題適用範圍未釐清', kk['summary'])
        self.assertTrue(all(r['needs_review'] for r in conflicts))

    def test_eztravel_departure_is_not_booking_deadline(self):
        row = next(r for r in self.travel_rows if r['title']=='易遊網｜MSC郵輪 折1,000元')
        self.assertEqual(row['end_date'], '2026-12-31')
        self.assertIn('2027/12/31', row['summary'])
        self.assertIn('每房', row['summary'])
        self.assertIn('APP', row['summary'])
        self.assertEqual(row['verification']['spend_period'], 'not_applicable')

    def test_eztravel_high_speed_coupon_limit_is_not_assumed_from_group_travel(self):
        row=next(r for r in self.travel_rows if r['title']=='易遊網｜團旅、高鐵假期 最高折1,200元')
        self.assertIn('source_terms_conflict',row['verification']['issues'])
        self.assertIn('高鐵假期使用次數主文寫一次',row['summary'])
        self.assertIn('注意事項另列例外',row['summary'])

    def test_dining_dates_do_not_use_richart_ad_dates(self):
        expected = {'taishin-593c555f64d0':('2025-12-01','2027-12-31'),'taishin-60c9f7e4ebf3':('2026-03-20','2026-12-31')}
        for r in self.dining_rows:
            self.assertEqual(r['verification']['spend_period'], 'supported')
            self.assertNotIn('Richart', r['title'])
            self.assertNotIn('好饗刷', r['terms_raw'])
            self.assertNotIn('Pay著刷', r['terms_raw'])
            self.assertIsNone(r['max_reward_percent'])
            self.assertIsNone(r['max_reward_amount_twd'])
            if r['id'] in expected:self.assertEqual((r['start_date'],r['end_date']), expected[r['id']])
        saboten = next(r for r in self.dining_rows if '勝博殿' in r['title'])
        self.assertIn('國定假日', saboten['summary'])
        self.assertIn('Express', saboten['summary'])
        self.assertIn('10%服務費', saboten['summary'])

    def test_foodomo_and_gift_prices_are_not_cash_back(self):
        f = next(r for r in self.dining_rows if 'foodomo' in r['title'])
        self.assertIn('首購', f['summary'])
        self.assertIn('滿200元', f['summary'])
        self.assertIn('最多折100元', f['summary'])
        gifts = [r for r in self.dining_rows if r['verification']['benefit_kind']=='merchant_gift']
        self.assertEqual(len(gifts), 4)
        self.assertTrue(all(r['max_reward_amount_twd'] is None and '最低消費' in r['summary'] for r in gifts))

    def test_watsons_cash_cap_and_monthly_registration_are_local(self):
        row = next(r for r in self.drug_rows if r['title']=='屈臣氏｜銀行日刷卡金')
        self.assertEqual(row['max_reward_percent'], 10)
        self.assertEqual(row['max_reward_amount_twd'], 120)
        self.assertEqual(len(row['registration_windows']), 6)
        self.assertEqual(row['registration_windows'][-1]['start'], '2026-12-05T14:00:00+08:00')
        self.assertNotIn('PLDX', row['terms_raw'])
        self.assertNotIn('康是美', row['terms_raw'])

    def test_cosmed_voucher_and_online_coupons_are_not_cash_back(self):
        voucher = next(r for r in self.drug_rows if '週三滿額' in r['title'])
        self.assertEqual(voucher['verification']['benefit_kind'], 'voucher')
        self.assertIsNone(voucher['max_reward_amount_twd'])
        self.assertIn('大於100元', voucher['summary'])
        self.assertFalse(voucher['registration_required'])
        online = [r for r in self.drug_rows if '網購折扣碼' in r['title']]
        self.assertEqual(len(online), 2)
        self.assertTrue(all(r['start_date']=='2026-10-01' and not r['registration_windows'] and r['max_reward_amount_twd'] is None for r in online))

    def test_general_catalog_rebuild_replays_all_dining_and_drugstore_scopes(self):
        import tempfile
        from card_promotions_monitor.documents import configure_capture
        from card_promotions_monitor.fetch import FetchResult
        from card_promotions_monitor.v2 import compile_catalog
        sources = {}
        for s in self.dining + self.drugstore:
            sources.setdefault(s['base']['source_url'], s)
        with tempfile.TemporaryDirectory() as directory:
            configure_capture(Path(directory))
            try:
                bases = []
                for url, source in sources.items():
                    FetchResult(url, url, 200, source['source_html'], 'text/html', source['receipt']['content_hash'])
                    base = deepcopy(source['base'])
                    base.pop('source_extraction', None)
                    base['terms_raw'] = 'legacy mixed listing with unrelated card rights'
                    bases.append(base)
                duplicate=deepcopy(bases[-1]);duplicate['id']='duplicate-listing'
                health=[{'id':b, 'status':'complete'} for b in ['taishin','ubot']]
                rows = compile_catalog([*bases,duplicate], health)
                self.assertEqual(len(rows), 12)
                for row in rows:
                    validate_offer(row)
                    self.assertEqual(row['source_extraction']['plan_id'], 'reviewed_html_scopes_v1')
                    self.assertEqual(row['verification']['spend_period'], 'supported')
                    self.assertNotEqual(row.get('parent_activity_id'),'duplicate-listing')
                again=compile_catalog(rows,health)
                self.assertEqual([(r['id'],r['parent_activity_id'],r['start_date'],r['end_date'],r['registration_windows']) for r in rows],[(r['id'],r['parent_activity_id'],r['start_date'],r['end_date'],r['registration_windows']) for r in again])
            finally:
                configure_capture(None)

    def test_reviewed_html_rejects_changed_document_and_fabricated_segment(self):
        from card_promotions_monitor.reviewed_html import native_offers as reviewed
        plans = json.loads((Path(__file__).parents[1]/'config/source_html_plans.json').read_text())
        source = self.dining[0];base = source['base'];plan = deepcopy(plans[base['source_url']])
        with self.assertRaisesRegex(ValueError, 'document changed'):
            reviewed(base, source['source_html']+'changed', source['receipt'], plan)
        plan['offers'][0]['segments']=['fabricated offer conditions']
        with self.assertRaisesRegex(ValueError, 'scope absent'):
            reviewed(base, source['source_html'], source['receipt'], plan)

    def test_coupon_source_change_fails_closed(self):
        s = self.travel[0]
        plan = deepcopy(s['plan']);plan['offers'][0]['text_hash']='f'*64
        with self.assertRaisesRegex(ValueError,'component changed'):
            native_offers(s['base'],s['html'],s['receipt'],plan)

if __name__=='__main__':unittest.main()
