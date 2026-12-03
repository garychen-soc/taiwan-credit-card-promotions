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
from .semantics import issuer_cash_tiers, reward_claims, reward_unit

FIELD_PATTERNS = {
    "card": re.compile(r"活動卡別|排除卡別|指定卡片|指定卡別|全卡友|信用卡正卡持卡人|限正卡|正、附卡|適用卡別|指定卡別|活動對象|適用對象|(?:持|刷|限以|使用|綁定|限)[^。；]{0,22}(?:信用卡|聯名卡|金融卡|Visa卡|御璽卡|世界卡|CUBE卡|J卡)"),
    "channel": re.compile(r"適用通路|指定[^。；]{0,8}通路[：:]|指定商店[：:]|指定(?:網站|門市|平台)|(?:持|刷)[^。；]{0,18}卡於[^。；]{2,25}(?:全站|消費)|合作商店網站|官方線上商城|活動通路|活動地點|適用門市|(?:於|限|至)[^。；]{1,35}(?:門市|實體店|官網|商城|網路商店|通路|APP消費)|(?:限以|使用|綁定)(?:LINE Pay(?!\s*(?:Visa|卡))|Apple Pay)"),
    "threshold": re.compile(r"單筆交易結帳金額.{0,10}滿新臺幣.{0,8}[\d,]+元|消費門檻\s+[\d,]+|不限金額|(?:單筆|累積|累計|單日|消費|分期|交易|刷卡|保費).{0,18}(?:滿|達|每)[新臺台幣NT$\s]*[\d,]+|(?:^|[•：:，])滿[新臺台幣NT$\s]*[\d,]+(?:萬)?元"),
    "cap": re.compile(r"每(?:用戶|會員|戶|人|卡)限回饋[一二三四五乙\d]+次|回饋上限\s*\(元\)\s*[\d,]+|(?:每(?:人|戶|卡|期|月|季|筆|會員)|回饋|加碼|贈點|點數).{0,22}(?:上限|最高回饋|最多可得).{0,15}[\d,]+|回饋無上限|每(?:卡|人|戶|月|桌|筆|季)[^。；]{0,15}(?:限贈|限領|限享|最多)[一二三四五乙\d]|上限[新台臺幣NT＄$\s]*[\d,]+|(?:每戶|每卡|每人).{0,14}限(?:回饋|領取|獲贈)[一二三四五乙\d]"),
    "discount": re.compile(r"(?:享|打|優惠價|平日|假日|折扣)[^。；]{0,10}\d(?:\.\d+)?折|(?:現折|折扣碼).{0,10}\d+[%％]"),
}
NON_BENEFIT = re.compile(r"例如|舉例|試算|範例|假設|抽獎|抽出|有機會|中獎|抽[中送]|利率|保額|旅平險|違約|手續費|最低應繳|折抵上限|團費.{0,8}以上")
STOP = re.compile(r"優惠總覽與更多服務|你可能也喜歡|推薦其他活動|其他推薦活動|謹慎理財|循環信用利率")
REWARD = re.compile(r"(?:(?:贈|享)(?:環保綠點|紅利點數|寶雅會員點數|粉獅幣)\s*[\d,]+點|[\d,.]+\s*(?:[%％]\s*)?(?:全點|mo幣|mo點|P幣|蝦幣)(?:回饋)?|刷卡金\s*(?:NT\$)?\s*[\d,]+|(?:NT\$)?\s*[\d,]+\s*(?:元)?\s*刷卡金)|(?:回饋|刷卡金|LINE POINTS|紅利點|現金回饋).{0,12}\d[\d,.]*(?:[%％]|元|點)|\d[\d,.]*\s*(?:[%％]|元|點)\s*(?:現金|刷卡金|回饋|LINE POINTS|OPENPOINT|小樹點)|(?:贈|送|享)\s*(?:新臺幣|NT\$)?[\d,]+(?:元刷卡金|點(?:玉山e point|小樹點)?)" , re.I)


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
        if not receipt.get("content_hash"):
            return None
        original = parse_page(read_captured(receipt), spec["url"]).text
        if receipt["content_hash"] != spec["document_hash"] and digest(original) != spec.get("page_text_sha256"):
            return None
    else:
        original = row["terms_raw"]
        previous = row.get("source_extraction", {})
        if previous.get("method") == "reviewed_revision" and previous.get("sections") == spec["sections"]:
            primary = spec["sections"][:spec.get("primary_count", len(spec["sections"]))]
            rendered = "\n".join(filter(None, [spec["title"], spec.get("period"), *primary]))
            if original == rendered and spec.get("captured_text"):
                original = spec["captured_text"]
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


