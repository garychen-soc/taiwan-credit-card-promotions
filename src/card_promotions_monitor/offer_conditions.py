"""Extract literal conditions from the same issuer card, dialog or offer body."""
import base64
import hashlib
import json
import re
import unicodedata
from functools import lru_cache
from html import unescape
from urllib.parse import parse_qs, urldefrag, urlsplit

from .html_tools import parse_page
from .semantics import reward_claims, reward_unit

FIELD_PATTERNS = {
    "card": re.compile(r"排除卡別|指定卡片|適用卡別|指定卡別|活動對象|適用對象|(?:持|刷|限以|使用|綁定|限)[^。；]{0,22}(?:信用卡|聯名卡|金融卡|Visa卡|御璽卡|世界卡|CUBE卡|J卡)"),
    "channel": re.compile(r"適用通路|指定[^。；]{0,8}通路[：:]|指定商店[：:]|合作商店網站|官方線上商城|活動通路|適用門市|(?:於|限|至)[^。；]{1,35}(?:門市|實體店|官網|商城|網路商店|通路|APP消費)|(?:限以|使用|綁定)(?:LINE Pay(?!\s*(?:Visa|卡))|Apple Pay)"),
    "threshold": re.compile(r"(?:單筆|累積|累計|單日|消費|分期|交易|刷卡).{0,18}(?:滿|達|每)[新臺台幣NT$\s]*[\d,]+|(?:^|[•：:，])滿[新臺台幣NT$\s]*[\d,]+(?:萬)?元"),
    "cap": re.compile(r"(?:每(?:人|戶|卡|期|月|季|筆|會員)|回饋|加碼|贈點|點數).{0,22}(?:上限|最高回饋|最多可得).{0,15}[\d,]+|上限[新台臺幣NT＄$\s]*[\d,]+|(?:每戶|每卡|每人).{0,14}限(?:回饋|領取|獲贈)[一二三四五乙\d]"),
    "discount": re.compile(r"(?:享|打|優惠價|平日|假日|折扣)[^。；]{0,10}\d(?:\.\d+)?折|(?:現折|折扣碼).{0,10}\d+[%％]"),
}
NON_BENEFIT = re.compile(r"例如|舉例|試算|範例|假設|抽獎|抽出|有機會|中獎|抽[中送]|利率|保額|旅平險|違約|手續費|最低應繳|折抵上限|團費.{0,8}以上")
STOP = re.compile(r"你可能也喜歡|推薦其他活動|其他推薦活動|謹慎理財|循環信用利率")
REWARD = re.compile(r"(?:刷卡金\s*(?:NT\$)?\s*[\d,]+|(?:NT\$)?\s*[\d,]+\s*(?:元)?\s*刷卡金)|(?:回饋|刷卡金|LINE POINTS|紅利點|現金回饋).{0,12}\d[\d,.]*(?:[%％]|元|點)|\d[\d,.]*\s*(?:[%％]|元|點)\s*(?:現金|刷卡金|回饋|LINE POINTS|OPENPOINT|小樹點)|(?:贈|送)\s*(?:新臺幣|NT\$)?[\d,]+(?:元刷卡金|點)" , re.I)


def bind_ctbc(rows):
    from .cache import source_fingerprint
    from .documents import receipt_for, read_captured
    from .extractors import _class_text, _ctbc_card_blocks
    from .source_scope import ContainerParser
    pages = {}
    for row in rows:
        if row.get("source_extraction"):
            continue
        url, anchor = urldefrag(row["source_url"])
        if url not in pages:
            receipt = receipt_for(url)
            html = read_captured(receipt) if receipt else ""
            cards = {source_fingerprint("ctbc", b): b for b in _ctbc_card_blocks(html)}
            parser = ContainerParser(lambda tag, attrs: "lightbox" in attrs.get("class", "").split() and bool(attrs.get("id")))
            parser.feed(html)
            dialogs = {}
            for fragment in parser.fragments:
                key = re.search(r'\bid="([^"]+)"', fragment.partition(">")[0])
                if key:
                    dialogs[key[1]] = parse_page(fragment, url).text
            pages[url] = receipt, cards, dialogs
        receipt, cards, dialogs = pages[url]
        block = cards.get(row.get("source_fingerprint"))
        if not block:
            continue
        title = _class_text(block,"sr-only")
        if not title:
            alt = re.search(r'<img[^>]+alt="([^"]+)"', block, re.I)
            title = unescape(alt[1]).strip() if alt else ""
        period = _class_text(block,"card__date")
        main = _class_text(block,"card__main")
        body = _class_text(block,"card__text")
        dialog = dialogs.get(anchor,"")
        if title != row["title"] or not period:
            continue
        text = "\n".join(filter(None,[title,period,main,body,dialog]))
        row.update(terms_raw=text, source_document=receipt, source_headings=[],
                   source_extraction={"method":"issuer_card","document":receipt,"text":text,
                   "card_title":title,"period":period,"headline":main,"dialog":anchor if dialog else "",
                   "review":{"no_expand":True,"period_excerpt":period,"reward_excerpts":[main]}})


