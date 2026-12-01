"""Issuer-native registration tables with row-specific periods and thresholds."""
from copy import deepcopy
import hashlib
import re
from .html_tools import parse_page
from .source_scope import ContainerParser
from .native_tables import table_grid

HEADERS=['刷卡指定消費期間','交易類型','消費門檻','回饋率','回饋上限(元)','登錄名額(名)','登錄日期']

def fragments(html, url):
    sections=[]
    for name in ['content-body','content-notes']:
        parser=ContainerParser(lambda tag,attrs:name in attrs.get('class','').split())
        parser.feed(html)
        if len(parser.fragments)!=1:
            raise ValueError('firstbank official section changed: '+name)
        sections.append(parser.fragments[0])
    return sections

def native_offers(base, html, receipt, plan):
    if plan.get('kind')=='pxmart':return pxmart_offers(base,html,receipt)
    url=base['source_url'];body_html,notes_html=fragments(html,url)
    body=parse_page(body_html,url);notes=parse_page(notes_html,url).text
    tables=ContainerParser(lambda tag,attrs:tag=='table');tables.feed(body_html)
    index=plan.get('table_index',0)
    if index>=len(tables.fragments):raise ValueError('registration table missing')
    grid=table_grid(tables.fragments[index],url)
    if not grid or [''.join(c['text'].split()) for c in grid[0]]!=HEADERS:
        raise ValueError('firstbank registration table columns changed')
    year_quotes=re.findall(r'活動期間[：:\s]*((20\d{2})[./]\d{1,2}[./]\d{1,2}\s*[~～-]\s*20\d{2}[./]\d{1,2}[./]\d{1,2})',body.text)
    if not year_quotes or len({year for _,year in year_quotes})!=1:raise ValueError('table has no unique official year')
    year_context=next(m.group() for m in re.finditer(r'活動期間[：:\s]*20\d{2}[./]\d{1,2}[./]\d{1,2}\s*[~～-]\s*20\d{2}[./]\d{1,2}[./]\d{1,2}',body.text))
    eligibility=body.text.split('活動內容',1)[0].strip()
    context=body.text+'\n'+notes
    rows=[];seen=set()
    for r,cells in enumerate(grid[1:],1):
        values=[c['text'] for c in cells];period,kind,threshold,rate,cap,quota,reg=values
        if any(not re.fullmatch(r'[1-9][\d,]*',value) for value in [threshold,cap,quota]) or not re.fullmatch(r'(?:\d{1,2}(?:\.\d+)?|100)%',rate):
            raise ValueError('native reward/threshold/quota cell is not a supported numeric value')
        key='|'.join([re.sub(r'\s+',' ',period),kind,threshold])
        if key in seen:raise ValueError('multiple registration waves require explicit review')
        seen.add(key)
        selected=[]
        for col,cell in enumerate(cells):selected.extend([grid[0][col]['text'],cell['text']])
        segments=[eligibility,*selected,'注意事項',notes]
        raw='\n'.join(segments)
        id=plan.get('keep_ids',{}).get(key) or 'first-'+hashlib.sha256((url+'|'+key).encode()).hexdigest()[:12]
        item=deepcopy(base);item['id']=id;item['parent_activity_id']=base['id']
        merchant=body.text.splitlines()[0]
        day = re.fullmatch(r'(\d{1,2})\.(\d{1,2})\s*\(限當日下單\)', period)
        day_label = f'{day[1]}/{day[2]}當日下單｜' if day else ''
        item['title']=f'{merchant}｜{day_label}{kind}滿{threshold}元，回饋{rate}（上限{cap}元）'
        item['source_aliases']=[{'id':base['id'],'title':base['title']}]
        item['terms_raw']=raw;item['registration_windows']=[];item['source_document']=receipt
        item['start_date']=year_quotes[0][1]+'-01-01'
        item['last_detail_checked_at']=receipt['fetched_at'];item['needs_review']=item['review_required']=False;item['review_message']=''
        review={'no_expand':True,'scope':'single','registration_excerpts':[grid[0][6]['text']+'\n'+reg],
                'reward_excerpts':[grid[0][3]['text']+'\n'+rate,grid[0][4]['text']+'\n'+cap],
                'summary':f'{kind}滿{threshold}元享{rate}回饋，上限{cap}元，限量{quota}名；各門檻須分別登錄，正附卡合併計算，適用交易及排除資格請展開條款。'}
        if re.fullmatch(r'\d{1,2}\.\d{1,2}(?:\s*\(限當日下單\))?',period):
            review['single_day_excerpt']=grid[0][0]['text']+'\n'+period
        else:review['period_excerpt']=period
        item['source_extraction']={'method':'native_table','document':receipt,'year':int(year_quotes[0][1]),'year_quote':year_context,'table_index':index,'row_index':r,'grid':grid,'segments':segments,'text':context,'review':review}
        item['source_links']=parse_page(body_html+notes_html,url).links
        item['registration_url']='https://ccard.firstbank.com.tw/cmsweb/act/ca_index';item['registration_url_kind']='bank_portal'
        rows.append(item)
    return rows


