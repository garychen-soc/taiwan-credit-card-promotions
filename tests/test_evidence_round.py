import gzip,json,unittest
from pathlib import Path
from copy import deepcopy
from card_promotions_monitor.documents import configure_capture
from card_promotions_monitor.source_scope import campaign_body
from card_promotions_monitor.v2 import compile_catalog,compile_offer,validate_offer
from test_v2 import offer

class EvidenceRoundTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  configure_capture(None)
  cls.inputs=json.loads(gzip.decompress((Path(__file__).parent/'fixtures/v2/evidence-round.json.gz').read_bytes()))
  cls.rows=compile_catalog(deepcopy(cls.inputs),[{'id':b,'status':'complete'} for b in ['ctbc','kgi','esun','tcbbank']])
 def test_ctbc_modal_has_own_terms_and_listing_date(self):
  rows=[r for r in self.rows if r['bank_id']=='ctbc']
  self.assertEqual(len(rows),68)
  self.assertTrue(all(r['source_extraction']['selection']=='card_and_own_modal' for r in rows))
  self.assertTrue(all(len(r['terms_raw'])>100 for r in rows))
  self.assertTrue(any('分期交易恕不回饋' in r['terms_raw'] for r in rows))
 def test_fragment_selection_never_uses_other_modal(self):
  html='<div id="lightbox_a">甲享5%回饋</div><div id="lightbox_b">乙享50%回饋</div>'
  p=campaign_body(html,'ctbc','https://www.ctbcbank.com/page#lightbox_a')
  self.assertEqual(p.text,'甲享5%回饋')
  self.assertIsNone(campaign_body(html,'ctbc','https://www.ctbcbank.com/page#missing'))
 def test_kgi_tiers_have_independent_registration_and_exclusions(self):
  rows=[r for r in self.rows if r['bank_id']=='kgi']
  self.assertGreaterEqual(len(rows),14)
  for r in rows:
   self.assertEqual(len(r['registration_windows']),1)
   self.assertEqual(r['registration_windows'][0]['verification'],'supported')
   self.assertIn('第三方支付',r['terms_raw'])
   self.assertNotIn('registration_scope_unresolved',r['verification']['issues'])
 def test_shared_deadline_waves_are_explicitly_reviewed(self):
  for id in ['esun-920f7e183ffc','esun-b64ae0c1853f','esun-2c908c905b8f']:
   r=next(r for r in self.rows if r['id']==id)
   self.assertEqual(sum(w['verification']=='supported' for w in r['registration_windows']),3)
   self.assertNotIn('registration_scope_unresolved',r['verification']['issues'])
 def test_changed_review_document_fails_closed(self):
  row=deepcopy(next(r for r in self.inputs if r['bank_id']=='kgi'));row['terms_raw']+='\n條款變更'
  with self.assertRaises(ValueError):compile_catalog([row],[{'id':'kgi','status':'complete'}])
 def test_api_images_do_not_turn_new_card_period_into_spending(self):
  rows=[r for r in self.rows if r['source_extraction'].get('method')=='api_image_ocr']
  self.assertEqual(len(rows),12)
  for r in rows:validate_offer(r)
  new=next(r for r in rows if r['id']=='tcbbank-db0757d417da')
  self.assertEqual(new['verification']['period_kind'],'application')
  self.assertEqual(new['verification']['spend_period'],'not_applicable')
  self.assertEqual(next(r for r in rows if r['id']=='tcbbank-1dd06dd82f55')['verification']['period_kind'],'posting')
  self.assertEqual(new['max_reward_amount_twd'],300)
  self.assertEqual((new['start_date'],new['end_date']),('2026-09-01','2026-11-30'))
 def test_quota_review_cannot_unlock_unquoted_scope(self):
  row=offer(terms_raw='活動期間：2026/11/1~2026/11/30\n登錄期間：2026/11/12 15:00~2026/11/30 23:59\n登錄期間：2026/11/27 15:00~2026/11/30 23:59\n消費享5%回饋',source_extraction={'review':{'overlap_kind':'same_offer_quota_waves','registration_excerpts':['不存在的條款']}})
  with self.assertRaises(ValueError):compile_offer(row)

 def test_unproven_guessed_windows_do_not_quarantine_valid_local_times(self):
  a=json.loads(gzip.decompress((Path(__file__).parent/'fixtures/v2/ikea-registration.json.gz').read_bytes()))
  a=compile_offer(a)
  self.assertNotIn('registration_scope_unresolved',a['verification']['issues'])
  self.assertEqual([w['start'] for w in a['registration_windows'] if w['verification']=='supported'],['2026-11-20T10:00:00+08:00','2026-12-20T10:00:00+08:00'])