@lru_cache(maxsize=1)
def poster_reviews():
    from .image_terms import ROOT
    return json.loads((ROOT / "config/source_poster_reviews.json").read_text())


def bind_tcb(rows):
    """Bind the current API poster to the exact image and reviewed transcript."""
    from .documents import receipt_for, read_captured
    from .image_terms import ROOT, normalize
    policies = json.loads((ROOT / "config/source_document_reviews.json").read_text())
    for row in rows:
        key = parse_qs(urlsplit(row["source_url"]).query).get("ID", [""])[0]
        policy = policies.get(row["id"], {})
        if not key.isdigit():
            continue
        api = "https://www.tcbbank.com.tw/WWWAPI/api/Promotion/Info?ID=" + key
        receipt = receipt_for(api)
        if not receipt:
            continue
        records = json.loads(read_captured(receipt)).get("row", [])
        if len(records) != 1 or str(records[0].get("PromotionKey")) != key:
            continue
        image_hash = hashlib.sha256(base64.b64decode(records[0]["Image"], validate=True)).hexdigest()
        transcript = ROOT / "data/source_ocr" / (image_hash + ".json")
        policy = poster_reviews().get(image_hash, policy)
        if policy.get("offer_id", row["id"]) != row["id"] or image_hash != policy.get("image_hash") or not transcript.is_file():
            continue
        content = transcript.read_bytes()
        record = json.loads(content)
        text = normalize(record["text"])
        text_hash = hashlib.sha256(text.encode()).hexdigest()
        if record["image_sha256"] != image_hash or policy.get("ocr_text_hash", policy["text_hash"]) != text_hash:
            continue
        original = text
        text = policy.get("reviewed_transcript", original)
        text_hash = hashlib.sha256(text.encode()).hexdigest()
        ocr_hash = hashlib.sha256(content).hexdigest()
        row.update(terms_raw=text, source_document=receipt, last_detail_checked_at=receipt["fetched_at"],
                   source_extraction={"method": "api_image_ocr", "text": text, "text_hash": text_hash,
                   "api_url": api, "image_sha256": image_hash, "ocr_sha256": ocr_hash, "document": receipt,
                   "documents": [{"url": row["source_url"], "image_sha256": image_hash,
                                  "ocr_sha256": ocr_hash, "text": original}]})


@lru_cache(maxsize=1)
def campaign_revisions():
    from .image_terms import ROOT
    return json.loads((ROOT / "config/source_campaign_revisions.json").read_text())


def reviewed_revision(row, status):
    """Replay a revised campaign only against its reviewed issuer response."""
    from .documents import read_captured
    from .v2 import compile_offer, digest
    spec = campaign_revisions().get(row["id"])
    if not spec or status == "failed" or spec["url"] != row["source_url"]:
        return None
    receipt = row.get("source_document", {})
    if spec.get("document_hash"):
        if receipt.get("content_hash") != spec["document_hash"]:
            return None
        original = parse_page(read_captured(receipt), spec["url"]).text
    else:
        original = row["terms_raw"]
        if digest(original) != spec["raw_hash"]:
            return None
    sections = spec["sections"]
    if not all(part in original for part in sections):
        return None
    period = spec.get("period", "")
    if period and period not in original:
        return None
    review = {"scope": spec["scope"], "summary": spec["summary"], "no_expand": True,
              "suppress_reward": not spec.get("reward"), "reward_excerpts": spec.get("reward", [])}
    if period:
        review["period_excerpt"] = period
    # Partner card rights and restaurant benefits have separate validity periods.
    primary = sections[:spec.get("primary_count", 1 if row["bank_id"] == "taishin" else len(sections))]
    raw = "\n".join(filter(None, [spec["title"], period, *primary]))
    candidate = dict(row, title=spec["title"], terms_raw=raw, start_date="", end_date=None,
                     source_extraction={"method": "reviewed_revision", "review": review,
                                        "sections": sections, "document": receipt})
    result = compile_offer(candidate, source_status=status)
    result["verification"]["title"] = "supported"
    return result


@lru_cache(maxsize=256)
def fubon_header(content_hash, url):
    from .documents import read_captured
    from .extractors import _class_text
    body = read_captured({"content_hash": content_hash})
    return _class_text(body, "detail-title"), _class_text(body, "detail-date")