def condition_lines(item, *, include_other_benefits=False):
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
    if item.get("source_extraction", {}).get("method") == "native_table":
        for cell in re.finditer(r"(?:交易類型\n[^\n]+\n消費門檻\n[\d,]+|回饋上限\n\(元\)\n[\d,]+|活動對象\n[^\n]+)", raw):
            yield cell.group()
    if item["bank_id"] == "kgi":
        for tier in re.finditer(r"交易方式\n刷卡金額\n刷卡金回饋\n[^\n]+\n[\d,]+元\n[\d,.]+(?:%|元)\n登錄時間[^\n]+", raw):
            yield tier.group()
    for match in re.finditer(r"(?:單筆|累積)[^\n。]{0,40}(?:滿|達)[^\n。]{1,24}\n[\d,]+\s*(?:元刷卡金|點小樹點)", raw):
        yield match[0]
    # A native tier may put the threshold and award in consecutive cells.
    raw = re.sub(r"(單筆[^\n]{0,45}(?:滿|達)[^\n]{1,18})\n(?=(?:享|送|贈)(?:刷卡金|NT\$|新臺幣|[0-9]))",r"\1␟",raw)
    raw = re.sub(r"((?:活動卡別|適用卡別|指定卡別|適用通路|活動通路|消費門檻)[：:]?)\n(?=[^\n：:]{2,60}(?:\n|$))", r"\1␟", raw)
    for sentence in re.split(r"[。\n]", raw):
        sentence = sentence.strip().replace("␟","\n")
        if sentence.endswith(("：", ":")):
            continue
        if not 3 <= len(sentence) <= 500 or (not include_other_benefits and NON_BENEFIT.search(sentence)):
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
        if extraction.get("method") == "native_table" and line == raw.splitlines()[0]:
            labels.append("channel")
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
        if extraction.get("method") != "image_ocr" and not extraction.get("review", {}).get("suppress_reward") and (fields["scope"] == "supported" or native_tier) and (REWARD.search(line) or native_tier) and not re.search(r"兌換|折抵|禮券|折價券|購物金|抵用券|贈品|抽|團費比例|分期利息|不得與|不可與|不能與|無法與|不得同|不可同|不得併|不可併|不予回饋|恕不|活動詳情|限量.{0,12}萬點",line):
            for c in reward_claims(line):
                if not (REWARD.search(c["context"]) or native_tier and re.search(r"(?:享(?:NT\$)?[\d,]+刷卡金|(?:送|贈)刷卡金\s*(?:NT\$)?[\d,]+)",c["context"])):
                    continue
                if c["kind"] == "amount" and not re.search(r"刷卡金|現金回饋|點|POINT|mo幣|mo點|P幣|蝦幣",c["context"],re.I):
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
    if fields["scope"] == "supported" and not extraction.get("review", {}).get("suppress_reward"):
        for block, tier, number, _ in issuer_cash_tiers(raw, item["bank_id"]):
            amount = int(number.replace(",", ""))
            proof = evidence(raw, block, "offer_condition", item["source_url"])
            if proof["id"] not in {row["evidence_id"] for row in rows}:
                offer["evidence"].append(proof)
                rows.append({"fields":["threshold","reward"], "evidence_id":proof["id"]})
            rules.append({"kind":"amount", "value":amount, "unit":"TWD",
                          "conditions":tier, "evidence_id":proof["id"]})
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
        if best["kind"] == "amount" and best["conditions"].count("\n") and "刷卡金" not in best["conditions"]:
            item["reward_label"] = "刷卡金依級距，最高 NT$" + format(item["max_reward_amount_twd"] or 0, ",") if best["unit"] == "TWD" else item["reward_label"]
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
    # A parent title and its own first heading may differ only in numbering,
    # brackets and spacing. Retain the actual source wording in the evidence.
    first = next((s.strip() for s in item["terms_raw"].splitlines() if s.strip()), "")
    child = item["title"].rsplit("｜", 1)[-1]
    def heading_key(value):
        return re.sub(r"[\s【】〖〗「」：:、・｜|]+", "", unicodedata.normalize("NFKC",value)).casefold()
    def confirm(label, receipt):
        fields["title"] = "supported"
        item["offer_v2"]["title_source"] = {"quote": label, "url": receipt["url"], "content_hash": receipt["content_hash"]}
    document = item.get("source_document", {})
    if document.get("content_hash") and document.get("url") == urldefrag(item["source_url"])[0]:
        key = heading_key(child)
        if item.get("parent_activity_id") and fields["scope"] == "supported" and len(key) >= 6:
            # A split offer may begin with the shared dates before its numbered heading.
            local_lines = item["terms_raw"].splitlines()[:4]
            from .documents import read_captured
            label = next((line for line in local_lines if heading_key(line) == key), "")
            if label and heading_key(label) in heading_key(parse_page(read_captured(document), document["url"]).text):
                confirm(label, document)
                return
        if len(key) >= 4 and (heading_key(first) == key or (first.startswith(("【", "〖")) and heading_key(re.split("[】〗]",first,1)[0]) == key)):
            confirm(first, document)
            return
        if not item.get("parent_activity_id") and item["bank_id"] in {"kgi","scsb","megabank","cathay","taishin"}:
            from .documents import read_captured
            body = read_captured(document)
            meta = re.search(r'<meta\s+property=["\']og:title["\']\s+content=["\']([^"\']+)',body,re.I)
            actual = unescape(meta[1]).strip() if meta else ""
            if not actual and item["bank_id"] == "scsb":
                actual = issuer_header("scsb", document["content_hash"],document["url"])[0]
            if (6 <= len(actual) <= 125 and any(word in actual for word in ("消費","回饋","購","刷","優惠","享","加碼","登錄","滿額")) and
                    not re.search(r"官方網站|優惠總覽|處處為您著想|優惠一覽",actual)):
                item["title"] = item["offer_v2"]["title"] = actual
                confirm(actual, document)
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


