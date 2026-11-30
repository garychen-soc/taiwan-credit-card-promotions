#!/usr/bin/env python3
"""Offline, resumable, evidence-bound review. Never modifies candidate or docs/."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
import re
from urllib.parse import urlsplit
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from card_promotions_monitor.html_tools import parse_page

POLICY = {'model': 'gpt-6.1-sol', 'effort': 'medium', 'max_batch_size': 20}
OUTCOMES = {'supported', 'needs_fix', 'insufficient_evidence', 'official_conflict'}


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(value):
    return hashlib.sha256(value).hexdigest()


def digest(value):
    return sha(json.dumps(value, ensure_ascii=False, sort_keys=True).encode())


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextmanager
def locked(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + '.lock').open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def implementation(root):
    paths = sorted(set((root / 'src').rglob('*.py')) | set((root / 'config').rglob('*.json')) |
                   {root / 'scripts/review_batches.py'})
    return digest({str(p.relative_to(root)): sha(p.read_bytes()) for p in paths if p.is_file()})


def make_tasks(rows):
    tasks = []
    for row in sorted(rows, key=lambda a: (a['bank_id'], a['id'])):
        issues = set(row['verification']['issues'])
        if row['verification'].get('spend_period') == 'unknown':
            issues.add('spend_period_unknown')
        if row.get('needs_review') and not issues:
            issues.add('unspecified_review')
        for issue in sorted(issues):
            tasks.append({'id': row['id'], 'bank_id': row['bank_id'], 'issue': issue,
                          'row_sha256': digest(row), 'status': 'pending'})
    return tasks


def initialize(candidate, state_path, root=ROOT):
    require(not state_path.exists(), 'state already exists; resume it or use a new round directory')
    candidate = candidate.resolve()
    payload = read(candidate)
    rows = payload['activities']
    require(len({a['id'] for a in rows}) == len(rows), 'duplicate activity IDs')
    tasks = make_tasks(rows)
    state = {'schema_version': 1, 'created_at': now(), 'policy': POLICY,
             'candidate': {'path': str(candidate), 'sha256': sha(candidate.read_bytes()),
                           'generated_at': payload['generated_at'], 'activities': len(rows)},
             'implementation_sha256': implementation(root), 'tasks': tasks, 'batches': []}
    atomic(state_path, state)
    return summary(state)


def load_checked(state_path, root=ROOT):
    state = read(state_path)
    require(state['policy'] == POLICY, 'review policy differs')
    path = Path(state['candidate']['path'])
    require(sha(path.read_bytes()) == state['candidate']['sha256'],
            'candidate changed; initialize a new round (do not reuse approvals)')
    require(implementation(root) == state['implementation_sha256'],
            'implementation changed; initialize a new round and re-review affected items')
    rows = {a['id']: a for a in read(path)['activities']}
    for task in state['tasks']:
        require(task['id'] in rows and digest(rows[task['id']]) == task['row_sha256'], 'task input differs')
    return state, rows


def batch_path(state_path, batch_id):
    return state_path.parent / 'batches' / batch_id / 'input.json'


def select_batch(state_path, bank=None, issue=None, limit=20, root=ROOT):
    require(1 <= limit <= 20, 'batch limit must be 1..20')
    state, rows = load_checked(state_path, root)
    active = [b for b in state['batches'] if b['status'] == 'in_progress']
    if active:
        b = active[0]
        require((bank is None or bank == b['bank_id']) and (issue is None or issue == b['issue']),
                'finish the active batch before selecting another group')
        return batch_summary(state, b)
    pending = [t for t in state['tasks'] if t['status'] == 'pending' and
               (bank is None or t['bank_id'] == bank) and (issue is None or t['issue'] == issue)]
    require(pending, 'no pending tasks match')
    group = (pending[0]['bank_id'], pending[0]['issue'])
    selected = [t for t in pending if (t['bank_id'], t['issue']) == group][:limit]
    b = {'id': f'batch-{len(state["batches"]) + 1:04d}', 'bank_id': group[0], 'issue': group[1],
         'ids': [t['id'] for t in selected], 'status': 'in_progress', 'created_at': now()}
    for t in selected:
        t.update(status='in_progress', batch_id=b['id'])
    snapshot = {'batch': b.copy(), 'policy': POLICY, 'candidate': state['candidate'],
                'implementation_sha256': state['implementation_sha256'],
                'activities': [rows[t['id']] for t in selected]}
    b['input_sha256'] = digest(snapshot)
    # An orphan input after a crash is safe to overwrite: the state is the commit point.
    atomic(batch_path(state_path, b['id']), snapshot)
    state['batches'].append(b)
    atomic(state_path, state)
    return batch_summary(state, b)


def normalize(text):
    return ''.join(text.split())


AEM_MAIN = [':items', 'root', ':items', 'responsivegrid', ':items', 'cub_main']


def validate_aem_result(result, row, root):
    """Related API snapshots can diagnose legacy rows; they cannot approve them."""
    source_url = row['source_url']
    parsed = urlsplit(source_url)
    require(row['bank_id'] == 'cathay' and parsed.scheme == 'https' and
            parsed.netloc == 'www.cathay-cube.com.tw' and not parsed.query and not parsed.fragment and
            parsed.path.startswith('/content/cub-aem-cs/zh-tw/cathaybk/personal/event/overview/credit-card/') and
            parsed.path.endswith('.html'), 'unsupported AEM activity URL')
    expected_api = source_url[:-5] + '.model.json'
    require(result['outcome'] != 'supported',
            'related API snapshot cannot approve original candidate provenance')
    require(bool(result.get('remaining_restrictions')), 'unresolved result must retain restrictions')
    sources = row['review_sources']
    require(isinstance(sources, list) and bool(sources), 'missing typed API receipts')
    documents = {}
    for source in sources:
        require(source.get('kind') == 'cathay_aem_model' and
                source.get('activity_url') == source_url and
                source.get('binding') == 'related_snapshot_not_original_provenance', 'invalid AEM source binding')
        receipt = source.get('document', {})
        key = receipt.get('content_hash', '')
        require(isinstance(key, str) and re.fullmatch(r'[0-9a-f]{64}', key), 'invalid API content hash')
        stored = read(root / 'data/source_documents' / f'{key}.json')
        require(sha(stored['body'].encode()) == key and stored.get('content_hash') == key,
                'archived API document corrupted')
        require(receipt.get('status_code') == stored.get('status_code') == 200, 'API source did not return success')
        require(receipt.get('requested_url') == receipt.get('url') ==
                stored.get('requested_url') == stored.get('url') == expected_api, 'AEM API URL differs')
        require(all('json' in str(d.get('content_type', '')).lower() for d in [receipt, stored]),
                'AEM source is not declared JSON')
        require(receipt.get('fetched_at') == stored.get('fetched_at') and bool(receipt.get('fetched_at')),
                'API receipt capture time differs')
        model = json.loads(stored['body'])
        require(isinstance(model, dict), 'invalid AEM model root')
        require(key not in documents, 'duplicate API receipt')
        documents[key] = (model, receipt)
    proofs = result.get('evidence', [])
    require(isinstance(proofs, list) and bool(proofs), 'missing evidence')
    checked = []
    for proof in proofs:
        key = proof.get('document_sha256')
        require(key in documents, 'evidence references an unbound API document')
        require(proof.get('kind') == 'aem_html_field', 'API evidence needs native field kind')
        path = proof.get('json_path')
        require(isinstance(path, list) and all(isinstance(k, str) for k in path) and
                len(path) > len(AEM_MAIN) and path[:len(AEM_MAIN)] == AEM_MAIN and
                path[-1] in {'text', 'title', 'cpNotice', 'campaignContent'}, 'invalid AEM component path')
        value = documents[key][0]
        for part in path:
            require(isinstance(value, dict) and part in value, 'AEM component path missing')
            value = value[part]
        require(isinstance(value, str), 'AEM evidence field is not text')
        quote = proof.get('quote', '')
        require(isinstance(quote, str) and len(quote.strip()) >= 8, 'evidence quote too short')
        # Parse only the explicitly selected native HTML field, never a JSON body.
        require(normalize(quote) in normalize(parse_page(value, source_url).text),
                'quote absent from selected AEM field')
        require(isinstance(proof.get('supports'), str) and proof['supports'].strip(), 'missing evidence meaning')
        checked.append({'document_sha256': key, 'json_path': path,
                        'field_sha256': sha(value.encode()), 'quote_sha256': sha(quote.encode())})
    return {'source_url': source_url, 'source_kind': 'cathay_aem_model', 'api_url': expected_api,
            'source_binding': 'related_snapshot_not_original_provenance',
            'source_documents': [{'document_sha256': key, 'source_fetched_at': receipt['fetched_at']}
                                 for key, (_, receipt) in documents.items()],
            'terms_sha256': sha(row['terms_raw'].encode()), 'document_integrity': 'passed',
            'quotes_checked': len(proofs), 'native_fields': checked,
            'freshness': 'archived_only_not_live', 'checked_at': now()}


def validate_result(result, row, root):
    require(result.get('outcome') in OUTCOMES, 'invalid outcome')
    for field in ['reason', 'next_action', 'reviewer', 'scope']:
        require(isinstance(result.get(field), str) and bool(result[field].strip()), f'missing {field}')
    require(result['scope'] == 'archived_official_snapshot', 'only archived snapshot review supported')
    require(result.get('model') == POLICY['model'] and result.get('effort') == POLICY['effort'],
            'result must identify the required model and effort')
    if not row.get('source_document', {}).get('content_hash') and row.get('review_sources'):
        return validate_aem_result(result, row, root)
    receipt = row.get('source_document', {})
    content_hash = receipt.get('content_hash', '')
    require(len(content_hash) == 64, 'missing archived source receipt')
    document = read(root / 'data/source_documents' / f'{content_hash}.json')
    require(sha(document['body'].encode()) == content_hash, 'archived document corrupted')
    require(receipt.get('status_code') == 200 and document.get('status_code') == 200,
            'source did not return success')
    require(document.get('requested_url') == receipt.get('requested_url') and
            row['source_url'] in {receipt.get('requested_url'), receipt.get('url')}, 'source URL differs')
    require('json' not in str(document.get('content_type', '')).lower(), 'API JSON needs typed evidence validation')
    official = parse_page(document['body'], row['source_url']).text
    proofs = result.get('evidence', [])
    require(isinstance(proofs, list) and bool(proofs), 'missing evidence')
    for proof in proofs:
        require(proof.get('document_sha256') == content_hash, 'evidence references another document')
        quote = proof.get('quote', '')
        require(isinstance(quote, str) and len(quote.strip()) >= 8, 'evidence quote too short')
        require(normalize(quote) in normalize(official), 'quote absent from archived official page')
        require(isinstance(proof.get('supports'), str) and proof['supports'].strip(), 'missing evidence meaning')
    if result['outcome'] != 'supported':
        require(bool(result.get('remaining_restrictions')), 'unresolved result must retain restrictions')
    return {'source_url': row['source_url'], 'document_sha256': content_hash,
            'source_fetched_at': receipt.get('fetched_at'), 'terms_sha256': sha(row['terms_raw'].encode()),
            'document_integrity': 'passed', 'quotes_checked': len(proofs),
            'freshness': 'archived_only_not_live', 'checked_at': now()}


def record(state_path, result, root=ROOT):
    state, rows = load_checked(state_path, root)
    matches = [t for t in state['tasks'] if t['id'] == result.get('id') and t['issue'] == result.get('issue')]
    require(len(matches) == 1, 'unknown task')
    task = matches[0]
    if task['status'] == 'reviewed':
        require(task['result'] == result, 'result already recorded; do not overwrite history')
        return {'id': task['id'], 'already_recorded': True}
    require(task['status'] == 'in_progress', 'task not selected in active batch')
    b = next(b for b in state['batches'] if b['id'] == task['batch_id'])
    require(digest(read(batch_path(state_path, b['id']))) == b['input_sha256'], 'batch input corrupted')
    checks = validate_result(result, rows[task['id']], root)
    task.update(status='reviewed', result=result, checks=checks, reviewed_at=now())
    if all(t['status'] == 'reviewed' for t in state['tasks'] if t.get('batch_id') == b['id']):
        b.update(status='completed', completed_at=now())
    atomic(state_path, state)  # Persist each item, not just the last item in the batch.
    return batch_summary(state, b)


def batch_summary(state, b):
    tasks = [t for t in state['tasks'] if t.get('batch_id') == b['id']]
    return {'batch_id': b['id'], 'bank_id': b['bank_id'], 'issue': b['issue'], 'status': b['status'],
            'size': len(tasks), 'reviewed': sum(t['status'] == 'reviewed' for t in tasks),
            'remaining_ids': [t['id'] for t in tasks if t['status'] != 'reviewed'],
            'outcomes': dict(Counter(t['result']['outcome'] for t in tasks if 'result' in t))}


def summary(state):
    tasks = state['tasks']
    return {'policy': state['policy'], 'candidate': state['candidate'],
            'unique_activities_in_queue': len({t['id'] for t in tasks}), 'issue_tasks': len(tasks),
            'states': dict(Counter(t['status'] for t in tasks)),
            'outcomes': dict(Counter(t['result']['outcome'] for t in tasks if 'result' in t)),
            'groups': [{'bank_id': bank, 'issue': issue, 'pending': count} for (bank, issue), count in
                       sorted(Counter((t['bank_id'], t['issue']) for t in tasks if t['status'] == 'pending').items())],
            'batches': [batch_summary(state, b) for b in state['batches']],
            'note': 'reviewed is not fixed or approved; results never modify the catalog'}


def verify(state_path, root=ROOT):
    state, rows = load_checked(state_path, root)
    keys = [(t['id'], t['issue']) for t in state['tasks']]
    require(len(keys) == len(set(keys)), 'duplicate task')
    expected = make_tasks(list(rows.values()))
    expected_by_key = {(t['id'], t['issue']): t for t in expected}
    require(set(keys) == {(t['id'], t['issue']) for t in expected}, 'queue coverage differs from candidate')
    seen = set()
    for b in state['batches']:
        require(1 <= len(b['ids']) <= 20 and len(b['ids']) == len(set(b['ids'])), 'invalid batch size/IDs')
        require(digest(read(batch_path(state_path, b['id']))) == b['input_sha256'], 'batch input corrupted')
        members = [t for t in state['tasks'] if t.get('batch_id') == b['id']]
        require({t['id'] for t in members} == set(b['ids']), 'batch/task accounting mismatch')
        require(all(t['bank_id'] == b['bank_id'] and t['issue'] == b['issue'] for t in members), 'mixed group')
        require((b['status'] == 'completed') == all(t['status'] == 'reviewed' for t in members), 'completion mismatch')
        for t in members:
            key = (t['id'], t['issue'])
            require(key not in seen, 'task assigned twice')
            seen.add(key)
            if t['status'] == 'reviewed':
                validate_result(t['result'], rows[t['id']], root)
    for t in state['tasks']:
        original = expected_by_key[(t['id'], t['issue'])]
        require(t['bank_id'] == original['bank_id'] and t['row_sha256'] == original['row_sha256'], 'task metadata differs')
        if t['status'] == 'reviewed':
            require(t['result']['id'] == t['id'] and t['result']['issue'] == t['issue'], 'result task identity differs')
        require(t['status'] in {'pending', 'in_progress', 'reviewed'}, 'invalid task state')
        require((t['status'] == 'pending') == ('batch_id' not in t), 'unaccounted task')
    return {'verification': 'passed', **summary(state)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--state', type=Path, required=True)
    sub = p.add_subparsers(dest='command', required=True)
    init = sub.add_parser('init'); init.add_argument('--candidate', type=Path, required=True)
    nxt = sub.add_parser('next'); nxt.add_argument('--bank'); nxt.add_argument('--issue'); nxt.add_argument('--limit', type=int, default=20)
    rec = sub.add_parser('record'); rec.add_argument('--result', type=Path, required=True)
    show = sub.add_parser('show'); show.add_argument('--id', required=True)
    sub.add_parser('status'); sub.add_parser('verify')
    args = p.parse_args()
    try:
        with locked(args.state):
            if args.command == 'init': result = initialize(args.candidate, args.state)
            elif args.command == 'next': result = select_batch(args.state, args.bank, args.issue, args.limit)
            elif args.command == 'record': result = record(args.state, read(args.result))
            elif args.command == 'verify': result = verify(args.state)
            else:
                state, rows = load_checked(args.state)
                if args.command == 'status': result = summary(state)
                else:
                    require(any(t['id'] == args.id and t['status'] == 'in_progress' for t in state['tasks']), 'ID not in active batch')
                    result = rows[args.id]
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError) as error:
        p.exit(2, f'review_batches: {error}\n')


if __name__ == '__main__':
    main()
