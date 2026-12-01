"""Evidence-preserving AEM component extraction for reviewed campaign layouts."""
from copy import deepcopy
import hashlib
from .html_tools import parse_page
from .v2 import DATE_RANGE
import re

MAIN=[':items','root',':items','responsivegrid',':items','cub_main']

def at(model,path):
 value=model
 for key in path:value=value[key]
 return value

def render(value,url):
 return parse_page(value,url).text

def components(model,url):
 segments=[]
 def visit(node,path):
  for field in ['title','text']:
   if isinstance(node.get(field),str) and node[field]:
    text=render(node[field],url)
    if text:segments.append({'path':path+[field],'text':text})
  for key in node.get(':itemsOrder',list(node.get(':items',{}))):
   if key in node.get(':items',{}):visit(node[':items'][key],path+[':items',key])
 visit(at(model,MAIN),MAIN)
 return segments

def _section_text(text, heading):
    """Keep a named block, including notices attached to the heading line."""
    headings = list(re.finditer(r"(?m)^【([^【】\n]+)】", text))
    positions = [i for i, match in enumerate(headings) if match[1] == heading]
    if len(positions) != 1:
        raise ValueError(f"AEM section missing or duplicated: {heading}")
    i = positions[0]
    end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
    return text[headings[i].end():end].strip()


def _paired_sections(base, model, receipt, plan):
    """Join a benefit and its fine print by heading, independent of their order."""
    url = base["source_url"]
    paths = {name: MAIN + path for name, path in plan["fields"].items()}
    segments = [{"path": path, "text": render(at(model, path), url)} for path in paths.values()]
    fields = {name: segment["text"] for name, segment in zip(paths, segments)}
    rows = []
    for spec in plan["sections"]:
        heading = spec["heading"]
        body = _section_text(fields["benefits"], heading)
        notes = _section_text(fields["conditions"], heading)
        if not body or not notes:
            raise ValueError(f"empty AEM benefit or conditions: {heading}")
        row = deepcopy(base)
        row.update(
            id=spec["id"], parent_activity_id=base["id"],
            title=f'{spec["merchant"]}｜{heading}', merchant=spec["merchant"],
            tags=[spec["merchant"], base["bank_name"], *base.get("categories", [])],
            source_aliases=[{"id": base["id"], "title": base["title"]}],
            terms_raw="\n".join((fields["period_label"], fields["period"], f"【{heading}】", body, notes)),
            source_document=receipt, source_links=[], source_headings=[],
            last_detail_checked_at=receipt["fetched_at"],
            registration_windows=[], activity_periods=[], reward_tiers=[],
            review_message="", needs_review=False, review_required=False,
        )
        # Limits, merchant eligibility and bank-posted month closures are part
        # of the visible benefit. Do not discard lines beginning with ※.
        row["source_extraction"] = {
            "method": "aem_components", "document": receipt, "segments": segments,
            "text": "\n".join(segment["text"] for segment in segments),
            "review": {"no_expand": True, "scope": "single", "period_excerpt": fields["period"],
                       "benefit_kind": "points", "summary": " ".join(body.splitlines()),
                       "reward_excerpts": [f"【{heading}】"]},
        }
        rows.append(row)
    return rows


def _campaign_sections(base, model, receipt, plan):
    url = base["source_url"]
    segments = []
    def field(component, key):
        path = MAIN + [":items", component, key]
        text = render(at(model, path), url)
        if not text:
            raise ValueError("empty campaign field")
        segments.append({"path":path, "text":text})
        return text
    title = field(plan["title_component"], "title")
    if field(plan["period_component"], "title") != "活動期間":
        raise ValueError("campaign period label changed")
    period = field(plan["period_component"], "text")
    benefits = {}
    for component in plan["campaign_sections"]:
        field(component, "title")
        benefits[component] = field(component, "text")
    field(plan["notes_component"], "text")
    raw = "\n".join(s["text"] for s in segments)
    row = deepcopy(base)
    row.update(title=" ".join(title.splitlines()), terms_raw=raw, source_document=receipt,
               source_headings=[], source_links=[], last_detail_checked_at=receipt["fetched_at"],
               source_extraction={"method":"aem_components", "document":receipt, "segments":segments,
               "text":raw, "review":{"no_expand":True, "scope":"single", "period_excerpt":period,
               "benefit_kind":"points","reward_excerpts":[benefits[plan["reward_section"]]],
               "summary":" ".join(benefits[plan["reward_section"]].splitlines())}})
    return [row]


def native_offers(base,model,receipt,plan):
 if "campaign_sections" in plan:
  return _campaign_sections(base, model, receipt, plan)
 if 'sections' in plan:
  return _paired_sections(base, model, receipt, plan)
 url=base['source_url'];segments=components(model,url);context='\n'.join(s['text'] for s in segments);rows=[]
 for spec in plan['offers']:
  row=deepcopy(base);selected=[]
  def add(path,field):
   value=at(model,path).get(field,'')
   if value:
    text=render(value,url);selected.append(text)
    if not any(s['path']==path+[field] for s in segments):segments.append({'path':path+[field],'text':text})
  node=at(model,MAIN+spec['path']);body=render(node.get('text',''),url)
  if spec.get('slice_start'):
   begin=body.index(spec['slice_start']);finish=body.index(spec['slice_end'],begin) if spec.get('slice_end') else len(body)
   body=body[begin:finish].strip()
  own_date=re.search(DATE_RANGE,body) if spec.get('own_period') else None
  if not own_date:
   period_path=MAIN+plan['period_path'];add(period_path,'title');add(period_path,'text')
  add(MAIN+spec['path'],'title')
  selected.append(body)
  for note_path in spec.get('notes',[]):
   add(MAIN+note_path,'title');add(MAIN+note_path,'text')
  if spec.get('metadata_notice'):
   selected.append('官方摘要另載（須與主要條款核對）')
   add(MAIN+[':items','cub_campaignkvbanner','pageProperties'],'cpNotice')
  key='/'.join(spec['path'])+('|' + spec['slice_start'] if spec.get('slice_start') else '');row['id']=spec.get('id') or (base['id'] if spec.get('keep_id') else 'cathay-'+hashlib.sha256((url+'|'+key).encode()).hexdigest()[:12])
  parent_title=re.sub(r'\s*[（(]\d{1,2}/\d{1,2}[^）)]*[）)]\s*$','',base['title'])
  row['parent_activity_id']=base['id'];row['title']=parent_title+'｜'+spec.get('display_heading',render(node.get('title','活動方案'),url))
  row['source_aliases']=[*base.get('source_aliases',[]),{'id':base['id'],'title':base['title']}]
  row['terms_raw']='\n'.join(selected);row['source_document']=receipt;row['source_headings']=[]
  review={'no_expand':True,'scope':'single'}
  if spec.get('canonical_of'):review['canonical_of']=spec['canonical_of']
  period = own_date or re.search(DATE_RANGE, render(at(model, MAIN+plan['period_path']).get('text',''), url))
  if period:review['period_excerpt']=period.group()
  row['source_extraction']={'method':'aem_components','document':receipt,'segments':deepcopy(segments),'text':'\n'.join(s['text'] for s in segments),'review':review}
  row['source_links']=parse_page(node.get('text',''),url).links
  row['registration_url']=url;row['registration_url_kind']='official_instructions';row['registration_windows']=[]
  row['last_detail_checked_at']=receipt['fetched_at'];row['needs_review']=row['review_required']=False;row['review_message']=''
  rows.append(row)
 return rows
