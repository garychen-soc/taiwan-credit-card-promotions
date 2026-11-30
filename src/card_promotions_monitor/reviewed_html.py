"""Replay reviewed literal HTML scopes only against their exact issuer document."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from .html_tools import parse_page

PLAN_ID = 'reviewed_html_scopes_v1'


def native_offers(base, html, receipt, plan, *, references=None):
    if (receipt.get('requested_url') != base['source_url']
            or receipt.get('status_code') != 200
            or receipt.get('content_hash') != plan['document_hash']
            or hashlib.sha256(html.encode()).hexdigest() != plan['document_hash']):
        raise ValueError('reviewed HTML document changed or belongs to another campaign')
    page = parse_page(html, base['source_url'])
    rows = []
    for spec in plan['offers']:
        segments = spec['segments']
        if not segments or any(not part or part not in page.text for part in segments):
            raise ValueError('reviewed HTML scope absent from current issuer document')
        row = deepcopy(base)
        row.update(id=spec['id'], title=spec['title'], parent_activity_id=base['id'],
                   terms_raw='\n'.join(segments), source_document=deepcopy(receipt),
                   last_detail_checked_at=receipt['fetched_at'], registration_windows=[],
                   needs_review=False, review_required=False, review_message='')
        reference=spec.get('status_reference')
        if reference:
            target=reference['url'];document=reference['document'];key=document['content_hash']
            linked=target in page.text or any(link['url']==target for link in page.links)
            if not linked or document.get('requested_url')!=target or document.get('status_code')!=200:
                raise ValueError('status reference is not linked by issuer')
            body=(references or {}).get(key)
            if body is None:
                body=json.loads((Path(__file__).resolve().parents[2]/'data/source_documents'/(key+'.json')).read_text())['body']
            if hashlib.sha256(body.encode()).hexdigest()!=key or reference['quote'] not in parse_page(body,target).text:
                raise ValueError('official status reference changed')
        if spec.get('official_status'):
            if spec['official_status'] not in {'ended_by_official','published'} or (not reference and spec.get('status_quote') not in row['terms_raw']):
                raise ValueError('official status lacks reviewed local evidence')
            row['official_status']=spec['official_status']
        row['source_aliases'] = [{'id': base['id'], 'title': base['title']}]
        row['source_extraction'] = {
            'method': 'html_scoped', 'plan_id': PLAN_ID,
            'segments': deepcopy(segments), 'text': '\n'.join(segments),
            'document_hash': receipt['content_hash'], 'selection': spec['selection'],
            'review': deepcopy(spec['review']),
        }
        if spec.get('status_quote'):
            row['source_extraction']['review']['official_status_quote']=spec['status_quote']
        if reference:
            row['source_extraction']['status_reference']=deepcopy(reference)
        row['source_links'] = page.links
        row['source_headings'] = page.heading_records
        rows.append(row)
    return rows
