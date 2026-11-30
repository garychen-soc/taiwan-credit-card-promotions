import unittest
from datetime import date
from copy import deepcopy

from card_promotions_monitor.source_scope import campaign_body
from card_promotions_monitor.extractors import _parse_period
from card_promotions_monitor.v2 import compile_offer, expand_offers, validate_offer, registration_relevant
from card_promotions_monitor.cli import _is_current_activity, _lifecycle_for
from card_promotions_monitor.calendar_feed import build_registration_feed
from test_v2 import offer


class ReviewRoundTests(unittest.TestCase):
    def test_campaign_container_excludes_nav_and_preserves_exact_source(self):
        html = '<nav>最高享99%回饋</nav><div id="main-content"><h2>活動優惠</h2><p>活動期間：2026/11/1~2026/11/30</p><p>享5%刷卡金回饋</p></div><footer>最高享88%回饋</footer>'
        body = campaign_body(html, 'esun', 'https://www.esunbank.com/offer')
        item = compile_offer(offer(terms_raw=body.text))
        self.assertEqual(item['max_reward_percent'], 5)
        self.assertNotIn('99%', item['terms_raw'])
        self.assertIsNone(campaign_body('<div id="main-content">甲</div><div id="main-content">乙</div>', 'esun', 'https://www.esunbank.com'))

    def test_preamble_period_follows_child_but_not_another_child(self):
        root = offer(title='購物活動', terms_raw='活動期間：2026/10/1~2026/12/31\n【活動一】首綁滿額禮\n消費滿200元享50元刷卡金\n【活動二】週末加碼\n享5%回饋', source_headings=[])
        rows = [compile_offer(x) for x in expand_offers(root)]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(x['verification']['spend_period']=='supported' for x in rows))
        self.assertEqual(rows[0]['max_reward_amount_twd'], 50)
        root['terms_raw'] += '\n活動期間：2026/11/1~2026/11/30'
        changed = [compile_offer(x) for x in expand_offers(root)]
        self.assertEqual(changed[1]['start_date'], '2026-11-01')

    def test_different_headings_with_same_ordinal_never_merge(self):
        root = offer(terms_raw='【活動１：111 P幣】\n活動期間：2026/11/10~2026/11/11\n消費享111點回饋\n【活動１：累積1500點】\n活動期間：2026/11/1~2026/11/30\n享1,500點回饋')
        rows = [compile_offer(x) for x in expand_offers(root)]
        self.assertEqual(len(rows), 2)
        self.assertEqual({x['end_date'] for x in rows}, {'2026-11-11','2026-11-30'})

    def test_other_offer_notes_do_not_require_this_child_to_register(self):
        item = compile_offer(offer(title='商店｜活動二：卡片權益', terms_raw='【活動二：卡片權益】\n活動期間：2026/1/1~2026/12/31\n享3%點數回饋\n參加活動一之持卡人須於2026/11/27 16:00至2026/11/30 23:59完成活動登錄。'))
        self.assertFalse(item['registration_required'])
        self.assertEqual(item['registration_windows'], [])
        self.assertNotIn('registration_time_unknown', item['verification']['issues'])

    def test_supported_typographic_dates_and_date_roles(self):
        cases = [
            ('活動期間：自115年1月1日起至 115 年12月31日止', '2026-01-01', '2026-12-31'),
            ('活動期間：2026/11/2 (一) ~ 2026/11/29 (日)', '2026-11-02','2026-11-29'),
            ('活動期間：適用2026/7/1-2027/12/31之消費', '2026-07-01','2027-12-31'),
            ('活動期間：2026.1.1.~2026.12.31', '2026-01-01','2026-12-31'),
            ('消費期間：2026/1~2026/12', '2026-01-01','2026-12-31'),
        ]
        for text,start,end in cases:
            with self.subTest(text=text):
                item=compile_offer(offer(terms_raw=text+'\n消費享5%現金回饋'))
                self.assertEqual((item['start_date'],item['end_date']), (start,end))
                self.assertEqual(item['verification']['spend_period'],'supported')
                validate_offer(item)
        booking=compile_offer(offer(terms_raw='訂房期間：2026/4/1 – 2026/5/15\n入住期間：2026/4/1 – 2026/6/29\n訂房享9折優惠'))
        self.assertEqual(booking['verification']['period_kind'],'booking')
        self.assertEqual(booking['verification']['spend_period'],'not_applicable')
        self.assertEqual(booking['end_date'],'2026-05-15')
        self.assertIsNone(_parse_period('2026/13~2026/14',2026))

    def test_relative_start_never_becomes_a_capture_date(self):
        item=compile_offer(offer(terms_raw='活動期間：即日起~2026/12/31\n消費享5%回饋'))
        self.assertEqual(item['verification']['spend_period'],'unknown')
        self.assertEqual(item['verification']['spend_period_reason'],'relative_dates')
        self.assertEqual(_lifecycle_for(item,date(2027,1,1)),'unknown')
        self.assertTrue(_is_current_activity(item,date(2027,1,1)))
        self.assertFalse(registration_relevant(item,date(2026,11,15)))

    def test_related_offers_and_cross_promotions_cannot_supply_reward(self):
        raw='優惠內容\n活動期間：2026/10/1~2026/12/31\n消費享10%現金回饋\n注意事項\n每月第一個銀行營業日10:30開放登錄\n你可能有興趣\n活動期間：2026/10/1~2026/12/31\n旅遊最高享5,000元刷卡金'
        item=compile_offer(offer(terms_raw=raw))
        self.assertEqual(item['max_reward_percent'],10)
        self.assertIsNone(item['max_reward_amount_twd'])
        other=compile_offer(offer(terms_raw='活動期間：2026/1/1~2026/12/31\n可樂旅遊Club Med享95折優惠！\n★同場加碼★\nFUN旅遊滿額最高回饋8,500元!'))
        self.assertIsNone(other['max_reward_amount_twd'])
        self.assertFalse(other['registration_required'])

    def test_activity_period_sentence_is_not_discarded_as_a_date_heading(self):
        item=compile_offer(offer(terms_raw='活動期間：自115年1月1日起至115年12月31日止。\n活動期間使用台灣Pay綁定華南信用卡進行掃碼一般消費可享1.5%現金回饋，每戶每月回饋上限新台幣100元。'))
        self.assertEqual(item['max_reward_percent'],1.5)
        self.assertEqual(item['max_reward_amount_twd'],100)

    def test_service_registration_is_not_a_promotion_action(self):
        item=compile_offer(offer(title='Visa Account Updater服務說明',terms_raw='Visa Account Updater服務說明\n若不同意本服務，請至下方登錄設定完成登錄，生效日依官方說明。'))
        self.assertEqual(item['verification']['spend_period'],'not_applicable')
        self.assertEqual(item['verification']['period_kind'],'service')
        self.assertFalse(item['registration_required'])
        self.assertFalse(item['high_return'])
        self.assertEqual(item['registration_windows'],[])

    def test_weekly_opening_uses_confirmed_bounds_and_stays_with_its_offer(self):
        item=compile_offer(offer(terms_raw='活動期間：2026/10/1~2026/12/31\n每週二 00:00開放 不限國別國外實體店享LINE POINTS 5%，限信用卡且限量需登錄(每週二開放3,000名)。'))
        windows=item['registration_windows']
        self.assertEqual(len(windows),13)
        self.assertEqual(windows[0]['start'],'2026-10-06T00:00:00+08:00')
        self.assertEqual(windows[-1]['start'],'2026-12-29T00:00:00+08:00')
        validate_offer(item)

    def test_unknown_recurrence_bounds_and_overlaps_disable_reminders(self):
        unknown=compile_offer(offer(start_date='2026-11-01',end_date='2026-11-30',terms_raw='即日起活動，每月5日上午10:00開放登錄，消費享5%回饋。'))
        self.assertTrue(unknown['registration_windows'])
        self.assertTrue(all(w['verification']=='needs_review' for w in unknown['registration_windows']))
        self.assertIn('registration_recurrence_bounds_unknown',unknown['verification']['issues'])
        overlapping=compile_offer(offer(terms_raw='活動期間：2026/11/1~2026/11/30\n登錄期間：2026/11/12 15:00~2026/11/30 23:59\n登錄期間：2026/11/27 15:00~2026/11/30 23:59\n消費享5%回饋'))
        self.assertIn('registration_scope_unresolved',overlapping['verification']['issues'])
        feed=build_registration_feed({'generated_at':'2026-11-14T12:00:00+08:00','activities':[unknown,overlapping]})
        self.assertNotIn('BEGIN:VEVENT',feed)

    def test_backwards_official_interval_cannot_be_salvaged_as_an_opening(self):
        item=compile_offer(offer(terms_raw='活動期間：2026/9/1~2026/12/31\n須於2026/10/29 16:00~10/31 23:59 或2026/12/29 16:00~11/30 23:59完成活動登錄始符合資格。消費享4%回饋。'))
        self.assertIn('registration_interval_conflict',item['verification']['issues'])
        self.assertFalse(any(w['start'].startswith('2026-12-29') for w in item['registration_windows']))

    def test_tiny_listing_text_does_not_unlock_title_only_reward(self):
        item=compile_offer(offer(terms_raw='最高10%現金回饋\n優惠訊息'))
        self.assertIn('incomplete_terms_text',item['verification']['issues'])
        self.assertIsNone(item['max_reward_percent'])

    def test_scoped_destination_proof_keeps_full_document_hash(self):
        item=compile_offer(offer(bank_id='ubot', terms_raw='活動期間：2026/11/1~2026/11/30\n活動登錄網頁：https://www.taodining.com.tw/26japan/，每月1日15:00起開放登錄。\n★同場加碼★\n其他活動享10%回饋'))
        validate_offer(item)
        self.assertEqual(item['registration_url'],'https://www.taodining.com.tw/26japan/')

    def test_old_tier_table_cannot_bypass_scoped_reward_evidence(self):
        item=compile_offer(offer(reward_tiers=[{'spend_amount_twd':1000,'reward_amount_twd':99999}],terms_raw='活動期間：2026/11/1~2026/11/30\n消費享5%回饋'))
        self.assertEqual(item['reward_tiers'],[])
        self.assertIn('reward_tier_unverified',item['verification']['issues'])

    def test_full_parent_terms_remain_available_without_polluting_child_claims(self):
        raw='活動期間：2026/11/1~2026/11/30\n【活動一】優惠甲\n消費享5%回饋\n【活動二】優惠乙\n消費享10%回饋\n注意事項\n商務卡不適用。'
        row=compile_offer(expand_offers(offer(terms_raw=raw))[0])
        self.assertEqual(row['source_extraction']['text'],raw)
        self.assertEqual(row['max_reward_percent'],5)
        self.assertNotIn('10%',row['summary'])
        self.assertIn('商務卡不適用',row['source_extraction']['text'])


if __name__=='__main__':
    unittest.main()