NONCASH = {
    "lottery": re.compile(r"(?:可|享|獲得|參加|參與|即可|還能|再|登錄|消費|滿額|刷卡|有機會)抽(?:獎|中|出|取|得|送|[0-9萬千百萬元刷旅機住])|抽獎(?:機會|資格)|(?:每月|每週|將|隨機)抽出"),
    "installment": re.compile(r"(?:分期.{0,18}(?:優惠利率|零利率|0\s*[%％]?\s*利率|免息)|(?:[0-9０-９]+期|分[0-9０-９]+期).{0,7}(?:零利率|0\s*[%％]?\s*利率|免息))"),
    "voucher": re.compile(r"(?:領|送|贈|享|獲得|兌換|現折|回饋).{0,26}(?:優惠券|即享券|抵用券|折價券|禮券|購物金|折抵金|數位券)"),
    "gift": re.compile(r"(?:贈|送|換領|享)(?:送|得)?[^，。；]{2,38}(?:乙|一|1)(?:份|組|只|個|盒|杯|瓶|件|包|支)|(?:贈|送)[^，。；]{1,16}(?:行李箱|行李束帶|摺疊購物車|保溫杯|旅行組|便當盒|炸雞年糕|咖啡乙杯|收納袋)"),
}
NEGATIVE = re.compile(r"總費用年百分率|試算|範例|舉例|例如|不得要求|無法兌換|不可兌換|不予贈送|不享|恕不|不適用.{0,12}(?:分期|抽獎|贈品)|贈品.{0,8}(?:寄送|寄出|發放|圖示|更換|保固)")
TIMING = re.compile(r"(?:登錄|登記|報名)(?:時間|期間|日期)|(?:開始|開放|完成)(?:活動)?登錄|(?:免|無須|無需|毋須)登錄")
SPENDING = re.compile(r"(?:消費|刷卡|活動|優惠)(?:期間|日期)|檔期\s*[0-9一二三]|(?:前|起)於.{0,30}(?:消費|刷卡)")
DATE_CLUE = re.compile(r"(?:20\d\d|1\d\d)[年/.-]|\d{1,2}月\d{1,2}日|每(?:月|週|星期)|消費當月|即日起")


