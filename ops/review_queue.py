"""Manifest-driven SQLite activity catalog. The audit table is acknowledged separately."""
from collections import Counter, defaultdict
import hashlib
import json
import re
import time
from urllib.parse import urldefrag
import zlib

SIGNALS = {
    "registration": r"(?:登錄|登記).{0,30}(?:\d{1,2}[月/]\d{1,2}|\d{1,2}[:：]\d{2})",
    "reward": r"(?:折扣|現折|折抵|贈送?|回饋|刷卡金).{0,12}\d[\d,.]*(?:元|點|%|折)|\d[\d,.]*(?:元刷卡金|折優惠|%回饋)",
    "spend_period": r"(?:活動期間|消費期間).{0,16}\d{3,4}[/年.-]\d{1,2}",
}
EXPLICIT = r"(?:滿|達)(?:NT\$)?[\d,]+元?.{0,20}(?:現折|折扣|折抵|贈)(?:NT\$)?[\d,]+|折扣碼.{0,55}(?:享.{0,6}折|滿.{0,20}折)|好禮[二三23]選[一1]"
DUE = """from activity a left join audit q on q.id=a.id
         where q.fingerprint is not a.fingerprint or q.due <= ?"""


def hashed(data):
    return hashlib.sha256(data).hexdigest()


def checked(path, sha):
    raw = path.read_bytes()
    if hashed(raw) != sha:
        raise ValueError(f"Manifest digest mismatch: {path}")
    return raw


def sync(db, data):
    """Ingest changed files within the caller's transaction."""
    ptr = json.loads((data / "release.json").read_bytes())
    manifest = json.loads((data / ptr["manifest"]).read_bytes())
    files = manifest["files"]
    banks = sorted(k for k in files if k.startswith("banks/"))
    if len(banks) != 18 or manifest["release_id"] != ptr["release_id"]:
        raise ValueError("Incomplete release manifest")
    db.execute("create table if not exists audit(id text primary key, fingerprint text, due real, note text)")
    db.execute("""create table if not exists activity(
        id text primary key, bank text, ordinal integer, url text, fingerprint text,
        row_json text, detail_hash text, detail_blob blob, signals text, explicit integer,
        pending_fields text)""")
    db.execute("create table if not exists shard(path text primary key, sha text)")
    db.execute("create table if not exists indexed_release(id text)")
    known = dict(db.execute("select path,sha from shard"))
    for bank in banks:
        if known.get(bank) == files[bank]:
            # A detail can change independently of the corresponding bank summary.
            cached = db.execute("select id,ordinal,detail_hash from activity where bank=?", (bank,))
            changes = [(json.loads(db.execute("select row_json from activity where id=?", (key,)).fetchone()[0]), pos) for key,pos,sha in cached
                       if files.get('activities/'+key+'.json') != sha]
        else:
            rows = json.loads(checked(data / bank, files[bank]))["activities"]
            changes = [(row,pos) for pos,row in enumerate(rows)]
            ids = {row["id"] for row in rows}
            if len(ids) != len(rows):
                raise ValueError("Duplicate activity in " + bank)
            for (key,) in db.execute("select id from activity where bank=?", (bank,)).fetchall():
                if key not in ids:
                    db.execute("delete from activity where id=?", (key,))
        for row,pos in changes:
            key = row["id"]
            ref = row["detail_ref"]
            if ref != 'activities/'+key+'.json' or bank != 'banks/'+row['bank_id']+'.json':
                raise ValueError("Mismatched identity " + key)
            sha = files[ref]
            row_json = json.dumps(row,ensure_ascii=False)
            if db.execute("select 1 from activity where id=? and detail_hash=? and row_json=? and ordinal=? and bank=?",
                          (key,sha,row_json,pos,bank)).fetchone():
                continue
            old = db.execute("select detail_blob from activity where id=? and detail_hash=?", (key,sha)).fetchone()
            blob = old[0] if old else zlib.compress(checked(data / ref, sha), 1)
            detail = json.loads(zlib.decompress(blob))
            if detail["activity_id"] != key:
                raise ValueError("Mismatched detail " + key)
            terms = detail["terms_raw"]
            inputs = [row["title"],row["source_url"],row["official_status"],terms,
                      detail.get("source_links",[]),detail.get("source_listing")]
            fingerprint = hashed(json.dumps(inputs, ensure_ascii=False, sort_keys=True).encode())
            v = row['verification']
            pending = [f for f in ('title','registration','spend_period','reward')
                       if v.get(f) in ('listing_only','unknown')
                       and not (f=='registration' and v.get('registration_requirement')=='not_required')
                       and not (f=='reward' and v.get('benefit_types'))]
            db.execute("insert or replace into activity values (?,?,?,?,?,?,?,?,?,?,?)",
                       (key,bank,pos,urldefrag(row["source_url"])[0],fingerprint,row_json,
                        sha,blob,json.dumps([k for k,pat in SIGNALS.items() if re.search(pat,terms)]),
                        int(bool(re.search(EXPLICIT,terms))),json.dumps(pending)))
        db.execute("insert or replace into shard values (?,?)",(bank,files[bank]))
    indexed = {'activities/'+k+'.json' for k, in db.execute("select id from activity")}
    if indexed != {k for k in files if k.startswith('activities/')} or not indexed:
        raise ValueError("Activity membership differs from manifest")
    db.execute("delete from indexed_release")
    db.execute("insert into indexed_release values (?)",(ptr["release_id"],))
    return {"release":ptr["release_id"],"activities":len(indexed)}


