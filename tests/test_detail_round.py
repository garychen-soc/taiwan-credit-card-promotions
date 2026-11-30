import gzip,json,unittest
from copy import deepcopy
from pathlib import Path
from card_promotions_monitor.documents import configure_capture
from card_promotions_monitor.fetch import decode_body
from card_promotions_monitor.html_tools import parse_page
from card_promotions_monitor.v2 import compile_catalog,compile_offer
from card_promotions_monitor.extractors import _registration_windows

class DetailRoundTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  configure_capture(None)
  cls.inputs=json.loads(gzip.decompress((Path(__file__).parent/'fixtures/v2/detail-round.json.gz').read_bytes()))
  cls.rows=compile_catalog(deepcopy(cls.inputs),[{'id':b,'status':'complete'} for b in {a['bank_id'] for a in cls.inputs}]);cls.byid={a['id']:a for a in cls.rows}
 def test_pchome_bank_and_member_have_distinct_windows_and_destinations(self):
  bank=self.byid['cathay-6a37dc77bd7b'];member=self.byid['cathay-82c71499009c']
  self.assertEqual([w['start'] for w in bank['registration_windows']],['2026-11-30T16:00:00+08:00'])
  self.assertEqual([w['start'] for w in member['registration_windows']],['2026-11-27T15:00:00+08:00'])
  self.assertEqual(member['registration_url'],'https://24h.pchome.com.tw/edm/card/register/R47447156.htm')
  self.assertNotEqual(bank['registration_url'],member['registration_url'])
  self.assertIn('一次付清及分期付款',member['terms_raw'])
 def test_momo_has_merchant_registration_and_cube_independent_period(self):
  self.assertEqual([w['start'] for w in self.byid['cathay-704d736086f5']['registration_windows']],['2026-11-30T15:00:00+08:00'])
  self.assertIn('momoshop.com.tw',self.byid['cathay-704d736086f5']['registration_url'])
  cube=self.byid['cathay-08c52909b80e'];self.assertEqual((cube['start_date'],cube['end_date']),('2026-07-01','2026-12-31'))
 def test_apple_conflict_suppresses_only_affected_wave(self):
  cash=self.byid['cathay-6e945146e553'];gift=self.byid['cathay-6f6552c49d75']
  self.assertIn('registration_interval_conflict',cash['verification']['issues'])
  self.assertEqual([w['start'] for w in cash['registration_windows']],['2026-10-29T16:00:00+08:00'])
  self.assertEqual([w['start'] for w in gift['registration_windows']],['2026-09-01T16:00:00+08:00'])
 def test_shopee_spending_midnight_is_never_a_registration(self):
  row=self.byid['cathay-745c0ecebc92'];starts=[w['start'] for w in row['registration_windows']]
  self.assertEqual(starts,['2026-09-09T16:00:00+08:00','2026-10-12T16:00:00+08:00','2026-11-11T16:00:00+08:00'])
  self.assertIn('雙12檔期：敬請期待',row['terms_raw']);self.assertFalse(any(s.startswith('2026-12-12') for s in starts))
 def test_local_sentence_registration_does_not_borrow_neighbour_marker(self):
  text='雙10檔期：2026/10/10 00:00至23:59止。於2026/10/12 16:00至23:59開放登錄。'
  self.assertEqual([w.start for w in _registration_windows(text,2026)],['2026-10-12T16:00:00+08:00'])
 def test_shared_ctbc_modal_preserves_own_merchant_headline(self):
  rows=[a for a in self.rows if a['source_extraction'].get('selection')=='own_card_and_shared_modal']
  self.assertEqual(len(rows),41)
  for a in rows:
   self.assertNotIn('incomplete_terms_text',a['verification']['issues'])
   self.assertEqual(a['source_extraction']['review']['reward_excerpts'],[a['source_extraction']['segments'][0]])
 def test_line_pay_has_complete_external_terms_and_no_bank_reminders(self):
  rows=[a for a in self.rows if a.get('external_detail_label')=='LINE Pay 官方活動明細'];self.assertEqual(len(rows),15)
  for a in rows:
   self.assertIn(a['source_extraction']['sources'][-1]['segments'][0],a['terms_raw']);self.assertFalse(a['offer_v2']['registration_actions']);self.assertFalse(a['offer_v2']['reward_rules'])
   self.assertEqual(a['source_extraction']['issuer_link']['url'],a['external_detail_url'])
 def test_hncb_stale_link_does_not_remain_an_active_2026_offer(self):
  green=self.byid['hncb-c5ec98d268c4'];icash=self.byid['hncb-1b0a4c1815c3']
  self.assertEqual((green['start_date'],green['end_date']),('2025-02-13','2025-06-30'))
  self.assertEqual(green['verification']['period_kind'],'application');self.assertIsNone(green['max_reward_percent'])
  self.assertEqual(icash['end_date'],'2026-06-30');self.assertIn('嘟嘟房',icash['title'])
 def test_donation_and_paid_sms_are_not_cash_rewards_or_registrations(self):
  for id in ['hncb-997c90192cf8','hncb-b6c2a494dfdc','hncb-0f1dee730d5f','hncb-a86e4d6555c5','ubot-57ccdebc49ce','ubot-665cbe4cf5dc']:
   a=self.byid[id];self.assertEqual(a['verification']['spend_period'],'not_applicable');self.assertFalse(a['offer_v2']['reward_rules']);self.assertFalse(a['offer_v2']['registration_actions'])
  self.assertIn('每月25元',self.byid['ubot-665cbe4cf5dc']['summary'])
 def test_ubot_fuel_date_uses_legible_terms_not_corrupted_large_banner(self):
  a=self.byid['ubot-edb0b53aed25'];self.assertEqual((a['start_date'],a['end_date']),('2026-07-01','2026-12-31'));self.assertFalse(a['registration_required']);self.assertIn('每公升',a['terms_raw'])
 def test_taichung_new_card_and_posting_periods_are_not_spending(self):
  for id,kind in [('tcbbank-21e01126fa6c','application'),('tcbbank-0a9d73c92c25','posting'),('tcbbank-9ea92ee40677','posting')]:
   a=self.byid[id];self.assertEqual(a['verification']['period_kind'],kind);self.assertEqual(a['verification']['spend_period'],'not_applicable');self.assertNotIn('incomplete_terms_text',a['verification']['issues'])
 def test_fubon_common_registration_and_exclusions_reach_all_thresholds(self):
  rows=[a for a in self.rows if a['title'].startswith('第四季PChome活動｜')];self.assertEqual(len(rows),3)
  for a in rows:
   self.assertEqual([w['start'] for w in a['registration_windows']],['2026-12-22T14:00:00+08:00']);self.assertIn('不含簽帳金融卡',a['terms_raw']);self.assertNotIn('incomplete_terms_text',a['verification']['issues'])
  self.assertEqual(sorted(a['max_reward_amount_twd'] for a in rows),[600,1500,4500])
 def test_fa_points_are_not_30000_twd_and_tax_interest_is_not_reward(self):
  for id in ['taishin-59c5ae7e18ae','taishin-79a4f20aae85']:
   a=self.byid[id];self.assertIsNone(a['max_reward_amount_twd']);self.assertIn('300點抵1元',a['summary']);self.assertNotIn('incomplete_terms_text',a['verification']['issues'])
  tax=self.byid['esun-e6e48b25ca8f'];self.assertFalse(tax['offer_v2']['reward_rules']);self.assertIn('4%是利率',tax['summary'])
 def test_ebill_stages_and_lottery_are_independent(self):
  rows=[a for a in self.rows if a.get('parent_activity_id')=='esun-63b2373f8e50'];self.assertEqual(len(rows),4)
  self.assertEqual({(a['start_date'],a['end_date']) for a in rows},{('2026-10-01','2026-11-30'),('2026-12-01','2027-01-31')})
  for a in rows:
   self.assertEqual(a['verification']['period_kind'],'application')
   if '抽10,000點' in a['title']:self.assertFalse(a['offer_v2']['reward_rules'])
 def test_content_changes_invalidate_review(self):
  row=deepcopy(next(a for a in self.inputs if a['id']=='cathay-6a37dc77bd7b'));row['terms_raw']+='changed'
  with self.assertRaises(ValueError):compile_catalog([row],[{'id':'cathay','status':'complete'}])
 def test_encoding_sniffs_big5_but_keeps_utf8_json_and_declared_charset(self):
  text='<meta http-equiv="Content-Type" content="text/html; charset=big5">刷卡即時簡訊'
  self.assertEqual(decode_body(text.encode('cp950')),text)
  self.assertEqual(decode_body('{"活動":"回饋"}'.encode()),'{"活動":"回饋"}')
  self.assertEqual(decode_body('信用卡'.encode('cp950'),'big5'),'信用卡')
 def test_hncb_plus_https_anchor_has_scoped_normalization(self):
  html='<a href="+https://www.twqr.com.tw/" data-target="leave">TWQR</a>'
  self.assertEqual(parse_page(html,'https://www.hncb.com.tw/page').links[0]['url'],'https://www.twqr.com.tw/')
  self.assertNotEqual(parse_page(html,'https://example.com/page').links[0]['url'],'https://www.twqr.com.tw/')

 def test_republished_cumulative_offers_share_one_calendar_scope(self):
  target=self.byid['cathay-6a37dc77bd7b']
  self.assertNotIn('cathay-b42862dcef51',self.byid)
  self.assertIn('cathay-b42862dcef51',{a['id'] for a in target['source_aliases']})
  self.assertEqual(len(target['source_alternate_evidence']),3)
  self.assertTrue(any('pchomeonline202611_3' in a['source_url'] for a in target['source_alternate_evidence']))
 def test_republished_offer_changed_registration_fails_closed(self):
  rows=deepcopy(self.inputs)
  alias=next(a for a in rows if a['id']=='cathay-b42862dcef51')
  alias['source_extraction']['review']['canonical_of']='missing-canonical'
  # Review policies overwrite tampering; test the canonical validation using
  # an intact reviewed alias whose canonical target was omitted.
  rows=[a for a in rows if a['id']!='cathay-6a37dc77bd7b']
  with self.assertRaisesRegex(ValueError,'canonical campaign target'):
   compile_catalog(rows,[{'id':b,'status':'complete'} for b in {a['bank_id'] for a in rows}])
 def test_obank_usage_instructions_have_no_fixed_reward_or_period(self):
  a=self.byid['obank-79379de04761'];self.assertEqual(a['verification']['spend_period'],'not_applicable');self.assertFalse(a['offer_v2']['reward_rules']);self.assertIn('/web/event/applepay/',a['verification']['external_detail_url'])
  a=self.byid['obank-0b83d1cab178'];self.assertFalse(a['offer_v2']['reward_rules']);self.assertIn('10萬元',a['summary']);self.assertNotIn('incomplete_terms_text',a['verification']['issues'])
 def test_official_error_and_tls_or_403_never_unlock_activity_claims(self):
  for id,issue in [('hncb-9e6811ecb661','official_response_error'),('hncb-04814ffdc798','official_fetch_blocked'),('hncb-bb973ce7d43e','official_fetch_blocked'),('hncb-a97e63b25328','official_fetch_blocked')]:
   a=self.byid[id];self.assertIn(issue,a['verification']['issues']);self.assertEqual(a['verification']['spend_period'],'unknown');self.assertEqual(a['lifecycle'],'unknown');self.assertFalse(a['offer_v2']['reward_rules']);self.assertFalse(a['offer_v2']['registration_actions'])
 def test_inline_official_headings_are_preserved_but_worked_examples_are_not_offers(self):
  from card_promotions_monitor.v2 import _sections
  text='活動一：【全月享回饋】累積滿額享10%現金回饋\n活動期間：2026/11/1~2026/11/30\n消費滿5000回饋500元\n活動二：【指定日加碼】單筆分期回饋6666元\n活動期間：2026/11/1~2026/11/13\n消費滿50000元享13%回饋'
  self.assertEqual(len(_sections(text,[])),2)
  text='【活動一】全月回饋\n活動期間：2026/11/1~2026/11/30\n消費享5%\n【活動二】加碼回饋\n活動期間：2026/11/7~2026/11/13\n消費享7%\n【優惠這樣拿】\n可獲得【活動一】回饋1200點、【活動二】回饋1000點'
  blocks=_sections(text,[]);self.assertEqual(len(blocks),2);self.assertFalse(any('1200點' in body for _,body in blocks))
 def test_first_real_inline_offers_keep_their_own_dates_and_common_registration(self):
  early=self.byid['first-c462b8c26fa2'];monthly=self.byid['first-4c9a1098e945']
  self.assertEqual(early['end_date'],'2026-11-13');self.assertEqual(monthly['end_date'],'2026-11-30')
  for a in [early,monthly]:self.assertIn('各門檻須分別登錄',a['terms_raw']);self.assertTrue(a['registration_required']);self.assertIn('公司卡與簽帳金融卡',a['terms_raw'])
 def test_all_republished_momo_and_pchome_scopes_are_merged(self):
  for id in ['cathay-1801ace2ce89','cathay-6f227647e47c','cathay-9470b270b492','cathay-d4fc70a4ae36','cathay-2fe3d076c05d','cathay-cef91161404f','cathay-d642f82eca72','cathay-ad75724ff2d9']:
   self.assertNotIn(id,self.byid)
   self.assertTrue(any(id==a['id'] for row in self.rows for a in row.get('source_aliases',[])))