def classify_source_terms(item):
    """Retain conditional benefits and partial schedules without inferring cash or a reminder."""
    from .v2 import evidence
    v, offer = item["verification"], item["offer_v2"]
    issues = set(v["issues"])
    blocked = bool(issues & {"missing_source_text", "incomplete_terms_text", "source_incomplete"})
    clauses = offer.setdefault("condition_clauses", [])
    reviewed_kind = v.get("benefit_kind")
    kinds = {reviewed_kind} if reviewed_kind in NONCASH else set()
    if reviewed_kind in {"cash", "points"} and not blocked:
        kinds.add("cashback" if reviewed_kind == "cash" else "points")
    if not blocked and item["source_extraction"].get("method") != "unresolved_scope":
        existing = {r["evidence_id"]:r for r in clauses}
        for line in dict.fromkeys(condition_lines(item, include_other_benefits=True)):
            labels = [k for k,pattern in NONCASH.items() if pattern.search(line)] if not NEGATIVE.search(line) else []
            if reviewed_kind in {"voucher", "lottery"}:
                labels = [k for k in labels if k not in NONCASH or k == reviewed_kind]
            if "voucher" in labels or "lottery" in labels or re.search(r"刷卡金|紅利點|現金回饋|數位券|折價券|抵用券|贈點|e point|[%％]回饋|分期0利率",line,re.I):
                labels = [k for k in labels if k != "gift"]
            if v["spend_period"] == "unknown" and SPENDING.search(line) and DATE_CLUE.search(line):
                labels.append("period_scope")
            if v["registration"] != "supported" and TIMING.search(line) and (DATE_CLUE.search(line) or "免登錄" in line):
                labels.append("registration_scope")
            if "discount" not in labels and not NEGATIVE.search(line) and re.search(r"(?:享|現省|立減|現折|可享)(?:房價|票價)?[新臺台幣NT＄$\s]*[\d,.]+(?:[%％]|元)(?:\s*/\s*間)?\s*折扣|(?:享|最高|指定房型|第二件|優惠價).{0,10}\d(?:\.\d+)?折|(?:現折|結帳折抵|輸入折扣碼).{0,12}[\d,]+元|買[一1]送[一1]",line):
                labels.append("discount")
            if v["scope"] == "supported" and not NEGATIVE.search(line) and not re.search(r"抽獎|中獎|抽出|不得|不予|不提供|恕不|不可|取消", line):
                if re.search(r"(?:可獲得|即享|即可享|享限量|可享|可得|享有|贈送|獲贈|加贈|贈)(?:最高|額外)?(?:[\d,.]+(?:[%％]|元|點))?(?:刷卡金|現金回饋)", line):
                    labels.append("cashback")
                if re.search(r"(?:專案價|優惠價|卡友價)[新臺台幣NT＄$：:\s]*[\d,]+元", line):
                    labels.append("special_price")
                if re.search(r"(?:贈|送|可獲得|享限量|回饋)(?:最高)?[\s\d,.]*(?:點)?(?:粉獅幣|燦坤K幣|P幣|蝦幣|LINE POINTS|玉山e point)|可享寶雅會員點數[\d,]+點", line, re.I):
                    labels.append("points")
            if not labels:
                continue
            proof = evidence(item["terms_raw"],line,"offer_condition",item["source_url"])
            if not proof:
                continue
            kinds.update(k for k in labels if k in NONCASH or k in {"cashback", "points", "special_price"})
            if proof["id"] in existing:
                record = existing[proof["id"]]
                record["fields"] = list(dict.fromkeys([*record["fields"], *labels]))
            else:
                record = {"fields":labels,"evidence_id":proof["id"]}
                existing[proof["id"]] = record
                clauses.append(record)
                offer["evidence"].append(proof)
    if any("discount" in clause["fields"] for clause in clauses) or reviewed_kind == "discount":
        kinds.add("discount")
    v["benefit_types"] = sorted(kinds)
    labels = {k for clause in clauses for k in clause["fields"]}
    reason = ("本次來源僅能核對清單或部分條款。" if blocked else
              "同頁有多個方案，須依各方案分別認定。" if v["scope"] != "supported" else
              "目前取得的本方案條款未能確認此欄。")
    notes = {}
    if v["title"] != "supported":
        notes["title"] = "僅有清單名稱，明細未找到可對應本方案的標題。"
    if v["registration"] != "supported":
        notes["registration"] = ("依明細所列登錄條件，尚未確認完整開放時段。" if "registration_scope" in labels else
                                 "條款明列免登錄。" if v["registration_requirement"] == "not_required" else
                                 "此服務不適用活動登錄。" if v["registration_requirement"] == "not_applicable" else
                                 "尚未找到對應本項優惠的開放日期與時刻。")
    if v["spend_period"] == "unknown":
        notes["spend_period"] = ("原文含檔期或日期限制，尚未確認單一消費起訖。" if "period_scope" in labels else v.get("period_note") or reason)
    if v["reward"] != "supported":
        notes["reward"] = ("已列出可確認的優惠形式；現金或點數回饋數值尚無單獨依據。" if kinds or "discount" in labels else reason)
    if any(k not in labels for k in ("card","channel","threshold","cap")):
        notes["conditions"] = reason
    v["review_notes"] = notes


