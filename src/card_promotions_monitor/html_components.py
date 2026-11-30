"""Reviewed native promotion components; recommendations remain source context."""
from copy import deepcopy
import hashlib
import re
from .html_tools import parse_page,clean_inline
from .source_scope import ContainerParser
from .v2 import DATE_RANGE, labelled_periods
from .extractors import _parse_period

SELECTOR='l-cardDiscountContent__section'

def components(html,url):
    parser=ContainerParser(lambda tag,attrs:SELECTOR in attrs.get('class','').split())
    parser.feed(html)
    return [parse_page(fragment,url) for fragment in parser.fragments]

def native_offers(base,html,receipt,plan):
    pages=components(html,base['source_url'])
    if not pages:raise ValueError('reviewed promotion components absent')
    context='\n'.join(p.text for p in pages);rows=[]
    for spec in plan['offers']:
        index=spec['index']
        if index>=len(pages):raise ValueError('reviewed component index absent')
        text=pages[index].text
        if hashlib.sha256(text.encode()).hexdigest()!=spec['text_hash']:
            raise ValueError('reviewed native component changed')
        selected=spec.get('segments') or [text]
        if any(not part or part not in text for part in selected):
            raise ValueError('reviewed component sub-scope absent')
        text='\n'.join(selected)
        for shared in spec.get('shared',[]):
            part=pages[shared['index']].text
            if hashlib.sha256(part.encode()).hexdigest()!=shared['text_hash']:raise ValueError('shared component changed')
            selected.append(part)
        item=deepcopy(base);row_id=spec.get('id') or 'esun-'+hashlib.sha256((base['source_url']+'|'+str(index)+'|'+spec['title']).encode()).hexdigest()[:12]
        item.update(id=row_id,title=spec['title'],parent_activity_id=base['id'],terms_raw='\n'.join(selected),source_document=receipt,last_detail_checked_at=receipt['fetched_at'],registration_windows=[],needs_review=False,review_required=False,review_message='')
        item['source_aliases']=[{'id':base['id'],'title':base['title']}]
        review={'no_expand':True,'supersedes_parent':True,'scope':'single',**spec.get('review',{})}
        if review.get('registration_requirement_excerpt'):
            # Registration is mandatory, but the selected issuer instructions
            # do not establish a bank-portal destination or an opening time.
            item['registration_url']=base['source_url']
            item['registration_url_kind']='official_instructions'
        matches=labelled_periods(text)
        # Each component can still contain independent dates. Do not choose
        # the first period merely because a native boundary was found.
        values={_parse_period(m.group(1),int(receipt['fetched_at'][:4])) for m in matches}
        values.discard(None)
        if review.get('period_excerpt'):
            if review['period_excerpt'] not in text:raise ValueError('reviewed component period absent')
        elif len(values)==1:
            review['period_excerpt']=matches[0].group(1)
        elif len(values)>1:
            review['scope']='multiple'
        if not review.get('summary'):
            primary=text.split('\n注意事項',1)[0]
            primary=re.split(r'\n(?:推薦玉山信用卡|【優惠達人】)',primary,maxsplit=1)[0]
            summary=clean_inline(primary)
            if review.get('benefit_kind')=='discount':summary+='；商家折扣／優惠券，非刷卡金；適用卡別、門檻與日期條件依本方案。'
            if review.get('benefit_kind')=='voucher':summary+='；商家禮券，非刷卡金；需符合指定卡別、消費及當日兌換資格。'
            review['summary']=summary[:500]
        item['source_extraction']={'method':'html_components','document':receipt,'selector':SELECTOR,'selected_indices':[index,*[s['index'] for s in spec.get('shared',[])]],'segments':selected,'text':context,'review':review}
        item['source_links']=pages[index].links;item['source_headings']=pages[index].heading_records
        rows.append(item)
    return rows
