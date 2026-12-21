"""Evidence-bound field rules from the local capped batch. No network I/O."""
import html
import json
import re
from pathlib import Path

from .review_queue import hashed


def require(ok, message):
    if not ok:
        raise ValueError(message)


PROFILES = {
    'taishin-7214033fbe5b': 'discount',
    'taishin-995b39ff9e72': 'discount',
    'taishin-d9fab8a620ce': 'multiple_periods',
    'taishin-f1a34f34ab64': 'multiple_periods',
}


def compact(text):
    return re.sub(r'\s+', '', html.unescape(re.sub(r'<[^>]+>', '', text)))


def defer_review(packet, row, evidence_gaps, reason):
    requested = packet['requested']
    pending = {}
    for field in requested:
        gap = evidence_gaps.get(field)
        if gap and row['verification'].get(field) in ('unknown', 'listing_only'):
            pending[field] = gap if '待核對' in gap else '待核對。' + gap
    return dict(id=packet['id'], source=row['source_url'], outcome='retry',
                reason=reason, quote='', visible=[row['title']], fields=[],
                pending_fields=pending, requested_fields=requested)


def review(packet, audit, documents, row, detail, evidence):
    key=packet['id']
    require(row and row['source_url']==packet['source'], 'Candidate identity changed: '+key)
    entry=audit.get(key,{})
    raw=detail['terms_raw']
    receipt=detail.get('source_document',{})
    sha=receipt.get('content_hash','')
    if (not re.fullmatch('[a-f0-9]{64}',sha)
            or entry.get('raw_sha256')!=hashed(raw.encode()) or entry.get('url')!=row['source_url']
            or receipt.get('requested_url')!=row['source_url'] or receipt.get('status_code')!=200):
        return defer_review(packet, row, {}, '待核對。現行分項缺少與這版活動原文相符的逐筆覆核證據。')
    if sha not in documents:
        path = Path('data/source_documents') / (sha + '.json')
        if not path.is_file():
            return defer_review(packet, row, {}, '待核對。尚未取得相符的銀行原文。')
        body = json.loads(path.read_bytes())['body']
        require(hashed(body.encode())==sha,'Official source digest mismatch')
        documents[sha]=compact(body)
    source=dict(url=row['source_url'],role='activity',status=200,sha256=sha,format='html',checked_at=receipt['fetched_at'])
    sources=entry['sources']
    idx=next((i for i,s in enumerate(sources) if s['url']==source['url'] and s.get('sha256')==sha),len(sources))
    if idx==len(sources) and (key in PROFILES or key.startswith('ubot-')):sources.append(source)
    clauses=entry.setdefault('field_clauses',[])
    before=list(clauses)
    lines=raw.splitlines()
    def add(field,q,value=''):
        require(compact(q) in documents[sha] and q in raw,'Unbound clause '+key)
        obj=dict(field=field,quote=q,value=value,source=idx,source_sha256=sha)
        if obj not in clauses:clauses.append(obj)
    pending={}
    mode=PROFILES.get(key)
    if key in ('ubot-d46b6192daa4','ubot-277d56a629b3'):
        require(set(packet['requested'])=={'reward','spend_period'},'Changed review scope '+key)
        if key=='ubot-d46b6192daa4':
            target='https://activity.ubot.com.tw/aws_act/2026/JiHoCard_Anniversary/index.htm'
            ix,src=next((i,s) for i,s in enumerate(sources) if s['url']==target and s.get('status')==200)
            official=(evidence/(src['sha256']+'.html')).read_bytes()
            require(hashed(official)==src['sha256'],'Changed anniversary evidence')
            text=' '.join(html.unescape(re.sub('<[^>]+>',' ',official.decode('utf-8-sig'))).split())
            observations=entry['observations']
            for field,phrase in (
                    ('reward','每波抽出100名，活動總限量200名，歸戶限中獎乙次'),
                    ('reward','活動期間刷吉鶴卡達2筆單筆 國內消費500元(含)以上 且登錄成功'),
                    ('reward','歸戶限贈2瓶，總限量10萬瓶'),
                    ('reward','贈萊爾富超商人氣商品 「綾鷹」茶飲 1瓶'),
                    ('reward','刷聯邦吉鶴卡單筆國內消費滿5,000元（含）以上，享「純金9999造型金鶴卡1g」抽獎機會1次'),
                    ('spend_period','活動自115/10/1-116/3/31止，抽獎活動共分為2波')):
                require(phrase in text,'Changed suboffer quote '+key)
                proof=dict(source=ix,quote=phrase)
                if proof not in observations.setdefault(field,[]):observations[field].append(proof)
            return dict(id=key,source=row['source_url'],outcome='retry',quote='',
                        reason='已依聯邦週年專頁分列抽獎與贈品、各自門檻及抽獎期間；完整結構化回饋與期間仍須逐方案對應。',
                        pending_fields={},visible=['活動總限量200名','綾鷹','抽獎活動共分為2波'],
                        fields=['official_reward','official_spend_period'])
        q=next(l for l in lines if l.startswith('首次成功開立New New Bank') and '10%刷卡金回饋' in l)
        cap=next(l for l in lines if '每次上限300元，歸戶限領3次' in l)
        add('benefit',q,'cashback')
        add('reward',q)
        add('cap',cap)
        add('period_scope',lines[1]+'\n'+lines[2]+'\n'+q)
        reason='待核對。聯邦公告的是首次開戶後自扣本人卡費的活動期間，未列獨立刷卡消費起訖日。'
        return dict(id=key,source=row['source_url'],outcome='missing',quote=q,
                    reason='已確認自扣卡費成功金額10%刷卡金及次數上限。'+reason,
                    pending_fields={'spend_period':reason},visible=[q,cap],
                    fields=['benefit_types','reward','cap','period_scope'])
    if not mode:
        # Preserve existing reviewed results when the queue still requests a
        # field already verified on the current offer. Require a scoped quote.
        requested=packet['requested']
        v=row['verification']
        facts=detail['offer_v2'].get('issuer_review',{}).get('field_clauses',[])
        usable=[f['quote'] for f in facts if f.get('quote') in raw and compact(f['quote']) in documents[sha]]
        supported=all(v.get(f)=='supported' or
                      (f=='reward' and v.get('benefit_types')) or
                      (f=='registration' and v.get('registration_requirement')=='not_required') for f in requested)
        if requested and supported and usable:
            return dict(id=key,source=row['source_url'],outcome='verified',quote=usable[0],
                        visible=[usable[0]],reason='現行分項與官方條款一致，原待核欄位已具佐證。',fields=[])
        return defer_review(packet, row, entry.get('missing_evidence', {}),
                            '待核對。共用條款需要對應此活動的個別欄位。')
    if mode=='discount':
        require(packet['requested']==['reward'],'Changed requested fields '+key)
        quote=next(l for l in lines[1:] if ('折扣' in l or '第二人折' in l))
        add('benefit',quote,'discount')
        for line in lines[1:]:
            if line.startswith('適用卡別'):add('card',line)
            if '上限' in line:add('cap',line)
            if '每人團費滿' in line:add('threshold',line)
            if '第二人折' in line or '支付全額' in line or '折扣碼' in line:add('reward',line)
        reason='銀行分項確認指定行程、適用卡別與折扣，附原文限制。'
        outcome='verified'
    else:
        require(packet['requested']==['spend_period'],'Changed requested fields '+key)
        periods=[]
        for i,line in enumerate(lines):
            if line.startswith('活動期間') and i:
                block=lines[i-1]+'\n'+line
                add('period_scope',block)
                periods.append(line)
        require(len(set(periods))>=2,'Expected distinct suboffer periods '+key)
        quote=periods[0]
        reason='待核對。銀行對不同行程分列不同消費期間，已逐項列出；缺少可套用全部行程的單一起訖日。'
        pending['spend_period']=reason
        outcome='missing'
    fields=sorted({c['field'] for c in clauses if c not in before and c['field']!='benefit'})
    if outcome=='verified' and 'discount' not in row['verification'].get('benefit_types',[]):fields.append('benefit_types')
    return dict(id=key,source=row['source_url'],outcome=outcome,quote=quote,reason=reason,
                pending_fields=pending,visible=[quote],fields=fields)