@lru_cache(maxsize=512)
def issuer_header(bank, content_hash, url):
    from .documents import read_captured
    from .extractors import _class_text
    html = read_captured({"content_hash":content_hash})
    if bank == "megabank":
        return _class_text(html,"c-unitHeader__title"), _class_text(html,"c-unitHeader__date")
    if bank == "scsb" and "/hotPage/" in url:
        inner = html.partition('class="inner-kv-item"')[2][:2400]
        return _class_text(inner,"title"), _class_text(inner,"date")
    return "", ""


def bind_issuer_header(item):
    from .v2 import DATE_RANGE
    doc = item.get("source_document", {})
    if (item["bank_id"] not in {"megabank","scsb"} or item.get("parent_activity_id") or
            item.get("source_extraction") or not doc.get("content_hash") or doc.get("url") != item["source_url"]):
        return ""
    title, label = issuer_header(item["bank_id"],doc["content_hash"],doc["url"])
    if not title or not label:
        return ""
    raw = item["terms_raw"]
    if title != item["title"] and title not in item.get("source_headings", []):
        return ""
    if re.search(r"新戶|申辦|入住|預訂|抽獎|核卡|投保期間",title) or not re.search(r"消費|繳費|刷卡|繳學費|刷上海卡",raw):
        return ""
    period = re.fullmatch(r"(?:活動期間[：:]\s*)?("+DATE_RANGE+r")",label)
    if not period:
        return ""
    if label not in raw:
        item["terms_raw"] = label + "\n" + raw
    return period[1]


@lru_cache(maxsize=1)
def partner_plans():
    from .image_terms import ROOT
    return json.loads((ROOT / "config/issuer_partner_terms.json").read_text())


def bind_partners(rows):
    """Use publisher clauses only for links present in the issuer's current listing."""
    from .documents import receipt_for, read_captured
    from .v2 import digest
    if not rows:
        return
    listing = receipt_for(rows[0]["source_entry_url"])
    if not listing:
        return
    links = {link["url"] for link in parse_page(read_captured(listing), listing["url"]).links}
    for row in rows:
        url = row["source_url"]
        spec = partner_plans().get(url)
        doc = receipt_for(url)
        if not spec or url not in links or not doc or row.get("source_extraction"):
            continue
        page = parse_page(read_captured(doc), url)
        segments = spec["segments"]
        if not all(part in page.text for part in segments):
            continue
        text = "\n".join(segments)
        row.update(terms_raw=text, source_document=doc, last_detail_checked_at=doc["fetched_at"],
                   review_message="", source_extraction={
                       "method":"issuer_partner", "issuer_link":{"url":url, "document":listing},
                       "sources":[{"document":doc, "segments":segments}], "text":text,
                       "text_hash":digest(text), "review":spec["review"]})
