import gzip,json,unittest
from copy import deepcopy
from pathlib import Path
from card_promotions_monitor.reviewed_html import native_offers
from card_promotions_monitor.v2 import compile_offer,validate_offer,registration_relevant
from datetime import date

class LinePayScopeTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.source=json.loads(gzip.decompress((Path(__file__).parent/'fixtures/v2/linepay-scopes.json.gz').read_bytes()));s=cls.source;cls.rows=[compile_offer(r) for r in native_offers(s['base'],s['html'],s['receipt'],s['plan'],references=s['references'])]
 def test_all_six_scopes_have_their_own_confirmed_period(self):
  self.assertEqual(len(self.rows),6)
  for i,r in enumerate(self.rows):
   validate_offer(r);self.assertEqual((r['start_date'],r['end_date']),('2026-10-01','2026-11-15') if i<5 else ('2026-07-01','2027-12-31'));self.assertEqual(r['verification']['spend_period'],'supported');self.assertFalse(r['registration_required']);self.assertFalse(r['registration_windows'])
 def test_fully_exhausted_channels_do_not_receive_registration_reminders(self):
  for r in self.rows[:3]:
   self.assertEqual(r['official_status'],'ended_by_official');self.assertIn('10、11月回饋已額滿',r['title']);self.assertFalse(registration_relevant(r,date(2026,11,15)));self.assertIn('【10月、11月活動已額滿，感謝支持】',r['terms_raw'])
 def test_provider_november_evidence_resolves_korea_without_borrowing_other_channels(self):
  for r in self.rows[3:5]:
   self.assertEqual(r['official_status'],'ended_by_official');self.assertFalse(r['verification']['issues']);self.assertIn('十一月份活動',r['source_extraction']['status_reference']['quote']);self.assertNotIn('【10月、11月活動已額滿',r['terms_raw'])
 def test_no_point_caps_or_total_budget_becomes_cash(self):
  for r in self.rows:
   self.assertIsNone(r['max_reward_amount_twd']);self.assertIsNone(r['max_reward_percent']);self.assertFalse(r['offer_v2']['reward_rules'])
  self.assertIn('每帳號每月限得20點',self.rows[1]['terms_raw']);self.assertIn('每週六至日',self.rows[1]['summary']);self.assertIn('滿200元',self.rows[1]['summary'])
 def test_card_rights_do_not_inherit_campaign_closure_or_point_program(self):
  r=self.rows[5];self.assertEqual(r['official_status'],'published');self.assertIn('card_rights_terms_incomplete',r['verification']['issues']);self.assertIn('不是LINE POINTS',r['summary']);self.assertIn('切換',r['summary']);self.assertNotIn('活動一、',r['terms_raw']);self.assertNotIn('10月活動已額滿',r['terms_raw'])
 def test_provider_evidence_cannot_use_a_fabricated_deadline(self):
  s=self.source;p=deepcopy(s['plan']);p['offers'][0]['status_reference']['quote']='虛構其他銀行截止公告'
  with self.assertRaisesRegex(ValueError,'reference changed'):native_offers(s['base'],s['html'],s['receipt'],p,references=s['references'])
 def test_closed_status_requires_exact_local_quote_and_document(self):
  s=self.source;p=deepcopy(s['plan']);p['offers'][0]['status_quote']='虛構額滿公告'
  p['offers'][0].pop('status_reference')
  with self.assertRaisesRegex(ValueError,'status lacks'):native_offers(s['base'],s['html'],s['receipt'],p,references=s['references'])

if __name__=='__main__':unittest.main()