def fubon_purchase_period(item):
    from .v2 import DATE_RANGE, labelled_periods
    if item["bank_id"] != "taipei_fubon" or item.get("parent_activity_id"):
        return ""
    doc = item.get("source_document", {})
    if not doc.get("content_hash") or doc.get("url") != item["source_url"]:
        return ""
    title, period = fubon_header(doc["content_hash"], doc["url"])
    raw = item["terms_raw"]
    if title != item["title"] or not re.fullmatch(DATE_RANGE, period) or period not in raw:
        return ""
    if re.search(r"申辦|核卡|首刷|預訂期間|入住期間|出發期間|各館別|分檔|各檔期", raw[:1600]):
        return ""
    if not re.search(r"消費|分期滿|刷卡滿|持卡.{0,20}享", raw[:1200]):
        return ""
    if any(m[1] != period for m in labelled_periods(raw)):
        return ""
    return period


def condition_lines(item):
    from .v2 import scoped_derivation_text
    raw = scoped_derivation_text(item["terms_raw"], item["title"])
    raw = STOP.split(raw, maxsplit=1)[0]
    if item["bank_id"] == "dbs":
        first = raw.splitlines()[0] if raw else ""
        if item["title"] in first and "信用卡優惠" in first:
            yield first
    if raw.startswith("\ufeff") or "網站導覽" in raw[:1500] or "網銀登入" in raw[:300]:
        # Skip unrelated navigation. Keep only the identified campaign body.
        title = item["title"]
        positions = [m.end() for m in re.finditer(re.escape(title),raw) if m.start()<9000]
        anchor = re.search(r"(?:活動期間|優惠期間)[：:\s]*(?:20\d{2}|1\d{2})[/.年]",raw)
        if anchor:
            raw = raw[anchor.start():]
        elif positions:
            raw = raw[positions[-1]:]
        else:
            return
    if item.get("parent_activity_id") and item.get("source_extraction",{}).get("method") == "text_context":
        raw = re.split(r"\n(?:注意事項|活動詳情|其他優惠|立即推薦|同場加映)(?:\s*\n|$)",raw, maxsplit=1)[0]
    if item["bank_id"] == "kgi":
        for tier in re.finditer(r"交易方式\n刷卡金額\n刷卡金回饋\n[^\n]+\n[\d,]+元\n[\d,.]+(?:%|元)\n登錄時間[^\n]+", raw):
            yield tier.group()
    # A native tier may put the threshold and award in consecutive cells.
    raw = re.sub(r"(單筆[^\n]{0,45}(?:滿|達)[^\n]{1,18})\n(?=(?:享|送|贈)(?:刷卡金|NT\$|新臺幣|[0-9]))",r"\1␟",raw)
    raw = re.sub(r"((?:適用卡別|適用通路|活動通路|消費門檻)[：:])\n(?=[^\n：:]{2,60}(?:\n|$))", r"\1␟", raw)
    for sentence in re.split(r"[。\n]", raw):
        sentence = sentence.strip().replace("␟","\n")
        if sentence.endswith(("：", ":")):
            continue
        if not 3 <= len(sentence) <= 500 or NON_BENEFIT.search(sentence):
            continue
        yield sentence