def selection(db, shared, now, ids=(), *, allow_unavailable=False):
    groups = defaultdict(list)
    priorities = defaultdict(list)
    for key,url,fp,old,note,signals,explicit in db.execute(
            "select a.id,a.url,a.fingerprint,q.fingerprint,q.note,a.signals,a.explicit "+DUE+" order by bank,ordinal",(now,)):
        prev = json.loads(note) if note else None
        if isinstance(prev, dict) and prev.get('outcome') == 'retry' and 'requested_fields' in prev:
            prev = prev['requested_fields']
        groups[url].append(dict(id=key,fingerprint=fp,changed=fp!=old,previous=prev))
        fields = prev if isinstance(prev,list) else []
        priorities[url].append((fields, bool(set(fields).intersection(json.loads(signals))), explicit and 'reward' in fields))
    def rank(url):
        items = priorities[url]
        counts = Counter(f for fields,_,_ in items for f in fields)
        explicit = sum(v for _,_,v in items)
        promising = sum(v for _,v,_ in items) if len(items)>=2 else 0
        return (-min(explicit,8) if explicit>=2 else 0,-min(promising,8),
                -min(max(counts.values(),default=0),8),-min(len(items),8),url)
    ranked = sorted(groups,key=lambda url:(-len(groups[url]),url))
    new = [url for url in ranked if any(r['changed'] for r in groups[url])]
    new_urls = set(new)
    old = [url for url in ranked if url not in new_urls]
    selected = [min(groups,key=rank)] if shared and groups else (new[:1]+old[:1]+new[1:]+old[1:])[:3]
    if ids:
        wanted=set(ids)
        pinned={url:[r for r in rows if r['id'] in wanted] for url,rows in groups.items()}
        unavailable=wanted-{r['id'] for rows in pinned.values() for r in rows}
        if unavailable and not allow_unavailable:
            raise ValueError('Pinned activities are no longer due')
        result=dict(due_activities=sum(map(len,groups.values())),due_sources=len(groups),
                    groups=[dict(url=u,activities=g) for u,g in pinned.items() if g])
        if unavailable:
            result['unavailable']=sorted(unavailable)
        return result
    return dict(due_activities=sum(map(len,groups.values())),due_sources=len(groups),
                groups=[dict(url=url,activities=groups[url]) for url in selected])


def acknowledge(db, receipts):
    seen = set()
    for entry in receipts:
        key = entry["id"]
        row = db.execute("select fingerprint from activity where id=?", (key,)).fetchone()
        if key in seen or not row or row[0]!=entry["fingerprint"]:
            raise ValueError("Duplicate, missing or changed activity: "+key)
        seen.add(key)
        if not entry["source"].startswith("https://") or not entry["reason"].strip():
            raise ValueError("Source and reason required")
        prior = db.execute("select fingerprint,note from audit where id=?", (key,)).fetchone()
        if prior and entry.get("batch_run") and prior[0]==row[0] and json.loads(prior[1])==entry:
            continue
        days = {"verified":None,"missing":30,"retry":3}[entry["outcome"]]
        due = None if days is None else time.time()+days*86400
        db.execute("insert or replace into audit values (?,?,?,?)",
                   (key,row[0],due,json.dumps(entry,ensure_ascii=False)))
    return dict(acknowledged=len(seen))
