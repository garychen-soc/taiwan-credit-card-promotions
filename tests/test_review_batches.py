import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location('review_batches', Path(__file__).resolve().parents[1] / 'scripts/review_batches.py')
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)


class ReviewBatchesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'src').mkdir()
        (self.root / 'config').mkdir()
        (self.root / 'src/logic.py').write_text('version = 1\n')
        (self.root / 'data/source_documents').mkdir(parents=True)
        body = '<html><body>活動期間另依各店公告，請先核對官方日期。</body></html>'
        self.h = m.sha(body.encode())
        doc = {'body': body, 'requested_url': 'https://bank.example/offer', 'status_code': 200}
        m.atomic(self.root / f'data/source_documents/{self.h}.json', doc)
        self.rows = [{'id': f'bank-{i:02}', 'bank_id': 'bank', 'title': f'offer {i}',
                      'source_url': doc['requested_url'], 'source_document': {
                          'content_hash': self.h, 'status_code': 200, 'requested_url': doc['requested_url']},
                      'terms_raw': '活動期間另依各店公告，請先核對官方日期。', 'needs_review': True,
                      'verification': {'issues': ['spend_period_unknown'], 'spend_period': 'unknown'}}
                     for i in range(23)]
        other = copy.deepcopy(self.rows[0]); other.update(id='other-1', bank_id='other')
        self.rows.append(other)
        self.candidate = self.root / 'candidate.json'
        m.atomic(self.candidate, {'generated_at': '2026-11-15T12:00:00+08:00', 'activities': self.rows})
        self.state = self.root / 'review/state.json'
        m.initialize(self.candidate, self.state, self.root)

    def result(self, id='bank-00'):
        return {'id': id, 'issue': 'spend_period_unknown', 'outcome': 'insufficient_evidence',
                'model': 'gpt-6.1-sol', 'effort': 'medium', 'reviewer': 'test',
                'scope': 'archived_official_snapshot', 'reason': '日期另依各店公告',
                'next_action': '取得店別日期再拆分', 'remaining_restrictions': ['保留日期未知'],
                'evidence': [{'document_sha256': self.h, 'quote': '活動期間另依各店公告', 'supports': '缺少統一日期'}]}

    def test_cap_group_and_resume(self):
        b = m.select_batch(self.state, 'bank', 'spend_period_unknown', root=self.root)
        self.assertEqual(b['size'], 20)
        self.assertEqual(m.select_batch(self.state, root=self.root), b)
        r = self.result()
        m.record(self.state, r, self.root)
        self.assertTrue(m.record(self.state, r, self.root)['already_recorded'])
        # Reopening from disk resumes only the remaining 19 IDs.
        self.assertNotIn(r['id'], m.select_batch(self.state, root=self.root)['remaining_ids'])
        for id in b['remaining_ids'][1:]:
            m.record(self.state, self.result(id), self.root)
        v = m.verify(self.state, self.root)
        self.assertEqual(v['states'], {'reviewed': 20, 'pending': 4})
        self.assertEqual(v['outcomes'], {'insufficient_evidence': 20})
        self.assertEqual(m.select_batch(self.state, root=self.root)['size'], 3)

    def test_limits_and_wrong_group(self):
        for size in [0, 21]:
            with self.assertRaisesRegex(ValueError, '1..20'):
                m.select_batch(self.state, limit=size, root=self.root)
        m.select_batch(self.state, 'bank', root=self.root)
        with self.assertRaisesRegex(ValueError, 'active batch'):
            m.select_batch(self.state, 'other', root=self.root)

    def test_unselected_and_fabricated_evidence(self):
        with self.assertRaisesRegex(ValueError, 'not selected'):
            m.record(self.state, self.result(), self.root)
        m.select_batch(self.state, 'bank', root=self.root)
        r = self.result(); r['evidence'][0]['quote'] = '虛構的官方完整活動日期範圍'
        with self.assertRaisesRegex(ValueError, 'quote absent'):
            m.record(self.state, r, self.root)
        self.assertEqual(m.select_batch(self.state, root=self.root)['reviewed'], 0)

    def test_stale_candidate_and_code(self):
        self.candidate.write_text(self.candidate.read_text() + '\n')
        with self.assertRaisesRegex(ValueError, 'candidate changed'):
            m.select_batch(self.state, root=self.root)
        m.atomic(self.candidate, {'generated_at': '2026-11-15T12:00:00+08:00', 'activities': self.rows})
        (self.root / 'src/logic.py').write_text('version = 2\n')
        with self.assertRaisesRegex(ValueError, 'implementation changed'):
            m.select_batch(self.state, root=self.root)

    def test_corrupt_source_and_batch(self):
        b = m.select_batch(self.state, 'bank', root=self.root)
        doc = self.root / f'data/source_documents/{self.h}.json'
        original = doc.read_bytes(); d = m.read(doc); d['body'] += ' changed'; m.atomic(doc, d)
        with self.assertRaisesRegex(ValueError, 'document corrupted'):
            m.record(self.state, self.result(), self.root)
        doc.write_bytes(original)
        m.atomic(m.batch_path(self.state, b['batch_id']), {})
        with self.assertRaisesRegex(ValueError, 'input corrupted'):
            m.record(self.state, self.result(), self.root)

    def test_no_overwrite_or_unrestricted_unknown(self):
        with self.assertRaisesRegex(ValueError, 'state already exists'):
            m.initialize(self.candidate, self.state, self.root)
        m.select_batch(self.state, 'bank', root=self.root)
        r = self.result(); r['remaining_restrictions'] = []
        with self.assertRaisesRegex(ValueError, 'retain restrictions'):
            m.record(self.state, r, self.root)
        r = self.result(); m.record(self.state, r, self.root)
        r['reason'] = 'changed'
        with self.assertRaisesRegex(ValueError, 'already recorded'):
            m.record(self.state, r, self.root)

    def test_missing_task_fails_coverage(self):
        state = m.read(self.state); state['tasks'].pop(); m.atomic(self.state, state)
        with self.assertRaisesRegex(ValueError, 'queue coverage'):
            m.verify(self.state, self.root)

    def test_no_public_or_candidate_mutation(self):
        before = self.candidate.read_bytes()
        m.select_batch(self.state, 'bank', root=self.root)
        m.record(self.state, self.result(), self.root)
        m.verify(self.state, self.root)
        self.assertEqual(self.candidate.read_bytes(), before)
        self.assertFalse((self.root / 'docs').exists())

    def test_new_round_same_offer_and_issue_requires_fresh_record(self):
        m.select_batch(self.state, 'bank', 'spend_period_unknown', limit=1, root=self.root)
        m.record(self.state, self.result(), self.root)
        old_state = self.state.read_bytes()
        old_input = m.batch_path(self.state, 'batch-0001').read_bytes()
        new_candidate = self.root / 'candidate-v2.json'
        rows = copy.deepcopy(self.rows)
        rows[0]['title'] = 'offer 0 with revised source binding'
        m.atomic(new_candidate, {'generated_at': '2026-11-16T00:00:00+08:00', 'activities': rows})
        new_state = self.root / 'new-round/state.json'
        m.initialize(new_candidate, new_state, self.root)
        batch = m.select_batch(new_state, 'bank', 'spend_period_unknown', limit=1, root=self.root)
        self.assertEqual(batch['remaining_ids'], ['bank-00'])
        self.assertEqual(batch['reviewed'], 0)
        task = next(t for t in m.read(new_state)['tasks'] if t['id'] == 'bank-00')
        self.assertIsNone(task.get('result'))
        self.assertIsNone(task.get('checks'))
        # An explicit new record is necessary even for the same ID and issue.
        result = self.result()
        result['reason'] = 'Rechecked this round independently; dates remain unresolved'
        self.assertFalse(m.record(new_state, result, self.root).get('already_recorded', False))
        self.assertEqual(m.verify(new_state, self.root)['states']['reviewed'], 1)
        self.assertEqual(self.state.read_bytes(), old_state)
        self.assertEqual(m.batch_path(self.state, 'batch-0001').read_bytes(), old_input)
        self.assertEqual(m.verify(self.state, self.root)['states']['reviewed'], 1)

    def test_registration_review_preserves_unresolved_results_after_completion(self):
        # Completing a mixed HTML review batch must retain the repair/evidence
        # backlog and must not silently approve offers or open the next group.
        rows = copy.deepcopy(self.rows[:9])
        for row in rows:
            row['verification']['issues'] = ['registration_time_unknown']
        m.atomic(self.candidate, {'generated_at': '2026-11-16T00:00:00+08:00', 'activities': rows})
        state = self.root / 'registration/state.json'
        m.initialize(self.candidate, state, self.root)
        candidate_before = self.candidate.read_bytes()
        batch = m.select_batch(state, 'bank', 'registration_time_unknown', root=self.root)
        results = []
        for i, id in enumerate(batch['remaining_ids']):
            result = self.result(id)
            result.update(issue='registration_time_unknown',
                          outcome='needs_fix' if i < 7 else 'insufficient_evidence',
                          remaining_restrictions=['精確登錄時刻未知，不得產生定時提醒'])
            results.append(result)
            m.record(state, result, self.root)
        state_before = state.read_bytes()
        self.assertTrue(m.record(state, results[-1], self.root)['already_recorded'])
        self.assertEqual(state.read_bytes(), state_before)
        verified = m.verify(state, self.root)
        # The independent unknown spending-period tasks must remain pending.
        self.assertEqual(verified['states'], {'reviewed': 9, 'pending': 9})
        self.assertEqual(verified['outcomes'], {'needs_fix': 7, 'insufficient_evidence': 2})
        self.assertEqual(len(verified['batches']), 1)
        self.assertEqual(verified['batches'][0]['status'], 'completed')
        self.assertEqual(self.candidate.read_bytes(), candidate_before)


class AemReviewBatchesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root/'src').mkdir(); (self.root/'config').mkdir()
        self.url = 'https://www.cathay-cube.com.tw/content/cub-aem-cs/zh-tw/cathaybk/personal/event/overview/credit-card/shopping/202611/test.html'
        self.api = self.url[:-5] + '.model.json'
        node = {'text': '<p>活動期間：2026/11/1~2026/11/30，限指定卡別。</p>', 'title': '活動期間'}
        model = {':items': {'root': {':items': {'responsivegrid': {':items': {'cub_main': {':items': {'period': node}}}}}}}}
        body = json.dumps(model, ensure_ascii=False); self.h = m.sha(body.encode())
        self.path = m.AEM_MAIN + [':items', 'period', 'text']
        self.doc = {'body': body, 'requested_url': self.api, 'url': self.api, 'content_hash': self.h,
                    'content_type': 'application/json', 'status_code': 200, 'fetched_at': '2026-11-15T10:00:00+00:00'}
        self.receipt = {k:v for k,v in self.doc.items() if k!='body'}
        self.archive = self.root/'data/source_documents'/f'{self.h}.json'; m.atomic(self.archive,self.doc)
        self.row = {'id':'cathay-test','bank_id':'cathay','title':'legacy offer','source_url':self.url,
                    'source_document':{}, 'terms_raw':'舊版沒有可追溯收據的條款摘要', 'needs_review':True,
                    'verification':{'issues':['spend_period_unknown'],'spend_period':'unknown'},
                    'review_sources':[{'kind':'cathay_aem_model','activity_url':self.url,
                                       'binding':'related_snapshot_not_original_provenance','document':self.receipt}]}
        self.result = {'id':self.row['id'],'issue':'spend_period_unknown','outcome':'needs_fix',
                       'model':'gpt-6.1-sol','effort':'medium','reviewer':'test','scope':'archived_official_snapshot',
                       'reason':'API有可分段的日期，候選缺綁定','next_action':'以原生元件重建並重新檢驗',
                       'remaining_restrictions':['不是舊條款的原始來源證明；不可核准發布'],
                       'evidence':[{'kind':'aem_html_field','document_sha256':self.h,'json_path':self.path,
                                    'quote':'活動期間：2026/11/1~2026/11/30','supports':'原生日期欄位可供修復'}]}

    def test_typed_api_record_resume_and_full_batch(self):
        candidate=self.root/'candidate.json'; state=self.root/'round/state.json'
        rows=[{**copy.deepcopy(self.row),'id':f'cathay-{i:02}'} for i in range(13)]
        m.atomic(candidate,{'generated_at':'2026-11-16T00:00:00+08:00','activities':rows})
        m.initialize(candidate,state,self.root); batch=m.select_batch(state,'cathay','spend_period_unknown',root=self.root)
        self.assertEqual(batch['size'],13)
        for i,row in enumerate(rows):
            result=copy.deepcopy(self.result);result['id']=row['id'];m.record(state,result,self.root)
            if i==0:
                self.assertEqual(len(m.select_batch(state,root=self.root)['remaining_ids']),12)
                self.assertTrue(m.record(state,result,self.root)['already_recorded'])
        verified=m.verify(state,self.root)
        self.assertEqual(verified['states'],{'reviewed':13})
        self.assertEqual(verified['outcomes'],{'needs_fix':13})
        checks=m.read(state)['tasks'][0]['checks']
        self.assertEqual(checks['source_kind'],'cathay_aem_model')
        self.assertEqual(checks['native_fields'][0]['json_path'],self.path)

    def test_wrong_activity_or_redirect_cannot_bind_api(self):
        for change in ['activity','redirect','scheme']:
            row=copy.deepcopy(self.row)
            if change=='activity':row['review_sources'][0]['activity_url']=self.url.replace('test.html','other.html')
            if change=='redirect':row['review_sources'][0]['document']['url']='https://other.example/model.json'
            if change=='scheme':row['source_url']=self.url.replace('https:','http:')
            with self.assertRaises(ValueError):m.validate_result(self.result,row,self.root)

    def test_quote_must_exist_in_selected_native_field(self):
        for path,quote in [(self.path[:-1]+['title'],'活動期間：2026/11/1~2026/11/30'),
                           (['title'],'活動期間：2026/11/1~2026/11/30'),
                           (self.path,'虛構的官方活動日期與條件')]:
            result=copy.deepcopy(self.result);result['evidence'][0].update(json_path=path,quote=quote)
            with self.assertRaises(ValueError):m.validate_result(result,self.row,self.root)

    def test_api_corruption_and_unsuccessful_receipt_fail(self):
        bad=copy.deepcopy(self.doc);bad['body']+='changed';m.atomic(self.archive,bad)
        with self.assertRaisesRegex(ValueError,'corrupted'):m.validate_result(self.result,self.row,self.root)
        m.atomic(self.archive,self.doc)
        row=copy.deepcopy(self.row);row['review_sources'][0]['document']['status_code']=403
        with self.assertRaisesRegex(ValueError,'success'):m.validate_result(self.result,row,self.root)

    def test_api_is_never_parsed_as_whole_html(self):
        result=copy.deepcopy(self.result);result['evidence'][0]['kind']='html'
        with self.assertRaisesRegex(ValueError,'native field kind'):m.validate_result(result,self.row,self.root)
        row=copy.deepcopy(self.row);row['review_sources'][0]['document']['content_type']='text/html'
        with self.assertRaisesRegex(ValueError,'declared JSON'):m.validate_result(self.result,row,self.root)

    def test_related_snapshot_cannot_become_approval_or_lose_limits(self):
        result=copy.deepcopy(self.result);result['outcome']='supported'
        with self.assertRaisesRegex(ValueError,'cannot approve'):m.validate_result(result,self.row,self.root)
        result=copy.deepcopy(self.result);result['remaining_restrictions']=[]
        with self.assertRaisesRegex(ValueError,'retain restrictions'):m.validate_result(result,self.row,self.root)

    def test_missing_or_changed_capture_time_and_missing_receipts_fail(self):
        row=copy.deepcopy(self.row);row['review_sources']=[]
        with self.assertRaisesRegex(ValueError,'missing archived source receipt'):m.validate_result(self.result,row,self.root)
        row=copy.deepcopy(self.row);row['review_sources'][0]['document']['fetched_at']='2026-11-16T00:00:00+00:00'
        with self.assertRaisesRegex(ValueError,'capture time differs'):m.validate_result(self.result,row,self.root)

    def test_nested_tab_and_metadata_use_exact_field_paths(self):
        doc=copy.deepcopy(self.doc);model=json.loads(doc['body']);node=model
        for key in m.AEM_MAIN:node=node[key]
        node[':items']['tabs']={'tabs':{':items':{'car':{':items':{'body':{'text':'11/18當日消費滿額，11/19另行登錄。'}}}}}}
        node[':items']['banner']={'pageProperties':{'campaignContent':'電子現金抵用券，消費主動提醒；仍需取得各券條款。'}}
        body=json.dumps(model,ensure_ascii=False);key=m.sha(body.encode());doc.update(body=body,content_hash=key)
        m.atomic(self.root/'data/source_documents'/f'{key}.json',doc)
        row=copy.deepcopy(self.row);row['review_sources'][0]['document']={k:v for k,v in doc.items() if k!='body'}
        for path,quote in [(m.AEM_MAIN+[':items','tabs','tabs',':items','car',':items','body','text'],'11/18當日消費滿額，11/19另行登錄。'),
                           (m.AEM_MAIN+[':items','banner','pageProperties','campaignContent'],'電子現金抵用券，消費主動提醒')]:
            result=copy.deepcopy(self.result);result['evidence'][0].update(document_sha256=key,json_path=path,quote=quote)
            checked=m.validate_result(result,row,self.root)
            self.assertEqual(checked['native_fields'][0]['json_path'],path)

    def test_same_offer_different_issue_does_not_overwrite_previous_result(self):
        candidate=self.root/'candidate.json';state=self.root/'round/state.json'
        row=copy.deepcopy(self.row)
        row['verification']['issues']=['spend_period_unknown','ambiguous_offer_scope']
        m.atomic(candidate,{'generated_at':'2026-11-16T00:00:00+08:00','activities':[row]})
        m.initialize(candidate,state,self.root)
        m.select_batch(state,'cathay','spend_period_unknown',root=self.root)
        first=copy.deepcopy(self.result);m.record(state,first,self.root)
        before=copy.deepcopy(m.read(state)['tasks'])
        batch=m.select_batch(state,'cathay','ambiguous_offer_scope',root=self.root)
        self.assertEqual(batch['size'],1)
        self.assertTrue(m.record(state,first,self.root)['already_recorded'])
        self.assertEqual(m.select_batch(state,root=self.root)['reviewed'],0)
        second=copy.deepcopy(first);second.update(issue='ambiguous_offer_scope',reason='不同問題需獨立拆分及處置')
        m.record(state,second,self.root)
        after=m.read(state)['tasks']
        old_before=next(t for t in before if t['issue']=='spend_period_unknown')
        old_after=next(t for t in after if t['issue']=='spend_period_unknown')
        self.assertEqual(old_before,old_after)
        self.assertEqual(m.verify(state,self.root)['states'],{'reviewed':2})
        self.assertEqual(len(m.read(state)['batches']),2)

    def test_adding_receipt_invalidates_old_candidate_version(self):
        candidate=self.root/'candidate.json';state=self.root/'round/state.json';row=copy.deepcopy(self.row);row.pop('review_sources')
        m.atomic(candidate,{'generated_at':'2026-11-16T00:00:00+08:00','activities':[row]});m.initialize(candidate,state,self.root)
        m.atomic(candidate,{'generated_at':'2026-11-16T00:00:00+08:00','activities':[self.row]})
        with self.assertRaisesRegex(ValueError,'candidate changed'):m.select_batch(state,root=self.root)


if __name__ == '__main__':
    unittest.main()