def pxmart_offers(base,html,receipt):
    url=base['source_url'];body_html,notes_html=fragments(html,url)
    body=parse_page(body_html,url);notes=parse_page(notes_html,url).text
    tables=ContainerParser(lambda tag,attrs:tag=='table');tables.feed(body_html)
    if len(tables.fragments)!=2:raise ValueError('PX Mart phases changed')
    rows=[]
    for index,table in enumerate(tables.fragments):
        grid=table_grid(table,url)
        if len(grid)!=3 or len(grid[0])!=4 or grid[0][0]['text']!='活動期間' or grid[0][3]['text']!='份數':
            raise ValueError('PX Mart table structure changed')
        for r in (1,2):
            period,channel,reward,quota=[c['text'] for c in grid[r]]
            date_match=re.search(r'20\d{2}/\d{1,2}/\d{1,2}~\d{1,2}/\d{1,2}',period)
            if not date_match or '每週六日' not in period:raise ValueError('PX Mart period or eligible weekdays changed')
            amount=re.search(r'福利點數(\d+)點\(=(\d+)元\)',reward)
            if not amount:raise ValueError('PX Mart point value changed')
            points,equivalent=amount.groups();label='信用卡滿額禮' if r==1 else 'PX Pay／全支付行動會員滿額禮'
            id=base['id'] if index==0 and r==1 else 'first-'+hashlib.sha256((url+f'|phase{index}|channel{r}').encode()).hexdigest()[:12]
            item=deepcopy(base);item.update(id=id,parent_activity_id=base['id'],title=f'全聯卡友日｜{date_match.group()} {label}（限每週六、日）',source_document=receipt,last_detail_checked_at=receipt['fetched_at'],registration_windows=[],needs_review=False,review_required=False,review_message='')
            segments=[body.text.split('活動內容',1)[0],grid[0][0]['text'],period,channel,reward,grid[0][3]['text'],quota,'注意事項',notes]
            raw='\n'.join(segments);item['terms_raw']=raw
            item['source_extraction']={'method':'native_table','document':receipt,'year':int(date_match.group()[:4]),'year_quote':period,'table_index':index,'row_index':r,'grid':grid,'segments':segments,'text':body.text+'\n'+notes,
             'review':{'no_expand':True,'scope':'single','period_excerpt':date_match.group(),'reward_excerpts':[reward],'registration_kind':'redemption','summary':f'限每週六、日，{label}，依該列消費門檻贈{points}全聯福利點數（官方載明等值{equivalent}元），限量{quota}份；每福利卡／APP會員限領一次，不累贈，非銀行現金回饋。'}}
            item['source_links']=parse_page(body_html+notes_html,url).links
            rows.append(item)
    return rows