def enrich_conditions(item):
    from .v2 import evidence
    fields = item["verification"]
    extraction = item["source_extraction"]
    if extraction.get("method") == "unresolved_scope" or set(fields["issues"]) & {"missing_source_text","incomplete_terms_text","source_incomplete"}:
        return
    offer = item["offer_v2"]
    raw = item["terms_raw"]
    rows, rules, seen = [], [], set()
    for line in condition_lines(item):
        if line in seen:
            continue
        seen.add(line)
        labels = [k for k,p in FIELD_PATTERNS.items() if p.search(line)]
        if extraction.get("method") == "issuer_card" and line == extraction.get("card_title"):
            labels.append("channel")
        if item["bank_id"] == "dbs" and item["title"] in line and "信用卡優惠" in line:
            labels.append("channel")
        # A tier retains its complete condition sentence. Exclude redemption,
        # gift certificates, quotas and examples from cash-equivalent rankings.
        if item["bank_id"] == "kgi" and line.startswith("交易方式\n刷卡金額\n刷卡金回饋\n"):
            claims = reward_claims(line)
            labels.append("threshold")
        else:
            claims = []
        native_tier = "\n" in line and FIELD_PATTERNS["threshold"].search(line)
        if not extraction.get("review", {}).get("suppress_reward") and (fields["scope"] == "supported" or native_tier) and (REWARD.search(line) or native_tier) and not re.search(r"兌換|折抵|禮券|折價券|購物金|抵用券|贈品|抽|團費比例|分期利息|不得與|不可與|不能與|無法與|不得同|不可同|不得併|不可併|不予回饋|恕不|活動詳情|限量.{0,12}萬點",line):
            for c in reward_claims(line):
                if not (REWARD.search(c["context"]) or native_tier and re.search(r"(?:享(?:NT\$)?[\d,]+刷卡金|(?:送|贈)刷卡金\s*(?:NT\$)?[\d,]+)",c["context"])):
                    continue
                if c["kind"] == "amount" and not re.search(r"刷卡金|現金回饋|點|POINT",c["context"],re.I):
                    continue
                claims.append(c)
        if claims:
            labels.append("reward")
        if not labels:
            continue
        proof = evidence(raw,line,"offer_condition",item["source_url"])
        if not proof:
            continue
        rows.append({"fields":labels,"evidence_id":proof["id"]})
        offer["evidence"].append(proof)
        for c in claims:
            rules.append({"kind":c["kind"],"value":c["value"],"conditions":line,
                          "unit":reward_unit(c),"evidence_id":proof["id"]})
    offer["condition_clauses"] = rows
    if fields["reward"] != "supported" and rules:
        # A single sentence mixing units cannot establish a comparable amount.
        rules = [r for r in rules if r["unit"] == reward_unit({"kind":r["kind"],"context":r["conditions"]})]
        if not rules:
            return
        offer["reward_rules"] = rules
        item["max_reward_percent"] = max((r["value"] for r in rules if r["kind"]=="percent"),default=None)
        parity = bool(re.search(r"1\s*點\s*[=＝]\s*(?:新[臺台]幣)?\s*1\s*元|一點等同於一元",raw))
        item["max_reward_amount_twd"] = max((r["value"] for r in rules if r["kind"]=="amount" and
                                             (r["unit"]=="TWD" or parity and r["unit"]=="points")),default=None)
        fields["reward"] = "supported"
        percent = item["max_reward_percent"]
        fields["reward_rate_unit"] = "points" if any(r["kind"]=="percent" and re.search(r"點|POINT|幣",r["conditions"],re.I) for r in rules) else "cash_equivalent"
        fields["point_value_confirmed"] = parity
        # Present the actual condition rather than adding rates from different tiers.
        best = next((r for r in rules if r["kind"]=="percent" and r["value"]==percent),rules[0])
        item["reward_label"] = best["conditions"] if len(best["conditions"])<=180 else "依各級距（展開查看回饋數值與條件）"
        if item["summary"].startswith("回饋資格、門檻及上限待核對"):
            item["summary"] = best["conditions"]
        item["high_return"] = bool((item["max_reward_amount_twd"] or 0)>=500 or (percent or 0)>=10 and fields["reward_rate_unit"]=="cash_equivalent")


@lru_cache(maxsize=256)
def _source_labels(content_hash, url):
    from .documents import read_captured
    body = read_captured({"content_hash": content_hash})
    if not body or not body.lstrip().startswith("<"):
        return ()
    page = parse_page(body, url)
    return tuple(dict.fromkeys([page.title, *page.heading_records,
                                 *(a["text"] for a in page.links)]))


def match_source_title(item):
    from .documents import receipt_for
    fields = item["verification"]
    if re.fullmatch(r"活動(?:期間|[一二三四五六七八九十0-9]+)|優惠內容|注意事項", item["title"]):
        merchant = item.get("merchant", "")
        if merchant and merchant != item["title"] and merchant in item.get("source_headings", []):
            item["title"] = item["offer_v2"]["title"] = merchant + "｜" + item["title"]
            item["offer_v2"]["title_source"] = {"quote": merchant, "url": item["source_url"],
                                                "content_hash": item.get("source_document", {}).get("content_hash")}
            fields["title"] = "supported"
    if fields["title"] == "supported":
        return
    def clean(s):
        return re.sub(r"[\s｜|]", "", unicodedata.normalize("NFKC", s)).casefold()
    title = clean(item["title"])
    if len(title)<2:
        return
    for receipt in (item.get("source_document"),receipt_for(urldefrag(item["source_url"])[0]),
                    receipt_for(urldefrag(item.get("source_entry_url",""))[0])):
        if not receipt or receipt.get("status_code")!=200:
            continue
        labels = _source_labels(receipt["content_hash"],receipt["url"])
        for label in labels:
            actual = clean(label)
            if actual == title or actual.startswith(title) and actual[len(title):].lstrip("-－【】|") == clean(item["bank_name"]):
                fields["title"] = "supported"
                item["offer_v2"]["title_source"] = {"quote":label,"url":receipt["url"],"content_hash":receipt["content_hash"]}
                return
