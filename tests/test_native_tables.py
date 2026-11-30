import gzip,json,unittest,re
from copy import deepcopy
from pathlib import Path
from card_promotions_monitor.firstbank_terms import native_offers
from card_promotions_monitor.native_tables import table_grid
from card_promotions_monitor.v2 import compile_offer,validate_offer
from card_promotions_monitor.extractors import _registration_windows,_parse_period

class NativeRegistrationTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.sources=json.loads(gzip.decompress((Path(__file__).parent/'fixtures/v2/registration-tables.json.gz').read_bytes()));cls.inputs=[row for s in cls.sources for row in native_offers(s['base'],s['html'],s['receipt'],s['plan'])];cls.rows=[compile_offer(row) for row in cls.inputs];cls.byid={row['id']:row for row in cls.rows}
 def test_thirteen_actual_rows_are_independent_verified_offers(self):
  self.assertEqual(len(self.rows),13)
  for row in self.rows:
   validate_offer(row);self.assertEqual(row['verification']['spend_period'],'supported');self.assertEqual(len(row['registration_windows']),1);self.assertEqual(row['registration_windows'][0]['verification'],'supported');self.assertEqual(row['verification']['issues'],[])
 def test_coupang_rate_threshold_cap_and_registration_never_mix(self):
  for id,rate,cap,start in [('first-4c9a1098e945',10,500,'2026-11-16T15:00:00+08:00'),('first-4a2149e7ecfe',2,1500,'2026-11-16T15:00:00+08:00'),('first-c462b8c26fa2',13,6666,'2026-11-25T16:00:00+08:00')]:
   row=self.byid[id];self.assertEqual(row['max_reward_percent'],rate);self.assertEqual(row['max_reward_amount_twd'],cap);self.assertEqual(row['registration_windows'][0]['start'],start)
 def test_momo_quota_is_not_cash_cap(self):
  row=self.byid['first-e8243258bcf0'];self.assertIn('1,500',row['terms_raw']);self.assertEqual(row['max_reward_amount_twd'],500);self.assertEqual(row['registration_windows'][0]['start'],'2026-11-16T16:00:00+08:00')
  row=self.byid['first-e74b77d613c3'];self.assertEqual(row['max_reward_percent'],11);self.assertEqual(row['max_reward_amount_twd'],8888)
 def test_shopee_25_percent_is_one_day_not_the_full_campaign(self):
  row=self.byid['first-2054620589ff'];self.assertEqual((row['start_date'],row['end_date']),('2026-11-11','2026-11-11'));self.assertEqual(row['max_reward_amount_twd'],2500);self.assertIn('當日下單',row['title']);self.assertEqual(row['registration_windows'][0]['start'],'2026-11-25T15:00:00+08:00')
 def test_rowspan_carries_only_the_original_period_cell(self):
  row=self.byid['first-4a2149e7ecfe'];grid=row['source_extraction']['grid'];self.assertEqual(grid[2][0]['origin'],[1,0]);self.assertEqual(grid[2][6]['origin'],[2,6]);self.assertEqual(grid[2][4]['text'],'1,500')
 def test_no_closing_time_is_invented(self):
  self.assertTrue(all(row['registration_windows'][0]['end'] is None for row in self.rows))
 def test_original_exclusions_remain_visible(self):
  for row in self.rows:self.assertIn('公司卡',row['terms_raw']);self.assertIn('其餘各電子支付、第三方支付',row['source_extraction']['text']);self.assertIn('登錄',row['terms_raw'])
 def test_missing_official_year_does_not_fall_back_to_crawl_year(self):
  s=deepcopy(self.sources[0]);s['html']=re.sub(r'2026\.','',s['html'])
  with self.assertRaisesRegex(ValueError,'official year'):native_offers(s['base'],s['html'],s['receipt'],s['plan'])
 def test_changed_column_heading_fails_closed(self):
  s=deepcopy(self.sources[0]);s['html']=s['html'].replace('登錄日期','名額日期')
  with self.assertRaisesRegex(ValueError,'columns changed'):native_offers(s['base'],s['html'],s['receipt'],s['plan'])
 def test_invalid_table_spans_fail_closed(self):
  for html in ['<table><tr><td rowspan="2">a</td></tr></table>','<table><tr><td>a</td><td>b</td></tr><tr><td>c</td></tr></table>','<table><tr><td><table></table></td></tr></table>']:
   with self.assertRaises(ValueError):table_grid(html,'https://card.firstbank.com.tw/')
 def test_unbound_date_column_cannot_create_a_timed_reminder(self):
  self.assertFalse(_registration_windows('登錄日期\n11.16\n下午3點',2026))
  windows=_registration_windows('登錄日期\n11.16\n下午3點',2026,date_column=True);self.assertEqual([w.start for w in windows],['2026-11-16T15:00:00+08:00'])
 def test_single_date_without_native_column_does_not_become_a_spending_period(self):
  self.assertIsNone(_parse_period('11.11',2026));self.assertEqual(str(_parse_period('刷卡指定\n消費期間\n11.11 (限當日下單)',2026)[0]),'2026-11-11')
 def test_invalid_numeric_fields_fail_closed(self):
  source=deepcopy(self.sources[0]);source['html']=source['html'].replace('>10%</','>依公告%</')
  with self.assertRaisesRegex(ValueError,'numeric value'):native_offers(source['base'],source['html'],source['receipt'],source['plan'])

class AdditionalFirstScopeTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  data=json.loads(gzip.decompress((Path(__file__).parent/'fixtures/v2/registration-additional.json.gz').read_bytes()));s=data['px'];cls.rows=[compile_offer(row) for row in [*data['rows'],*native_offers(s['base'],s['html'],s['receipt'],s['plan'])]];cls.byid={r['id']:r for r in cls.rows}
 def test_four_px_mart_phase_channel_rows_have_distinct_conditions(self):
  rows=[r for r in self.rows if r['source_extraction'].get('method')=='native_table'];self.assertEqual(len(rows),4)
  for row in rows:
   validate_offer(row);self.assertEqual(row['verification']['spend_period'],'supported');self.assertFalse(row['registration_windows']);self.assertIsNone(row['max_reward_amount_twd']);self.assertFalse(row['high_return']);self.assertIn('限每週六、日',row['title'])
  self.assertEqual({(r['start_date'],r['end_date']) for r in rows},{('2026-10-30','2026-12-03'),('2026-12-04','2026-12-31')})
 def test_points_conversion_never_becomes_780_or_360_cash(self):
  for row in self.rows:
   if row['source_extraction'].get('method')!='native_table':continue
   self.assertIsNone(row['max_reward_amount_twd']);self.assertTrue(all(rule['unit']=='points' for rule in row['offer_v2']['reward_rules']))
   self.assertIn('官方載明等值'+('78元' if row['start_date']=='2026-10-30' else '36元'),row['summary'])
 def test_department_tab_is_bound_to_the_right_mall_and_card(self):
  row=self.byid['first-c39ae826314f'];self.assertEqual((row['start_date'],row['end_date']),('2026-11-05','2026-11-29'));self.assertNotIn('LaLaport',row['terms_raw']);self.assertNotIn('MITSUI',row['terms_raw']);self.assertIn('義享天地聯名卡',row['title']);self.assertFalse(row['offer_v2']['reward_rules']);self.assertFalse(row['registration_required'])
 def test_weekend_campaign_phases_keep_restriction_in_title_and_summary(self):
  for id,start,end in [('first-34b9f4fbbf18','2026-10-30','2026-11-19'),('first-d66ce03ab0dd','2026-11-20','2026-12-03')]:
   row=self.byid[id];self.assertEqual((row['start_date'],row['end_date']),(start,end));self.assertEqual(row['max_reward_amount_twd'],500);self.assertIn('限每週六、日',row['title']);self.assertIn('限每週六、日',row['summary']);self.assertIn('registration_time_unknown',row['verification']['issues'])
 def test_installment_member_login_is_not_a_campaign_registration(self):
  row=self.byid['first-22b9c0873d78'];self.assertEqual(row['verification']['period_kind'],'application');self.assertFalse(row['registration_windows']);self.assertFalse(row['registration_required']);self.assertIn('首期利息入帳',row['summary'])

class TuitionPeriodTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  data=json.loads(gzip.decompress((Path(__file__).parent/'fixtures/v2/tuition-periods.json.gz').read_bytes()));cls.rows={r['id']:compile_offer(r) for r in data}
 def test_only_two_actual_schemes_exist(self):
  self.assertEqual(set(self.rows),{'first-f2e14ca72fb4','first-611c320c5bb7'})
 def test_domestic_period_does_not_claim_late_registration_is_allowed(self):
  row=self.rows['first-f2e14ca72fb4'];self.assertEqual((row['start_date'],row['end_date']),('2026-07-01','2026-09-30'));self.assertFalse(row['registration_windows']);self.assertIn('能否補登',row['summary']);self.assertIn('registration_time_unknown',row['verification']['issues'])
 def test_foreign_registration_is_date_only_and_not_retroactive(self):
  row=self.rows['first-611c320c5bb7'];self.assertEqual((row['start_date'],row['end_date']),('2026-01-01','2026-12-31'));self.assertEqual(len(row['registration_windows']),1);w=row['registration_windows'][0];self.assertEqual(w['precision'],'date');self.assertEqual((w['start'],w['end']),('2026-01-01','2026-12-31'));self.assertIn('不回溯',row['summary'])
 def test_table_year_is_official_context_and_cannot_be_forged(self):
  sources=json.loads(gzip.decompress((Path(__file__).parent/'fixtures/v2/registration-tables.json.gz').read_bytes()));s=deepcopy(sources[0]);s['base']['start_date']='2030-01-01';row=compile_offer(native_offers(s['base'],s['html'],s['receipt'],s['plan'])[0]);self.assertTrue(row['start_date'].startswith('2026-'));row['source_extraction']['year']=2030
  with self.assertRaisesRegex(ValueError,'official context'):validate_offer(row)
 def test_parent_teaser_is_not_restored_after_two_explicit_replacements(self):
  from card_promotions_monitor.v2 import restore_pending_offers
  from card_promotions_monitor.documents import configure_capture
  from datetime import datetime,timezone
  configure_capture(None)
  rows=deepcopy(list(self.rows.values()));parent=rows[0]['parent_activity_id'];old={'id':parent,'title':'學費滿額贈','source_url':rows[0]['source_url'],'registration_windows':[{'start':'2026-01-01','end':'2026-12-31'}]}
  restore_pending_offers(rows,{'activities':[old]},datetime(2026,11,15,tzinfo=timezone.utc));self.assertEqual(len(rows),2);self.assertNotIn(parent,{r['id'] for r in rows})
