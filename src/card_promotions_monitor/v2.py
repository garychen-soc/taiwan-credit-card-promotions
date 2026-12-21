"""Evidence-bound offers and independent registration actions.

All bank adapters enter this boundary before public output. Unsupported fields
stay unknown; adapter success is never treated as a semantic verification.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import unicodedata
from copy import deepcopy
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from .html_tools import clean_inline, parse_page
from .semantics import reward_claims, reward_unit

PARSER_VERSION = "2.0.0"
EXTERNAL_REGISTRATION_HOSTS = {bank: {"www.momoshop.com.tw", "momoshop.com.tw", "www.pchome.com.tw", "ecvip.pchome.com.tw", "24h.pchome.com.tw"} for bank in ('esun','cathay')}
DATE_TOKEN = r"(?:(?:20\d{2}|1\d{2})\s*[年/.\-]\s*)?\d{1,2}\s*[月/.\-]\s*\d{1,2}(?:[ \t]*(?:日|\.))?"
WEEKDAY = r"(?:\s*[（(](?:週|星期)?[一二三四五六日天][）)])?"
DATE_RANGE = r"(?:" + DATE_TOKEN + WEEKDAY + r"\s*(?:起)?\s*[~～〜－–—至-]\s*" + DATE_TOKEN + WEEKDAY + r"|20\d{2}/\d{1,2}\s*[~～〜－–—至-]\s*(?:20\d{2}/)?\d{1,2}(?![/\d]))"
PERIOD_LABEL = r"(?:活動(?:暨登錄)?|優惠|消費|刷卡|申辦|申請|訂房|預訂|兌換)(?:期間|日期|時間)"


def labelled_periods(raw):
    return list(re.finditer(PERIOD_LABEL + r"[：:︰｜|\s]*(?:自\s*|適用\s*)?(" + DATE_RANGE + ")", raw))


def period_role(match):
    label = match.group().split(match.group(1), 1)[0]
    return "application" if re.match(r"申辦|申請", label) else "booking" if re.match(r"訂房|預訂", label) else "redemption" if label.startswith("兌換") else "spending"


def informational_service(title):
    return bool(re.search(r"Visa Account Updater服務說明|悠遊聯名卡轉換記名式申請|指定信用卡自動分期設定|刷卡即時簡訊|玉山Wallet即享券使用教學|卡友數位服務|點數兌換線上查詢|計算碳足跡|你的 iPhone 就是你的王道銀行簽帳金融卡|精選信貸專屬方案", title, re.I))


def conflicting_registration_starts(raw):
    """Do not salvage a start from an invalid literal registration interval."""
    bad = set()
    pattern = r"(20\d{2})/(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})\s*[~～至]\s*(?:(20\d{2})/)?(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})"
    for m in re.finditer(pattern, raw):
        if "登錄" not in raw[max(0, m.start()-80):m.end()+100]:
            continue
        try:
            start = datetime(*[int(m.group(i)) for i in (1,2,3,4,5)])
            end = datetime(int(m.group(6) or m.group(1)), *[int(m.group(i)) for i in (7,8,9,10)])
        except ValueError:
            continue
        if end < start and (m.group(6) or (start-end).days <= 180):
            bad.add(start.date().isoformat())
    return bad


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def action_kind(window: dict) -> str:
    return "deadline" if "截止" in str(window.get("label", "")) else "open"


def action_is_supported(window: dict) -> bool:
    return window.get("verification") == "supported"


def scoped_derivation_text(raw: str, title: str) -> str:
    """Stop a child offer before the parent appends another offer's notes."""
    raw = re.split(r"\n[★☆＊*\s]*同場加碼[★☆＊*\s]*\n", raw, maxsplit=1)[0]
    numbers = {"一": "1", "二": "2", "三": "3", "四": "4", "五": "5", "六": "6", "七": "7", "八": "8", "九": "9", "十": "10"}
    def refs(text):
        return {numbers.get(n, n) for n in re.findall(r"活動\s*([一二三四五六七八九十]|\d+)", unicodedata.normalize("NFKC", text))}
    own = refs(title.split("｜", 1)[-1])
    if len(own) != 1:
        return raw
    offset = 0
    for sentence in re.split(r"(?<=[。！？\n])|(?=※)", raw):
        references = refs(sentence)
        if len(own) == 1 and references and references != own:
            return raw[:offset]
        offset += len(sentence)
    return raw


def registration_sentences(raw: str, title: str) -> list[str]:
    scoped = scoped_derivation_text(raw, title)
    return [line for line in scoped.splitlines() if "登錄" in line or "登記" in line]


def registration_relevant(activity: dict, day: date) -> bool:
    if activity.get("official_status") in {"ended_by_official", "cancelled", "registration_closed"}:
        return False
    key = day.isoformat()
    for window in activity.get("registration_windows", []):
        if not action_is_supported(window):
            continue
        if str(window.get("end") or window.get("start") or "")[:10] >= key:
            return True
    # An unknown spending end is not evidence of indefinite registration.
    return bool(activity.get("verification", {}).get("spend_period") != "unknown" and activity.get("end_date") and activity["end_date"] >= key and activity.get("registration_required"))


def evidence(raw: str, quote: str, field: str, url: str, *, start: int | None = None) -> dict | None:
    position = raw.find(quote) if start is None else start
    if position < 0 or raw[position:position + len(quote)] != quote or not quote:
        return None
    content_hash = digest(raw)
    return {"id": digest(f"{content_hash}|{field}|{position}|{quote}")[:24],
            "field": field, "document_hash": content_hash, "url": url,
            "start": position, "end": position + len(quote), "quote": quote}


def _sections(raw: str, headings: list[str]) -> list[tuple[str, str]]:
    """Use every observed heading as a boundary, even a non-numbered offer."""
    primary = raw
    # Esun repeats its numbered offers under one final notes section. Keep the
    # main blocks once; other banks may have notes after *each* offer.
    before_notes = re.split(r"\n注意事項\s*\n", raw, maxsplit=1)[0]
    if len(set(re.findall(r"[【〖]活動[一二三四五六七八九十0-9０-９]+", before_notes))) >= 2:
        primary = before_notes
    # Worked examples refer back to real offers inside a sentence. They
    # cannot create fresh scopes, but genuine headings may follow '活動一：'
    # or another heading on the same line (First/Cathay official layouts).
    primary = re.split(r"[【〖](?:優惠這樣拿|回饋試算|試算範例)[】〗]", primary, maxsplit=1)[0]
    positions = {}
    for match in re.finditer(r"[【〖]([^】〗\n]{1,100})[】〗]([^\n【〖]{0,90})", primary):
        if match.group(1) == "活動登錄" or re.fullmatch(r"活動[一二三四五六七八九十0-9]+至活動[一二三四五六七八九十0-9]+", match.group(1)):
            continue
        if match.group(1) in {"活動地點", "活動對象", "活動內容", "活動說明", "活動細則", "活動期間", "活動辦法", "優惠內容", "優惠這樣拿"}:
            continue
        suffix = re.split(r"(?:20\d{2}|1\d{2})[年/.]\d|活動期間|※|參加本活動", match.group(2), maxsplit=1)[0]
        heading = clean_inline(match.group(1) + " " + suffix)
        # A numbered offer is a boundary even when it has no own date heading.
        # Merchant/channel lists inside an offer are not offer boundaries.
        if (match.group(1).startswith("活動") or re.search(r"限定|獨享|專屬|最高|優惠|新申辦|加碼", match.group(1))
                or re.match(r"\s*活動(?:期間|日期|時間)", primary[match.end():match.end() + 100])):
            positions[match.start()] = heading
    for heading in headings:
        if not heading or len(heading) > 100 or heading in {"注意事項", "活動詳情", "優惠內容", "活動優惠", "活動內容", "活動說明", "活動細則", "活動報名"} or heading.startswith("優惠達人"):
            continue
        for match in re.finditer(rf"(?m)^{re.escape(heading)}\s*$", primary):
            nearby = primary[match.end():match.end() + 220]
            if re.search(r"活動(?:期間|日期|時間)[：:\s]*", nearby):
                positions[match.start()] = heading
    entries = sorted(positions.items())
    blocks = []
    grouped = {}
    for index, (position, heading) in enumerate(entries):
        end = entries[index + 1][0] if index + 1 < len(entries) else len(primary)
        block = primary[position:end].strip()
        if not re.search(r"(?:回饋|優惠|刷卡|消費|享|贈)", block):
            continue
        if not (heading.startswith("活動") or re.search(r"活動(?:期間|日期|時間)[：:\s]", block)):
            continue
        normalized_heading = unicodedata.normalize("NFKC", heading)
        number = re.match(r"活動[一二三四五六七八九十0-9]+", normalized_heading)
        # Reusing '活動一' in a different section does not make it the same
        # offer. Merge only the same complete heading, not its ordinal.
        key = normalized_heading
        if key in grouped:
            position = grouped[key]
            original_heading, original_block = blocks[position]
            blocks[position] = (original_heading, original_block + "\n" + block)
        else:
            grouped[key] = len(blocks)
            blocks.append((heading, block))
    return blocks if len(blocks) >= 2 else []


def expand_offers(activity: dict) -> list[dict]:
    raw = str(activity.get("terms_raw") or "")
    extraction = activity.get("source_extraction", {})
    review = extraction.get("review", {})
    # Cached scoped children already contain their own offer plus shared notes.
    # Splitting them again would turn the registration instructions into offers.
    if extraction.get("method") == "text_context" and activity.get("parent_activity_id"):
        if activity["parent_activity_id"] != activity["id"]:
            return [activity]
        # A root can retain its original ID as one child. Its full archived
        # context still supplies the sibling sections on the next refresh.
        raw = extraction["text"]
        if digest(raw) != extraction["text_hash"]:
            raise ValueError("Archived parent terms changed: " + activity["id"])
    if review.get('no_expand'):
        return [activity]
    if review.get("sections"):
        rows = []
        for section in review["sections"]:
            item = deepcopy(activity)
            item["id"] = f"{activity['bank_id']}-{digest(activity['source_url'] + '|' + section['key'])[:12]}"
            item["parent_activity_id"] = activity["id"]
            item["title"] = activity["title"] + "｜" + section["title"]
            item["source_extraction"]["review"] = {**review, **section}
            item["source_extraction"]["review"].pop("sections", None)
            item["terms_raw"] = activity.get("source_listing", {}).get("text", "") + "\n" + extraction["text"][section["start"]:section["end"]].strip()
            if "common_start" in review:
                item["terms_raw"] += "\n" + extraction["text"][review["common_start"]:]
            item["registration_windows"] = []
            item["needs_review"] = item["review_required"] = False
            item["review_message"] = ""
            rows.append(item)
        return rows
    blocks = _sections(raw, activity.get("source_headings", []))
    if not blocks:
        return [activity]
    from .extractors import _subactivity_period, _date_from_iso
    offers = []
    # Shared period appears before the first offer. Preserve the exact quote
    # for children lacking their own period; never borrow another child's.
    first_block = raw.find(blocks[0][1].splitlines()[0])
    preamble = raw[:first_block] if first_block >= 0 else ""
    common = labelled_periods(preamble)
    if not common:
        common = list(re.finditer(r"(?m)^(" + DATE_RANGE + r")\s*$", preamble))
    common_quotes = list(dict.fromkeys(m.group() for m in common))
    original_heading = activity.get("title", "").split("｜", 1)[-1]
    for heading, block in blocks:
        item = deepcopy(activity)
        # Preserve existing IDs for an already split offer, including calendars.
        matches_original = original_heading == heading or ("｜" in activity.get("title", "") and original_heading.startswith(heading))
        if not matches_original:
            item["id"] = f"{activity['bank_id']}-{digest(activity['source_url'] + '|' + activity['id'] + '|' + heading)[:12]}"
            item["title"] = f"{activity.get('merchant') or activity['title'].split('｜')[0]}｜{heading}"
        item["parent_activity_id"] = activity.get("parent_activity_id") or activity["id"]
        item["terms_raw"] = ((common_quotes[0] + "\n") if len(common_quotes) == 1 and not labelled_periods(block) else "") + block
        if not item.get("source_extraction"):
            item["source_extraction"] = {"method": "text_context", "text": raw, "text_hash": digest(raw)}
        # Explicitly shared rules apply to every enumerated threshold. Preserve
        # eligibility, exclusions and common registration, never other headlines.
        notes = re.split(r"\n注意事項\s*\n", raw, maxsplit=1)
        if len(notes) == 2 and re.search(r"上述各活動|以上各活動", notes[1]):
            refs = re.findall(r"[【〖](活動[^】〗]+)[】〗]", notes[1])
            if not refs or all(ref == "活動登錄" or re.fullmatch(r"活動一至活動[三四五六七八九十]", ref) for ref in refs):
                item["terms_raw"] += "\n注意事項\n" + re.split(r"\n(?:你可能也喜歡|您可能也喜歡)\s*\n", notes[1], maxsplit=1)[0]
        if activity['bank_id'] == 'first':
            common_rules = re.search(r"(?m)^※\s*各門檻須分別登錄", raw)
            if common_rules and raw[common_rules.start():].strip() not in item['terms_raw']:
                item['terms_raw'] += "\n注意事項\n" + raw[common_rules.start():].strip()
        # Common conditions remain linked to the source document, not imported
        # into another offer's reward or registration fields.
        item["registration_windows"] = []
        item["registration_required"] = False
        item["activity_periods"] = []
        item["review_message"] = ""
        item["needs_review"] = False
        item["review_required"] = False
        start, end = _subactivity_period(block, _date_from_iso(activity.get("start_date")) or date.today(),
                                        _date_from_iso(activity.get("end_date")), date.today())
        item["start_date"], item["end_date"] = start.isoformat(), end.isoformat() if end else None
        offers.append(item)
    return offers


def _registration_destination(activity: dict, raw: str) -> tuple[str, str, dict | None]:
    bank_id = activity["bank_id"]
    requirement_quote=activity.get('source_extraction',{}).get('review',{}).get('registration_requirement_excerpt')
    if requirement_quote:
        return activity['source_url'], 'official_instructions', evidence(raw,requirement_quote,'registration_destination',activity['source_url'])
    # A verbatim registration URL in the official campaign body has stronger
    # provenance than a generic bank portal inferred by the listing adapter.
    explicit_url = re.search(r"(?:活動)?登錄(?:網頁|網址|網站)[：:\s]+(https://[^\s，,。<>）)]+)", raw)
    if explicit_url:
        url = explicit_url.group(1)
        parsed = urlsplit(url)
        if parsed.hostname and not parsed.username and not parsed.password:
            proof = evidence(raw, explicit_url.group(), "registration_destination", activity["source_url"])
            proof["target_url"] = url
            return url, "merchant" if parsed.hostname != urlsplit(activity["source_url"]).hostname else "official_activity", proof
    external = EXTERNAL_REGISTRATION_HOSTS.get(bank_id, set())
    for link in activity.get("source_links", []):
        text, url = str(link.get("text") or ""), str(link.get("url") or "")
        if not ("登錄" in text or re.search(r'(?:PChome|momo).*活動網頁',text,re.I)) or text not in raw:
            continue
        if urlsplit(url).scheme != "https" or urlsplit(url).hostname not in external:
            continue
        if ("momo" in raw.lower() and "momo" in text.lower()) or "pchome" in text.lower():
            proof = evidence(raw, text, "registration_destination", activity["source_url"])
            if proof:
                proof["target_url"] = url
                return url, "merchant", proof
    # Explicit merchant instructions must not be replaced by a bank portal.
    merchant_match = re.search(r"(?:於|至|在)\s*(?:momo|PChome)[^。\n]{0,35}(?:登錄|登記)", raw, re.I)
    if merchant_match:
        return activity["source_url"], "official_instructions", evidence(raw, merchant_match.group(), "registration_destination", activity["source_url"])
    kind = activity.get("registration_url_kind", "unknown")
    return activity.get("registration_url") or activity["source_url"], kind, None


def compile_offer(activity: dict, *, source_status: str = "complete") -> dict:
    from .extractors import (_registration_excerpt, _registration_windows, _terms_content,
                             _promotion_invariants, _has_registration_requirement, _normalize_roc_dates,
                             _parse_period)
    from .models import Promotion
    item = deepcopy(activity)
    item.setdefault("source_entry_url", item.get("source_url", ""))
    extraction = item.get("source_extraction", {})
    reviewed = extraction.get("review", {})
    if reviewed.get("display_title") and reviewed["display_title"] != item["title"]:
        item["source_aliases"] = [*item.get("source_aliases", []), {"id": item["id"], "title": item["title"]}]
        item["title"] = reviewed["display_title"]
    item.setdefault("observed_at", "")
    from .offer_conditions import bind_issuer_header
    header_period = bind_issuer_header(item)
    raw = str(item.get("terms_raw") or "")
    if item.get("bank_id") == "chb" and "PGh0bWw+" in raw and raw.startswith("彰化銀行-優惠訊息-\n"):
        # A removed detail page can return the entire site menu and no offer.
        if item["title"].split("】")[-1].strip() not in raw:
            raw = ""
            item["source_document"] = {**item.get("source_document", {}), "text_coverage":"listing_only"}
    url = item["source_url"]
    proofs, issues = [], []
    # Related-offer carousels are outside the campaign body.
    raw = re.split(r"\n(?:你可能也喜歡|您可能也喜歡|你可能有興趣|推薦活動)\s*\n", raw, maxsplit=1)[0]
    item["terms_raw"] = raw
    derivation_raw = scoped_derivation_text(raw, item["title"])
    periods = labelled_periods(derivation_raw)
    from .offer_conditions import fubon_purchase_period
    native_period = header_period or fubon_purchase_period(item)
    if native_period:
        periods = list(re.finditer("(" + re.escape(native_period) + ")", derivation_raw))
    if reviewed.get('period_excerpt'):
        quote = reviewed['period_excerpt']
        if quote not in derivation_raw:
            raise ValueError('reviewed period excerpt absent from current scope')
        periods = list(re.finditer('(' + DATE_RANGE + ')', derivation_raw[derivation_raw.index(quote):derivation_raw.index(quote)+len(quote)]))
    if reviewed.get('single_day_excerpt'):
        quote=reviewed['single_day_excerpt']
        if extraction.get('method')!='native_table' or quote not in derivation_raw:
            raise ValueError('single-day review lacks native table binding')
        periods=list(re.finditer('('+re.escape(quote)+')',derivation_raw))
    # Booking/application/redemption have independent roles; their dates
    # cannot compete with a spending period or become spending-calendar dates.
    period_kind = reviewed.get("period_kind", period_role(periods[0]) if periods else "spending")
    periods = [m for m in periods if period_role(m) == period_kind or reviewed.get("period_kind") and period_role(m) == "spending"]
    if re.match(r"^[【〖]活動[一二三四五六七八九十0-9]+", unicodedata.normalize("NFKC", derivation_raw)):
        # A numbered offer may put its own period directly after the heading.
        # A later card-rights '活動期間' must not replace that period.
        leading_period = re.search("(" + DATE_RANGE + ")", derivation_raw[:300])
        if leading_period:
            periods = [leading_period]
    title_period = _parse_period(item["title"], int(str(item.get("start_date") or "2026")[:4]))
    if title_period:
        # Marketing pages often append long-lived card rights. Prefer the
        # dated offer in the official title over that unrelated period.
        matching = [m for m in re.finditer("(" + DATE_RANGE + ")", derivation_raw)
                    if _parse_period(_normalize_roc_dates(m.group(1)), title_period[0].year) == title_period]
        if matching:
            periods = matching
    period_values = [(_parse_period(_normalize_roc_dates(m.group(1)), int(str(item.get("start_date") or "2026")[:4])), m) for m in periods]
    unique_periods = {tuple(value) for value, _ in period_values if value}
    numbered = set(re.findall(r"[【〖](活動[一二三四五六七八九十0-9]+)(?![一二三四五六七八九十0-9至到])", unicodedata.normalize("NFKC", raw)))
    ambiguous = len(unique_periods) > 1 or len(numbered) > 1 or reviewed.get("scope") == "multiple"
    if ambiguous:
        issues.append("ambiguous_offer_scope")
    if reviewed.get("review_issue"):
        issues.append(reviewed["review_issue"])
    if not raw:
        issues.append("missing_source_text")
    stale_snapshot = (source_status == "failed" or "靜態官方索引快照" in item.get("review_message", "")
                      or (source_status == "partial" and not item.get("source_document")))
    if stale_snapshot:
        issues.append("source_incomplete")
    limited_text = item.get("source_document", {}).get("text_coverage") in {"image_only", "listing_only"}
    if (len(raw.strip()) < 100 and extraction.get("method") != "issuer_card" and not labelled_periods(raw)
            and not re.search(r"(?:活動|優惠|消費|申辦|預訂|登錄)(?:期間|日期|時間)|每(?:月|週).{0,30}(?:登錄|開放)", raw)):
        limited_text = True
    if limited_text:
        issues.append("incomplete_terms_text")
    # Only an unqualified status on this offer's own title closes its
    # registration. Monthly/sub-offer quota notices in the body do not close
    # the whole campaign or the spending period of already registered users.
    registration_closed = bool(re.search(r"^\s*[【\[](?:已額滿|登錄額滿|登錄已額滿)[】\]]|[_－-]已額滿\s*$", item["title"]))
    if registration_closed:
        item["official_status"] = "registration_closed"
        issues.append("registration_closed")

    # The source period wins over inherited listing dates, but only in a
    # single-offer scope. A missing start stays unknown instead of crawl time.
    period_proof = None
    chosen_period_match = None
    if not ambiguous:
        candidates = periods or list(re.finditer("(" + DATE_RANGE + ")", derivation_raw))
        for match in candidates:
            parsed = _parse_period(_normalize_roc_dates(match.group(1)), int(str(item.get("start_date") or "2026")[:4]))
            if parsed:
                if not periods and (parsed[0].isoformat() != item.get("start_date") or (parsed[1] and parsed[1].isoformat() != item.get("end_date"))):
                    continue
                item["start_date"], item["end_date"] = parsed[0].isoformat(), parsed[1].isoformat() if parsed[1] else None
                period_proof = evidence(raw, match.group(), "spend_period", url)
                chosen_period_match = match
                break
    if period_proof:
        proofs.append(period_proof)
        # Explicit new-card application followed by relative post-approval
        # spending must retain that distinction even if labelled 活動期間.
        if (not reviewed.get("period_kind") and re.search(r"新戶|新卡|首刷|新申辦", item['title'])
                and re.search(r"(?:核卡|開卡|申辦)後\s*\d+\s*(?:天|日|個月)", derivation_raw)
                and re.search(r"活動期間.{0,90}申辦|於.{0,50}期間申辦", derivation_raw, re.S)):
            period_kind = "application"
        item["activity_periods"] = [{"start": item["start_date"], "end": item["end_date"], "label": {"application": "申辦期間", "booking": "預訂期間", "redemption": "兌換期間"}.get(period_kind, "消費期間")}]
    else:
        issues.append("spend_period_unknown")
        item["activity_periods"] = []
    service = informational_service(item['title']) or (reviewed.get('period_kind') in {'donation_service','service'} and (extraction.get('method') in {'linked_html','issuer_partner'} and bool(extraction.get('sources')) or extraction.get('method') == 'image_ocr' and bool(extraction.get('documents'))))
    if service:
        period_kind = "service"
        issues = [i for i in issues if i != "spend_period_unknown"]

    # A compact primary offer summary excludes card-rights upsells and worked
    # examples. All supported alternative rules remain available in detail.
    primary_lines = []
    summary_raw = derivation_raw
    period_heading = chosen_period_match
    notes_at = re.search(r"(?m)^注意事項", derivation_raw)
    if period_heading and (not notes_at or period_heading.start() < notes_at.start()):
        summary_raw = derivation_raw[period_heading.end():].lstrip()
        if not item.get("parent_activity_id"):
            headline = "\n".join(raw[:period_heading.start()].splitlines()[-2:])
            summary_raw = headline + "\n" + summary_raw
    for line in re.split(r"\n|(?=※)", summary_raw):
        if re.match(r"(?:※|注意事項|【優惠這樣拿】|刷.+拿更多|最高回饋這樣拿|Q\d)", line) or re.search(r"同場加碼|你可能有興趣|更多優惠", line):
            break
        if any(token in line for token in ("試算", "新申辦", "折抵", "Unicard", "U Bear")):
            continue
        # A threshold may be the text after its bracketed ordinal, with no
        # separate paragraph. Keep that own offer's terms, not the ordinal.
        line = re.sub(r"^[【〖][^】〗]+[】〗]\s*", "", line)
        if line and not re.match(r"^[【〖]|活動(?:期間|日期|時間)[：:\s]*(?:$|\d|自\d|適用\d)", line):
            primary_lines.append(line)
        if len(primary_lines) >= 12:
            break
    primary = "\n".join(primary_lines)
    rules = []
    if reviewed.get("reward_excerpts"):
        primary = "\n".join(reviewed["reward_excerpts"])
    if not ambiguous and not limited_text and not reviewed.get("suppress_reward") and not service:
        for claim in reward_claims(primary):
            proof = evidence(raw, claim["context"], "reward", url)
            if proof:
                proofs.append(proof)
                rules.append({"kind": claim["kind"], "value": claim["value"],
                              "conditions": claim["context"], "evidence_id": proof["id"]})
                rules[-1]["unit"] = reward_unit(claim)
    item["max_reward_percent"] = max((r["value"] for r in rules if r["kind"] == "percent"), default=None)
    parity = bool(re.search(r"1\s*點\s*[=＝]\s*(?:新[臺台]幣)?\s*1\s*元|一點等同於一元", raw))
    item["max_reward_amount_twd"] = max((r["value"] for r in rules if r["kind"] == "amount" and (r["unit"] == "TWD" or r["unit"] == "points" and parity)), default=None)
    label_parts = []
    rate_points = any(r["kind"] == "percent" and r["value"] == item["max_reward_percent"] and re.search(r"點|紅利|mo幣|P幣|蝦幣|POINT", r["conditions"], re.I) for r in rules)
    if item["max_reward_percent"] is not None:
        label_parts.append(f"{item['max_reward_percent']:g}%" + ("（點數回饋，1點＝1元）" if parity else "（點數回饋，價值依官方規則）") if rate_points else f"{item['max_reward_percent']:g}%")
    for unit in ("TWD", "points", "CNY", "JPY", "USD", "HKD"):
        amount = max((r["value"] for r in rules if r["kind"] == "amount" and r["unit"] == unit), default=None)
        if amount is not None:
            label_parts.append(f"NT${amount:,}" if unit == "TWD" else f"{amount:,} 點／幣" + ("（1點＝1元）" if parity else "（價值依官方規則）") if unit == "points" else f"{unit} {amount:,}")
    if extraction.get("method") == "native_table" and item["max_reward_percent"] and item["max_reward_amount_twd"] and any("回饋上限" in r["conditions"] for r in rules):
        label_parts = [f'{item["max_reward_percent"]:g}%（上限 NT${item["max_reward_amount_twd"]:,}）']
    item["reward_label"] = " / ".join(label_parts)
    item["high_return"] = bool((not rate_points or parity) and (item["max_reward_percent"] or 0) >= 10 or (item["max_reward_amount_twd"] or 0) >= 500)
    if item.get("reward_tiers"):
        issues.append("reward_tier_unverified")
    # Legacy tier tables have no per-cell evidence/card/period binding in v2.
    # They cannot bypass the verified reward rules rendered above.
    item["reward_tiers"] = []
    item["summary"] = clean_inline(primary)[:500] if primary and not ambiguous else "此頁包含多個優惠，請開啟官方條款確認各方案與適用條件。" if ambiguous else "請查看官方活動條款與適用資格。"
    if limited_text:
        item["summary"] = ("活動日期已從銀行即時清單核對；優惠條款以圖片呈現，尚未完成辨識。"
                           if item.get("source_document", {}).get("text_coverage") == "image_only" and period_proof else
                           "僅取得官方清單資訊，回饋、資格與登錄條件尚未核對，請查看官方來源。")
    if reviewed.get("summary"):
        item["summary"] = reviewed["summary"]
    item["registration_text"] = _registration_excerpt(raw)
    # Reparse the complete scoped text; a shortened excerpt can lose boundaries.
    start_year = int(str(item.get("start_date") or "2026")[:4])
    start = date.fromisoformat(item["start_date"]) if item.get("start_date") else None
    end = date.fromisoformat(item["end_date"]) if item.get("end_date") else None
    windows = _registration_windows(derivation_raw, start_year, start, end, date_column=extraction.get('method')=='native_table') if raw and not ambiguous and not limited_text else []
    conflicting_starts = conflicting_registration_starts(derivation_raw)
    if conflicting_starts:
        issues.append("registration_interval_conflict")
        windows = [w for w in windows if w.start[:10] not in conflicting_starts]
    noncampaign = service or reviewed.get("registration_kind") in {"account_setup", "redemption", "payment_flow", "not_detected", "rate_schedule"}
    if noncampaign:
        windows = []
    if any(w.precision == "datetime" and w.label in {"每月登錄開放", "每週登錄開放"} for w in windows):
        windows = [w for w in windows if w.precision == "datetime"]
    exact_windows = sorted((w for w in windows if w.precision == "datetime"), key=lambda w: w.start)
    overlapping = any(previous.end and current.start < previous.end
                      for previous, current in zip(exact_windows, exact_windows[1:]))
    if overlapping and reviewed.get('overlap_kind') == 'same_offer_quota_waves':
        quoted = reviewed.get('registration_excerpts', [])
        if not quoted or not all(q in derivation_raw for q in quoted):
            raise ValueError('quota-wave review missing source evidence')
        overlapping = False
    actions = []
    action_slots = {}
    for window in windows:
        # Normalized source_text may use NFKC. Find the actual source sentence
        # by its date/time tokens and retain that exact sentence as evidence.
        candidates = registration_sentences(raw, item["title"])
        # Reviewed column/field excerpts still require an exact raw-text proof.
        candidates += reviewed.get("registration_excerpts", [])
        if extraction.get("method") == "image_ocr":
            lines = raw.splitlines()
            candidates += ["\n".join(lines[max(0, i-1):i+3]) for i, line in enumerate(lines) if "登錄" in line or "登記" in line]
        matching = []
        for line in candidates:
            parsed = _registration_windows(line, start_year, start, end, date_column=extraction.get('method')=='native_table')
            if any(w.start == window.start and w.end == window.end for w in parsed):
                matching.append(line)
        if not matching:
            issues.append("registration_without_local_evidence")
            continue
        proof = evidence(raw, matching[0], "registration", url)
        if not proof:
            continue
        proofs.append(proof)
        window.kind = action_kind(window.to_dict())
        unbounded_recurrence = bool(re.search(r"每[月週]登錄開放", window.label) and not period_proof)
        if unbounded_recurrence:
            issues.append("registration_recurrence_bounds_unknown")
        window.verification = "supported" if not stale_snapshot and not registration_closed and not unbounded_recurrence else "needs_review"
        window.evidence_id = proof["id"]
        window.source_text = proof["quote"]
        slot_key = (window.kind, window.start[:10])
        slot = action_slots.get(slot_key, 0)
        action_slots[slot_key] = slot + 1
        action_id = digest(f"{item['id']}|{window.kind}|{window.start[:10]}|{slot}")[:24]
        window.action_id = action_id
        actions.append({"id": action_id, "offer_id": item["id"], "kind": window.kind,
                        "opens_at": window.start if window.kind == "open" else None,
                        "closes_at": window.start if window.kind == "deadline" else window.end,
                        "precision": window.precision, "timezone": "Asia/Taipei",
                        "verification": window.verification, "evidence_id": proof["id"]})
    # Drop parser guesses with no exact local supporting sentence.
    windows = [window for window in windows if window.evidence_id]
    local_windows = sorted((w for w in windows if w.precision == 'datetime'), key=lambda w:w.start)
    local_overlap = any(previous.end and current.start < previous.end for previous,current in zip(local_windows,local_windows[1:]))
    if local_overlap and reviewed.get('overlap_kind') != 'same_offer_quota_waves':
        issues.append('registration_scope_unresolved')
        for window in windows:
            window.verification = 'needs_review'
        for action in actions:
            action['verification'] = 'needs_review'
    item["registration_windows"] = [window.to_dict() for window in windows]
    # Inherited adapter booleans and another numbered offer's notes are not
    # evidence that this child must register.
    requirement_quote=reviewed.get('registration_requirement_excerpt')
    if requirement_quote:
        if requirement_quote not in derivation_raw or not re.search(r'登錄|登記|報名',requirement_quote):
            raise ValueError('registration requirement lacks local source quote')
        proofs.append(evidence(raw,requirement_quote,'registration_requirement',url))
    item["registration_required"] = bool(windows or _has_registration_requirement(derivation_raw) or requirement_quote)
    if noncampaign:
        item["registration_required"] = False
    explicit_exemption = bool(re.search(r"(?:^|\n)\s*本活動(?:無須|無需|不需|免)登錄", derivation_raw))
    if explicit_exemption:
        item["registration_required"] = False
        item["registration_windows"] = []
        windows = []
        actions = []
    item["featured"] = bool(item["registration_required"] or item["high_return"] or "強打優惠" in item.get("categories", []))
    if item["registration_required"] and not windows:
        issues.append("registration_time_unknown")
    destination, destination_kind, destination_proof = _registration_destination(item, derivation_raw)
    if destination_proof:
        target = destination_proof.get('target_url')
        destination_proof = evidence(raw, destination_proof['quote'], 'registration_destination', url)
        if destination_proof and target:
            destination_proof['target_url'] = target
    if registration_closed:
        destination, destination_kind = url, "official_instructions"
    if destination_proof:
        proofs.append(destination_proof)
    item["registration_url"], item["registration_url_kind"] = destination, destination_kind
    item["source_links"] = [link for link in item.get("source_links", []) if "登錄" in link.get("text", "") or "登記" in link.get("text", "")]
    if not item["registration_required"]:
        item["registration_url"] = ""
    _, item["terms_sections"] = _terms_content(raw)
    item["verification"] = {"version": 2, "scope": "needs_review" if ambiguous else "supported" if raw else "unknown",
                            "registration_requirement": "not_applicable" if noncampaign else "not_required" if explicit_exemption else "required" if _has_registration_requirement(derivation_raw) or windows or requirement_quote else "unknown",
                            "spend_period": "not_applicable" if service else "supported" if period_proof and period_kind == "spending" else "not_applicable" if period_proof else "unknown",
                            "period_kind": period_kind,
                            "benefit_kind": reviewed.get("benefit_kind"),
                            "reward": "supported" if rules else "unknown",
                            "reward_rate_unit": "points" if rate_points else "cash_equivalent", "point_value_confirmed": parity,
                            "registration": "supported" if any(w.verification == "supported" for w in windows) else "unknown",
                            "issues": sorted(set(issues)), "detail_checked_at": item.get("last_detail_checked_at") or None,
                            "detail_text_coverage": item.get("source_document", {}).get("text_coverage", "unknown")}
    if item["verification"]["spend_period"] == "unknown":
        reason = ("multiple_scopes" if ambiguous else "missing_terms" if not raw or limited_text else
                  "relative_dates" if re.search(r"即日起|核卡後|開卡後|依.{0,15}檔期|各店.{0,15}公告", derivation_raw) else "no_bound_spending_period")
        item["verification"]["spend_period_reason"] = reason
        item["lifecycle"] = "unknown"
        item["verification"]["period_note"] = {
            "multiple_scopes": "此頁各方案日期不同，不能合併為單一消費期間。",
            "missing_terms": "尚未取得足以確認日期的活動條款。",
            "relative_dates": "官方採相對日期、即日起或另依檔期公告，無法確認完整消費起訖。",
            "no_bound_spending_period": "未找到可明確對應本方案的完整消費起訖。"}[reason]
    if extraction.get("method") == "structured_external" and extraction.get("verification") == "supported":
        item["verification"]["external_detail_url"] = extraction["page_url"]
    if extraction.get("method") == "linked_html" and item.get('external_detail_url'):
        item['verification']['external_detail_url'] = item['external_detail_url']
        item['verification']['external_detail_label'] = item.get('external_detail_label', '官方活動明細')
    eligibility = []
    for line in raw.splitlines():
        if any(word in line for word in ("不適用", "適用卡別", "限正卡", "活動對象", "參加資格")):
            proof = evidence(raw, line, "eligibility", url)
            if proof:
                proofs.append(proof)
                eligibility.append({"kind": "excluded" if "不適用" in line else "condition", "text": line, "evidence_id": proof["id"]})
    listing = item.get("source_listing", {})
    for proof in proofs:
        if listing.get("url") and proof["quote"] in listing.get("text", ""):
            proof["url"] = listing["url"]
            proof["source_document_hash"] = listing.get("document", {}).get("content_hash")
        elif extraction.get("method") == "image_ocr" and proof["quote"] in extraction.get("text", ""):
            proof["extraction_hash"] = extraction["text_hash"]
            for document in extraction["documents"]:
                if proof["quote"] in document["text"]:
                    proof.update(url=document["url"], image_sha256=document["image_sha256"], ocr_sha256=document["ocr_sha256"])
                    break
        elif extraction.get("method") == "structured_external":
            proof.update(url=extraction["api_url"], source_document_hash=extraction["document"]["content_hash"], extraction_method="structured_external")
    item["offer_v2"] = {"schema_version": 2, "parser_version": PARSER_VERSION,
                        "id": item["id"], "campaign_id": item.get("parent_activity_id") or item["id"],
                        "bank_id": item["bank_id"], "title": item["title"],
                        "product_kind": extraction.get("product_kind", "debit_card" if item["bank_id"] == "obank" else "credit_card"),
                        "source": {"url": url, "text_hash": digest(raw),
                                   "listing_aliases": item.get("source_aliases", []),
                                   "document": item.get("source_document", {}),
                                   "listing": listing,
                                   "extraction": extraction,
                                   "detail_fetched_at": item.get("last_detail_checked_at") or None},
                        "spend_period": {"start": item.get("start_date"), "end": item.get("end_date"),
                                         "verification": item["verification"]["spend_period"],
                                         "evidence_id": period_proof["id"] if period_proof else None},
                        "registration_actions": actions, "reward_rules": rules,
                        "offer_period": {"kind": period_kind, "start": item.get("start_date"), "end": item.get("end_date"), "verification": "supported" if period_proof else "unknown"},
                        "eligibility": eligibility, "evidence": list({p["id"]: p for p in proofs}.values()),
                        "issues": sorted(set(issues))}
    promotion = Promotion.from_dict(item)
    _promotion_invariants(promotion)
    item.update(promotion.to_dict())
    if issues:
        item["needs_review"] = True
        item["review_required"] = True
        messages = {"ambiguous_offer_scope": "本頁含多個方案，已隔離無法對應的回饋與定時提醒。",
                    "source_incomplete": "來源未完整重新核對，定時提醒暫停。",
                    "incomplete_terms_text": "條款文字尚未完整取得，回饋數值及定時提醒暫停。",
                    "registration_closed": "官方活動標題已公告登錄額滿，已停用登錄提醒；已登錄者請依原條款確認權益。",
                    "missing_source_text": "尚未取得可核對的官方條款。",
                    "spend_period_unknown": "無法確認本方案的消費期間；清單日期或擷取日不作為消費日期。",
                    "registration_time_unknown": "需要活動登錄，但開放／截止時間未確認；不提供定時提醒。",
                    "registration_without_local_evidence": "部分登錄時點無法對應本方案，已排除該時點。",
                    "source_terms_conflict": "官方條款互相矛盾，衝突的回饋數值暫停顯示。",
                    "official_response_error": "官方目前回覆錯誤頁，未取得活動明細，日期與回饋維持未確認。",
                    "official_fetch_blocked": "官方明細因憑證或存取錯誤未能取得，日期與回饋維持未確認。"}
        messages["registration_recurrence_bounds_unknown"] = "登錄週期的適用起訖未確認，暫停定時提醒。"
        messages["registration_scope_unresolved"] = "同頁登錄視窗重疊，尚無法確認各視窗適用資格，暫停定時提醒；請依官方對應方案辦理。"
        messages["registration_interval_conflict"] = "官方登錄起訖前後矛盾或跨年未明，已排除該時段，請確認官方更正。"
        messages["reward_tier_unverified"] = "分階回饋尚未逐欄核對適用卡別、期間與條件，暫不顯示舊版門檻表，請查看完整官方條款。"
        messages['monthly_quota_status_unverified']='官方僅公告10月額滿，11月剩餘名額未確認；不能視為整個活動已額滿或保證仍可回饋。'
        messages['card_rights_terms_incomplete']='此頁僅摘要卡片權益，完整加碼資格與限制仍須核對卡片官方條款。'
        item["review_message"] = " ".join(filter(None, [item.get("review_message", ""), *[messages.get(code, "") for code in issues]]))
    if service:
        item["review_message"] = "此頁為服務設定／操作說明，不是消費回饋活動；服務申請依官方說明辦理。"
        item["featured"] = False
        item["needs_review"] = item["review_required"] = bool(issues)
    return item


def validate_offer(activity: dict) -> None:
    if activity.get('source_extraction',{}).get('method')=='native_table' and activity.get('start_date'):
        if int(activity['start_date'][:4]) != activity['source_extraction'].get('year'):
            raise ValueError('native table year does not follow official context')
    offer = activity.get("offer_v2")
    if not offer or offer["schema_version"] != 2:
        raise ValueError(f"missing v2 offer: {activity.get('id')}")
    raw = activity.get("terms_raw", "")
    proofs = {p["id"]: p for p in offer["evidence"]}
    extraction = activity.get("source_extraction", {})
    def extracted_proof(proof):
        if extraction.get("method") == "image_ocr":
            return (proof.get("extraction_hash") == extraction.get("text_hash")
                    and digest(extraction.get("text", "")) == extraction.get("text_hash")
                    and any(proof["url"] == d["url"] and proof["quote"] in d["text"]
                            and proof.get("image_sha256") == d["image_sha256"]
                            and proof.get("ocr_sha256") == d["ocr_sha256"] for d in extraction["documents"]))
        if extraction.get("method") == "structured_external":
            from .external_offers import API_URL, FLYWIRE_OID
            return (extraction.get("api_url") == API_URL and extraction.get("offer_id") == FLYWIRE_OID
                    and proof["url"] == API_URL and proof.get("source_document_hash") == extraction["document"]["content_hash"])
        return False
    for proof in proofs.values():
        listing = activity.get("source_listing", {})
        origin_bound = (proof["url"] == activity["source_url"] or extracted_proof(proof) or (
            proof["url"] == listing.get("url") and proof["quote"] in listing.get("text", "")
            and proof.get("source_document_hash") == listing.get("document", {}).get("content_hash")))
        if (proof["document_hash"] != digest(raw) or raw[proof["start"]:proof["end"]] != proof["quote"]
                or not origin_bound):
            raise ValueError(f"invalid evidence: {activity['id']}")
    for record in [*offer["reward_rules"], *offer["registration_actions"], *offer["eligibility"], *offer.get("condition_clauses", [])]:
        if record["evidence_id"] not in proofs:
            raise ValueError(f"unbound claim: {activity['id']}")
    local_scope = scoped_derivation_text(raw, activity["title"])
    for record in [*offer["reward_rules"], *offer["registration_actions"]]:
        if proofs[record["evidence_id"]]["quote"] not in local_scope:
            raise ValueError(f"claim belongs to another offer's scope: {activity['id']}")
    period = offer["spend_period"]
    if activity['verification']['period_kind'] != offer['offer_period']['kind']:
        raise ValueError(f"period role differs: {activity['id']}")
    if period['verification'] == 'supported' and offer['offer_period']['kind'] != 'spending':
        raise ValueError(f"non-spending role marked as spending: {activity['id']}")
    if offer['offer_period']['verification'] == 'supported':
        from .extractors import _parse_period
        proof = proofs.get(period["evidence_id"])
        parsed = _parse_period(proof["quote"], int(activity["start_date"][:4])) if proof else None
        if (not parsed or proof["quote"] not in local_scope or parsed[0].isoformat() != activity["start_date"]
                or parsed[1].isoformat() != activity["end_date"]
                or period["start"] != activity["start_date"] or period["end"] != activity["end_date"]
                or offer['offer_period']['start'] != activity['start_date'] or offer['offer_period']['end'] != activity['end_date']):
            raise ValueError(f"spending period does not follow local evidence: {activity['id']}")
    if activity['verification']['period_kind'] == 'service' and (offer['reward_rules'] or offer['registration_actions']):
        raise ValueError(f"service generated promotion claims: {activity['id']}")
    for window in activity["registration_windows"]:
        if window.get("verification") == "supported" and window.get("evidence_id") not in proofs:
            raise ValueError(f"unbound reminder: {activity['id']}")
        if window.get("verification") == "supported":
            from .extractors import _registration_windows
            quote = proofs[window["evidence_id"]]["quote"]
            expected = _registration_windows(quote, int(window["start"][:4]),
                                             date.fromisoformat(activity["start_date"]) if activity.get("start_date") else None,
                                             date.fromisoformat(activity["end_date"]) if activity.get("end_date") else None,
                                             date_column=activity.get("source_extraction",{}).get("method")=="native_table")
            if not any(w.start == window["start"] and w.end == window.get("end") for w in expected):
                raise ValueError(f"reminder does not follow evidence: {activity['id']}")
    for rule in offer["reward_rules"]:
        quote = proofs[rule["evidence_id"]]["quote"]
        candidates = reward_claims(quote)
        if not any(c["kind"] == rule["kind"] and c["value"] == rule["value"] for c in candidates):
            raise ValueError(f"reward does not follow evidence: {activity['id']}")
        expected_unit = reward_unit({"kind": rule["kind"], "context": quote})
        if rule.get("unit") != expected_unit:
            raise ValueError(f"reward unit does not follow evidence: {activity['id']}")
    parity = bool(re.search(r"1\s*點\s*[=＝]\s*(?:新[臺台]幣)?\s*1\s*元|一點等同於一元", raw))
    for field, kind in (("max_reward_percent", "percent"), ("max_reward_amount_twd", "amount")):
        expected_value = max((r["value"] for r in offer["reward_rules"] if r["kind"] == kind and (kind == "percent" or r.get("unit") == "TWD" or r.get("unit") == "points" and parity)), default=None)
        if activity.get(field) != expected_value:
            raise ValueError(f"displayed reward differs from offer: {activity['id']}")


def merge_document_aliases(activities: list[dict]) -> list[dict]:
    """Compile identical official documents once for their listing aliases."""
    roots = defaultdict(list)
    scoped = []
    for activity in activities:
        if not activity.get("parent_activity_id") and len(activity.get("terms_raw", "")) >= 100:
            roots[(activity["bank_id"], activity["source_url"], digest(activity["terms_raw"]))].append(activity)
        else:
            scoped.append(activity)
    for (_, url, _), aliases in roots.items():
        if len(aliases) == 1:
            scoped.append(aliases[0])
            continue
        canonical = deepcopy(aliases[0])
        canonical["source_aliases"] = [{"id": a["id"], "title": a["title"]} for a in aliases]
        canonical["id"] = f"{canonical['bank_id']}-{digest(url)[:12]}"
        canonical["title"] = canonical["terms_raw"].splitlines()[0]
        canonical["merchant"] = canonical["title"]
        scoped.append(canonical)
    return scoped


def compile_catalog(activities: list[dict], health: list[dict]) -> list[dict]:
    from .documents import receipt_for, read_captured
    from .source_scope import campaign_body
    statuses = {source["id"]: source["status"] for source in health}
    policy_path = Path(__file__).resolve().parents[2] / "config/source_image_reviews.json"
    policies = json.loads(policy_path.read_text()) if policy_path.exists() else {}
    document_policy_path = policy_path.with_name('source_document_reviews.json')
    document_policies = json.loads(document_policy_path.read_text()) if document_policy_path.exists() else {}
    component_path = policy_path.with_name('source_component_plans.json')
    component_plans = json.loads(component_path.read_text()) if component_path.exists() else {}
    table_path=policy_path.with_name('source_table_plans.json')
    table_plans=json.loads(table_path.read_text()) if table_path.exists() else {}
    section_path=policy_path.with_name("source_section_plans.json")
    section_plans=json.loads(section_path.read_text()) if section_path.exists() else {}
    html_path=policy_path.with_name('source_html_plans.json')
    html_plans=json.loads(html_path.read_text()) if html_path.exists() else {}
    expanded_inputs=[]
    expanded_html_urls=set()
    for activity in activities:
        html_plan=html_plans.get(activity['source_url'])
        html_receipt=(receipt_for(activity['source_url']) or activity.get('source_document')) if html_plan else None
        if html_plan and html_receipt and activity.get('source_extraction',{}).get('plan_id')!='reviewed_html_scopes_v1':
            # One issuer document can arrive through several listing/scoped
            # rows. Replay its reviewed offers once to preserve the root alias.
            if activity['source_url'] in expanded_html_urls:
                continue
            expanded_html_urls.add(activity['source_url'])
            from .reviewed_html import native_offers
            expanded_inputs.extend(native_offers(activity,read_captured(html_receipt),html_receipt,html_plan))
            continue
        section_plan=section_plans.get(activity['source_url'])
        section_receipt=receipt_for(activity['source_url']) if section_plan else None
        if section_plan and section_receipt and activity.get('source_extraction',{}).get('method')!='html_components':
            from .html_components import native_offers
            expanded_inputs.extend(native_offers(activity,read_captured(section_receipt),section_receipt,section_plan))
            continue
        table_plan=table_plans.get(activity['source_url'])
        table_receipt=receipt_for(activity['source_url']) if table_plan else None
        if table_plan and table_receipt and activity.get('source_extraction',{}).get('method')!='native_table':
            from .firstbank_terms import native_offers
            expanded_inputs.extend(native_offers(activity,read_captured(table_receipt),table_receipt,table_plan))
            continue
        plan=component_plans.get(activity['source_url'])
        model_url=activity['source_url'].removesuffix('.html')+'.model.json'
        model_receipt=receipt_for(model_url) if plan else None
        if plan and model_receipt and activity.get('source_extraction',{}).get('method')!='aem_components':
            from .aem_terms import native_offers
            expanded_inputs.extend(native_offers(activity,json.loads(read_captured(model_receipt)),model_receipt,plan))
        else:
            expanded_inputs.append(activity)
    activities=expanded_inputs
    available_ids={a["id"] for a in activities}
    for activity in activities:
        extraction = activity.get("source_extraction", {})
        if extraction.get('plan_id')=='reviewed_html_scopes_v1':
            receipt=receipt_for(activity['source_url']) or activity['source_document']
            from .reviewed_html import native_offers
            expected={row['id']:row for row in native_offers(activity,read_captured(receipt),receipt,html_plans[activity['source_url']])}.get(activity['id'])
            if not expected or expected['title']!=activity['title'] or expected.get('official_status')!=activity.get('official_status') or expected['terms_raw']!=activity['terms_raw'] or expected['source_extraction']!=extraction:
                raise ValueError('reviewed HTML scope evidence changed')
        if extraction.get('method')=='html_components':
            receipt=receipt_for(activity['source_url']) or extraction.get('document')
            from .html_components import native_offers
            expected={row['id']:row for row in native_offers(activity,read_captured(receipt),receipt,section_plans[activity['source_url']])}.get(activity['id'])
            if expected and expected['source_extraction']['document']['content_hash']==extraction['document']['content_hash']:
                expected['source_extraction']['document']=extraction['document']
            if not expected or expected['title']!=activity['title'] or expected['terms_raw']!=activity['terms_raw'] or expected['source_extraction']!=extraction:
                raise ValueError('native component evidence changed')
        if extraction.get('method')=='native_table':
            receipt=receipt_for(activity['source_url'])
            if receipt:
                from .firstbank_terms import native_offers
                expected={row['id']:row for row in native_offers(activity,read_captured(receipt),receipt,table_plans[activity['source_url']])}.get(activity['id'])
                if expected and expected['source_extraction']['document']['content_hash']==extraction['document']['content_hash']:
                    expected['source_extraction']['document']=extraction['document']
                if not expected or expected['terms_raw']!=activity['terms_raw'] or expected['source_extraction']!=extraction:
                    raise ValueError('native table evidence changed')
        if extraction.get("method") == "image_ocr":
            policy = policies.get(activity["source_url"])
            if not policy or [d["image_sha256"] for d in extraction["documents"]] != policy["image_hashes"] or [d["ocr_sha256"] for d in extraction["documents"]] != policy["ocr_hashes"]:
                raise ValueError("staged OCR does not match current image review")
            extraction["review"] = deepcopy(policy)
        if not extraction and not activity.get("parent_activity_id"):
            receipt = activity.get("source_document") or receipt_for(activity["source_url"])
            if receipt:
                original = read_captured(receipt)
                page = campaign_body(original, activity["bank_id"], activity["source_url"]) if original else None
                if page:
                    activity["terms_raw"] = page.text
                    activity["source_headings"] = page.heading_records
                    activity["source_extraction"] = {"method": "html_scoped", "text": page.text,
                        "segments": [page.text], "document_hash": receipt["content_hash"],
                        "selection": "official_campaign_container"}
    result = {}
    for activity in merge_document_aliases(activities):
        receipt = receipt_for(activity["source_url"])
        if receipt and activity.get('source_extraction',{}).get('method') not in {'aem_components','linked_html','issuer_partner','html_components'}:
            existing = activity.get("source_document", {})
            activity["source_document"] = {**receipt, **existing} if existing.get("fetched_at", "") > receipt.get("fetched_at", "") else {**existing, **receipt}
            page = parse_page(read_captured(receipt), activity["source_url"])
            activity["source_links"] = [link for link in page.links if "登錄" in link["text"] or "登記" in link["text"]]
            activity["source_headings"] = page.heading_records
        policy = document_policies.get(activity['id'])
        if activity.get('source_extraction', {}).get('method') == 'api_image_ocr':
            from .offer_conditions import poster_reviews
            policy = poster_reviews().get(activity['source_extraction']['image_sha256'], policy)
        if policy and policy.get('requires_offer_id') and policy['requires_offer_id'] not in available_ids:
            policy = None
        if policy and activity.get('source_extraction') and (not policy.get('extraction_method') or policy['extraction_method']==activity['source_extraction'].get('method')):
            if policy['text_hash'] != digest(activity.get('terms_raw','')):
                raise ValueError('document review does not match current text: '+activity['id'])
            if policy.get('image_hash') and activity.get('source_extraction', {}).get('image_sha256') != policy['image_hash']:
                raise ValueError('document review does not match current image')
            activity.setdefault('source_extraction', {})['review'] = deepcopy(policy['review'])
        for item in expand_offers(activity):
            policy = document_policies.get(item['id'])
            if item.get('source_extraction', {}).get('method') == 'api_image_ocr':
                from .offer_conditions import poster_reviews
                policy = poster_reviews().get(item['source_extraction']['image_sha256'], policy)
            if policy and policy.get('requires_offer_id') and policy['requires_offer_id'] not in available_ids:
                policy = None
            if policy and item.get('source_extraction') and not policy['review'].get('sections') and (not policy.get('extraction_method') or policy['extraction_method']==item['source_extraction'].get('method')):
                if policy['text_hash'] != digest(item.get('terms_raw','')):
                    raise ValueError('child review does not match current text: '+item['id'])
                item.setdefault('source_extraction', {})['review'] = deepcopy(policy['review'])
            compiled = compile_offer(item, source_status=statuses.get(item["bank_id"], "failed"))
            validate_offer(compiled)
            if compiled["id"] in result and result[compiled["id"]]["terms_raw"] != compiled["terms_raw"]:
                raise ValueError(f"conflicting offer identity: {compiled['id']}")
            result[compiled["id"]] = compiled
    # Native pages can explicitly republish the same campaign in another
    # component. A reviewed alias is merged only after both scopes validate;
    # period and every registration boundary must still agree exactly.
    for identity, alias in list(result.items()):
        target_id = alias.get('source_extraction', {}).get('review', {}).get('canonical_of')
        if not target_id:
            continue
        target = result.get(target_id)
        if not target or target['bank_id'] != alias['bank_id']:
            raise ValueError('canonical campaign target is absent or belongs to another bank')
        def slots(row):
            return [(w['kind'],w['start'],w['end'],w['verification']) for w in row['registration_windows']]
        if (target['start_date'],target['end_date']) != (alias['start_date'],alias['end_date']) or slots(target) != slots(alias):
            raise ValueError('canonical campaign evidence no longer agrees')
        target.setdefault('source_aliases', []).append({'id':identity,'title':alias['title'],'source_url':alias['source_url']})
        target.setdefault('source_alternate_evidence', []).append({'id':identity,'document':alias['source_document'],
            'source_url':alias['source_url'],'terms_raw':alias['terms_raw'],'source_extraction':alias['source_extraction']})
        del result[identity]
    return list(result.values())


def restore_pending_offers(activities: list[dict], previous: dict | None, now: datetime) -> None:
    """Adapters' spending-date filters must not erase later registration.

    Rebind a missing offer to its freshly captured official section. Unmatched
    old offers remain quarantined rather than silently disappearing.
    """
    from .documents import receipt_for, read_captured
    ids = {item["id"] for item in activities}
    # Explicit, content-bound replacements already account for the parent.
    # Restoring its old teaser would create a third, empty pseudo-offer.
    ids.update(item['parent_activity_id'] for item in activities if item.get('parent_activity_id') and item.get('source_extraction',{}).get('review',{}).get('supersedes_parent'))
    def section_key(title):
        value = unicodedata.normalize("NFKC", title.split("｜", 1)[-1])
        match = re.match(r"活動([一二三四五六七八九十0-9]+)", value)
        return match.group() if match else ""
    for old in (previous or {}).get("activities", []):
        if old["id"] in ids or old.get("official_status") in {"ended_by_official", "cancelled"}:
            continue
        if not any(str(w.get("end") or w.get("start") or "")[:10] >= now.date().isoformat()
                   for w in old.get("registration_windows", [])):
            continue
        key = section_key(old["title"])
        current = [a for a in activities if a["source_url"] == old["source_url"] and key and section_key(a["title"]) == key]
        if len(current) == 1:
            # An edited headline is the same official numbered offer, not a
            # second old offer to restore alongside it.
            current[0]["id"] = old["id"]
            ids.add(old["id"])
            continue
        receipt = receipt_for(old["source_url"])
        item = deepcopy(old)
        matched = False
        if receipt and now - datetime.fromisoformat(receipt["fetched_at"]) <= timedelta(days=1):
            page = parse_page(read_captured(receipt), old["source_url"])
            heading = old["title"].split("｜", 1)[-1]
            number = re.match(r"活動[一二三四五六七八九十]+", heading)
            blocks = _sections(page.text, page.heading_records)
            candidates = [(name, block) for name, block in blocks
                          if name == heading or (number and name.startswith(number.group()))]
            if len(candidates) == 1:
                item["terms_raw"] = candidates[0][1]
                item["title"] = f"{old.get('merchant') or old['title'].split('｜')[0]}｜{candidates[0][0]}"
                matched = True
            elif not blocks and "｜" not in old["title"]:
                item["terms_raw"] = page.text
                matched = True
            if matched:
                item.update(source_document=receipt, source_headings=[], source_links=page.links,
                            last_detail_checked_at=receipt["fetched_at"], activity_periods=[], review_message="")
        if not matched:
            item["review_message"] = "靜態官方索引快照：後續登錄尚未重新核對。"
            item["source_document"] = {}
        activities.append(item)
        ids.add(item["id"])


def refresh_pending_documents(activities: list[dict], previous: dict | None, sources: list[dict], now: datetime) -> None:
    """Revalidate later registration even when listing adapters omit past spend."""
    from .documents import receipt_for
    from .fetch import fetch_text, is_allowed_url
    by_bank = {source["id"]: source for source in sources}
    visited = set()
    for item in (previous or {}).get("activities", []):
        if item.get("official_status") in {"cancelled", "ended_by_official"}:
            continue
        if not item.get("end_date") or item["end_date"] >= now.date().isoformat():
            continue
        if not any(str(w.get("end") or w.get("start") or "")[:10] >= now.date().isoformat() for w in item.get("registration_windows", [])):
            continue
        url = item["source_url"]
        if url in visited or receipt_for(url):
            continue
        visited.add(url)
        domains = by_bank.get(item["bank_id"], {}).get("official_domains", [])
        if not is_allowed_url(url, domains):
            continue
        try:
            fetch_text(url, domains, attempts=1)
        except (RuntimeError, ValueError):
            # restore_pending_offers will keep this record visibly quarantined.
            continue


def bank_validation(activities: list[dict], health: list[dict]) -> list[dict]:
    report = []
    for source in health:
        rows = [a for a in activities if a["bank_id"] == source["id"]]
        for row in rows:
            validate_offer(row)
        report.append({"bank_id": source["id"], "bank_name": source["bank_name"],
                       "source_status": source["status"], "offers_checked": len(rows),
                       "evidence_validation": "passed" if rows else "no_data",
                       "supported_registration_offers": sum(a["verification"]["registration"] == "supported" for a in rows),
                       "supported_reward_offers": sum(a["verification"]["reward"] == "supported" for a in rows),
                       "review_offers": sum(bool(a.get("needs_review")) for a in rows),
                       "limitations": "欄位與原文綁定驗證；不代表人工逐條審核或名額即時確認。"})
    return report


def compile_public_catalog(activities, health):
    """Isolate changed source layouts without publishing their former claims."""
    by_bank = defaultdict(list)
    for activity in activities:
        by_bank[activity["bank_id"]].append(activity)
    statuses = {source["id"]: source["status"] for source in health}
    result = []
    from .offer_conditions import bind_ctbc, bind_tcb, enrich_conditions, match_source_title, reviewed_revision
    for bank, rows in by_bank.items():
        if bank == "ctbc":
            bind_ctbc(rows)
        elif bank == "hncb":
            from .offer_conditions import bind_partners
            bind_partners(rows)
        elif bank == "tcbbank":
            bind_tcb(rows)
        try:
            if statuses[bank] != "failed":
                result.extend(compile_catalog(deepcopy(rows), health))
                continue
        except (ValueError, KeyError, IndexError):
            # Reviewed aliases can span pages. Try the whole bank before
            # isolating pages whose previous layout no longer replays.
            pass
        by_url = defaultdict(list)
        for row in rows:
            by_url[row["source_url"]].append(row)
        for group in by_url.values():
            reason = "來源本次讀取失敗，保留上次清單供查詢。"
            if statuses[bank] != "failed":
                try:
                    result.extend(compile_catalog(deepcopy(group), health))
                    continue
                except (ValueError, KeyError, IndexError) as error:
                    reason = "官網內容與既有解析規則不符，方案欄位待核對。"
                    print(f"{bank} {group[0]['source_url']}: {error}", file=sys.stderr)
            for row in group:
                revision = reviewed_revision(row, statuses[bank])
                if revision is not None:
                    validate_offer(revision)
                    result.append(revision)
                    continue
                item = deepcopy(row)
                item.update(start_date="", end_date=None, activity_periods=[], registration_windows=[],
                            reward_tiers=[], source_extraction={"method":"unresolved_scope",
                            "review":{"scope":"multiple", "no_expand":True, "summary":reason}},
                            review_message=reason, official_status="unknown")
                item = compile_offer(item, source_status="failed")
                item["registration_required"] = False
                item["registration_url"] = ""
                item["verification"]["registration_requirement"] = "unknown"
                item["verification"]["title"] = "listing_only"
                validate_offer(item)
                result.append(item)
    field_checks = json.loads((Path(__file__).resolve().parents[2] / "config/reviewed_field_values.json").read_text())
    audit = json.loads((Path(__file__).resolve().parents[2] / "config/issuer_field_audit.json").read_text())
    from .offer_conditions import campaign_revisions
    for index, item in enumerate(result):
        revision_spec = campaign_revisions().get(item["id"], {})
        if revision_spec.get("primary_count"):
            revision = reviewed_revision(item, statuses[item["bank_id"]])
            if revision is not None:
                item = result[index] = revision
        apply_public_evidence(item, field_checks.get(item["id"]))
        # Failed banks have listing-only fallback rows. Their old document bodies
        # are not shipped with a fresh checkout and cannot certify new claims.
        if statuses[item["bank_id"]] == "failed":
            validate_offer(item)
            continue
        match_source_title(item)
        reviewed = audit.get(item["id"])
        if reviewed and reviewed["url"] == item["source_url"] and reviewed["raw_sha256"] == digest(item["terms_raw"]):
            model_heading = reviewed.get("model_heading")
            if model_heading and item["terms_raw"].startswith(model_heading["quote"]):
                item["title"] = item["offer_v2"]["title"] = model_heading["quote"].strip("【】")
                item["verification"]["title"] = "supported"
                item["offer_v2"]["title_source"] = model_heading
        enrich_conditions(item)
        from .offer_conditions import classify_source_terms
        reviewed = audit.get(item["id"])
        if reviewed and reviewed["url"] == item["source_url"] and reviewed["raw_sha256"] == digest(item["terms_raw"]):
            registration = reviewed.get("registration_schedule") or reviewed.get("confirmed_registration")
            if registration and item["official_status"] not in {"ended_by_official", "cancelled", "registration_closed"}:
                bind_reviewed_registration(item, registration)
            point_rate = reviewed.get("confirmed_point_rate")
            if point_rate and point_rate["quote"] in scoped_derivation_text(item["terms_raw"], item["title"]):
                quote = point_rate["quote"]
                proof = evidence(item["terms_raw"], quote, "reward", item["source_url"])
                rate = point_rate["percent"]
                offer = item["offer_v2"]
                offer["evidence"].append(proof)
                offer["reward_rules"] = [{"kind":"percent", "unit":"percent", "value":rate,
                                          "conditions":quote, "evidence_id":proof["id"]}]
                offer.setdefault("condition_clauses", []).append({"fields":["reward"], "evidence_id":proof["id"]})
                item.update(max_reward_percent=rate, reward_label=quote)
                item["verification"].update(reward="supported", reward_rate_unit="points")
            heading = reviewed.get("confirmed_title")
            if heading and heading["content_hash"] == item.get("source_document", {}).get("content_hash"):
                item["title"] = item["offer_v2"]["title"] = heading["quote"]
                item["offer_v2"]["title_source"] = heading
                item["verification"]["title"] = "supported"
            quote = reviewed.get("confirmed_spending_quote")
            if quote and quote in scoped_derivation_text(item["terms_raw"], item["title"]):
                from .extractors import _parse_period
                year = reviewed["period_source_year"] if "period_source_year" in reviewed else int(quote[:4])
                dates = _parse_period(quote, year)
                if not dates or not dates[1]:
                    raise ValueError("Invalid reviewed purchase period for " + item["id"])
                start, end = (day.isoformat() for day in dates)
                proof = evidence(item["terms_raw"], quote, "spend_period", item["source_url"])
                offer, fields = item["offer_v2"], item["verification"]
                fields.update(spend_period="supported", period_kind="spending")
                for key in ("period_note", "spend_period_reason"):
                    fields.pop(key, None)
                fields["issues"] = offer["issues"] = [issue for issue in fields["issues"] if issue != "spend_period_unknown"]
                item.update(start_date=start, end_date=end, activity_periods=[{"start":start,"end":end,"label":"消費期間"}])
                offer["evidence"].append(proof)
                offer["spend_period"].update(start=start,end=end,verification="supported", evidence_id=proof["id"])
                offer["offer_period"].update(start=start,end=end,verification="supported",kind="spending")
            item["offer_v2"]["issuer_review"] = {
                "confirmed_fields": reviewed.get("confirmed_external_fields", []),
                **{key: reviewed[key] for key in ("requested", "sources", "observations")}
            }
        classify_source_terms(item)
        if item["offer_v2"].get("issuer_review"):
            fields = item["verification"]
            for key, reason in reviewed["missing_evidence"].items():
                if fields.get(key) in ("listing_only", "unknown") and not (key == "reward" and fields.get("benefit_types")):
                    fields["review_notes"][key] = reason
            from .issuer_review import apply_clauses
            apply_clauses(item, reviewed)
        validate_offer(item)
    return result


def bind_reviewed_registration(item, reviewed):
    from .extractors import _registration_windows

    raw, current = item["terms_raw"], item["offer_v2"]
    quote = reviewed["quote"]
    if quote not in scoped_derivation_text(raw, item["title"]):
        return
    starts = reviewed.get("starts")
    target = item.get("registration_url") if starts else reviewed["target"]
    if not target:
        return
    year = int(starts[0][:4]) if starts else int(re.search(r"20\d{2}/", quote).group()[:4])
    parsed = _registration_windows(quote, year,
                                   date.fromisoformat(item["start_date"]) if item.get("start_date") else None,
                                   date.fromisoformat(item["end_date"]) if item.get("end_date") else None)
    if starts:
        if [window.start for window in parsed] != starts or any(window.end for window in parsed):
            raise ValueError("Invalid reviewed opening times for " + item["id"])
    elif len(parsed) != 1 or not parsed[0].end:
        raise ValueError("Invalid reviewed registration range for " + item["id"])
    proof = evidence(raw, quote, "registration", item["source_url"])
    destination = evidence(raw, quote, "registration_destination", item["source_url"])
    destination["target_url"] = target
    current["evidence"] = [p for p in current["evidence"] if p["field"] not in {"registration", "registration_destination"}]
    current["evidence"].extend([proof, destination])
    current["registration_actions"] = []
    for window in parsed:
        window.kind = action_kind(window.to_dict()) if starts else "open"
        if window.kind != reviewed.get("kind", "open"):
            raise ValueError("Registration action differs from reviewed terms for " + item["id"])
        window.verification = "supported"
        window.evidence_id = proof["id"]
        window.source_text = quote
        window.action_id = digest(f"{item['id']}|{window.kind}|{window.start[:10]}|0")[:24]
        current["registration_actions"].append({"id":window.action_id, "offer_id":item["id"], "kind":window.kind,
            "opens_at":window.start if window.kind == "open" else None,
            "closes_at":window.start if window.kind == "deadline" else window.end, "precision":window.precision,
            "verification":"supported", "timezone":"Asia/Taipei", "evidence_id":proof["id"],
            "calendar_uid":window.action_id+"@card-promotion-radar"})
    item.update(registration_required=True, registration_windows=[window.to_dict() for window in parsed],
                registration_url=target, registration_text=quote)
    if not starts:
        item["registration_url_kind"] = "merchant"
    item["verification"].update(registration="supported", registration_requirement="required")


def apply_public_evidence(item, check=None):
    """Admit derived claims only when their source scope can support them."""
    offer = item["offer_v2"]
    fields = item["verification"]
    extraction = item.get("source_extraction", {})
    raw = item.get("terms_raw", "")
    reviewed = bool(extraction.get("review")) and extraction.get("method") != "unresolved_scope"
    scoped = reviewed and fields["scope"] == "supported" and "source_incomplete" not in fields["issues"]
    if not check or (check["url"], check["hash"], check["title"]) != (
            item["source_url"], digest(raw), item["title"]) or fields["scope"] != "supported" or "source_incomplete" in fields["issues"]:
        check = {}
    title = item["title"]
    if not scoped and "｜" in title and item.get("parent_activity_id"):
        child = title.split("｜", 1)[1].strip()
        if child and child in raw:
            title = child.splitlines()[0]
            item["title"] = offer["title"] = title
    fields["title"] = "supported" if scoped or (title in raw and not item.get("parent_activity_id")
        and extraction.get("method") != "unresolved_scope") else "listing_only"
    def normalized(text):
        return re.sub(r"[\s｜|]+", "", unicodedata.normalize("NFKC", text))
    heading = normalized(title.split("｜")[-1])
    if (extraction.get("method") != "unresolved_scope" and len(heading) >= 3
            and any(normalized(line) == heading for line in raw.splitlines())):
        fields["title"] = "supported"
    if title.startswith(("※ 聯邦銀行僅提供", "謹慎理財")) and item.get("merchant"):
        item["title"] = offer["title"] = item["merchant"] + "｜注意事項"
        fields["title"] = "listing_only"
    if scoped:
        return
    # A number in a paragraph cannot establish the eligible card, the
    # spending threshold or whether another offer supplied that number.
    proofs = {p["id"]: p["quote"] for p in offer["evidence"]}
    windows = []
    if fields["scope"] == "supported" and not set(fields["issues"]) & {
            "source_incomplete", "registration_scope_unresolved", "incomplete_terms_text"}:
        for w in item["registration_windows"]:
            quote = proofs.get(w.get("evidence_id"), "")
            if w.get("verification") == "supported" and w["start"] in check.get("starts", []):
                windows.append(w)
                continue
            explicit_period = item["offer_v2"]["offer_period"]["verification"] == "supported"
            if (w.get("verification") == "supported" and len(quote) <= 280 and
                    re.search(r"登錄(?:期間|時間|日期|辦法)|開放登錄|開始登錄|登錄開放", quote) and
                    (re.search(r"(?:20\d{2}|1\d{2})[./年-]\d", quote) or
                     explicit_period and re.search(r"每月\s*\d{1,2}\s*(?:號|日)", quote)) and
                    not re.search(r"範例|舉例|取消|抽獎|兌換|(?:活動|方案)[一二三四五六]", quote)):
                windows.append(w)
                continue
            if (w.get("verification") == "supported" and w.get("precision") == "datetime"
                    and re.search(r"登錄|登記", quote) and re.search(r"\d{1,2}[:：]\d{2}", quote)
                    and re.search(r"20\d{2}[年/.-]", quote) and len(quote) <= 240
                    and not re.search(r"每月|每週|(?:活動|方案)[一二三四五六]", raw)):
                windows.append(w)
    action_ids = {w["action_id"] for w in windows}
    item.update(max_reward_percent=None, max_reward_amount_twd=None, reward_label="",
                high_return=False, registration_windows=windows, registration_timing_contracts=[],
                featured=False, needs_review=True, review_required=True)
    fields.update(reward="unknown", registration="supported" if windows else "unknown")
    offer["reward_rules"] = [r for r in offer["reward_rules"] if
                             (r["kind"] == "percent" and r["value"] == check.get("max_reward_percent"))
                             or (r["kind"] == "amount" and r["unit"] == "TWD" and r["value"] == check.get("max_reward_amount_twd"))]
    for rule in offer["reward_rules"]:
        key = "max_reward_percent" if rule["kind"] == "percent" else "max_reward_amount_twd"
        item[key] = rule["value"]
    if offer["reward_rules"]:
        fields["reward"] = "supported"
        item["reward_label"] = " / ".join(dict.fromkeys(proofs[r["evidence_id"]] for r in offer["reward_rules"]))
        item["high_return"] = bool((item["max_reward_amount_twd"] or 0) >= 500 or
            (item["max_reward_percent"] or 0) >= 10 and (fields["reward_rate_unit"] != "points" or fields["point_value_confirmed"]))
    offer["registration_actions"] = [a for a in offer["registration_actions"] if a["id"] in action_ids]
    item["summary"] = "回饋資格、門檻及上限待核對，可展開來源條款。"
    if fields["scope"] == "supported" and extraction.get("method") != "unresolved_scope":
        for line in re.split(r"[。；\n]", scoped_derivation_text(raw, item["title"])):
            quote = line.strip()
            if not 10 <= len(quote) <= 180 or re.search(r"範例|舉例|例如|試算|旅平險|抽獎", quote):
                continue
            if (re.search(r"(?:消費|單筆|累積|每戶|每卡|每月).{0,45}(?:滿|上限)", quote)
                    and re.search(r"(?:贈|回饋|現折|刷卡金).{0,12}(?:NT\$)?[0-9,]+(?:%|元|點|幣)", quote)):
                proof = evidence(raw, quote, "reward_condition", item["source_url"])
                if proof:
                    offer["evidence"].append(proof)
                    item["summary"] = "官方條款摘錄：" + quote
                    fields["reward_condition_excerpt"] = True
                    break
    if not windows and fields["registration_requirement"] not in {"not_required","not_applicable"} and not (fields["scope"] == "supported" and item["registration_required"]
                            and re.search(r"(?:需|須)(?:於.{0,35})?(?:完成)?登錄", raw)):
        fields["registration_requirement"] = "unknown"
    period = offer["spend_period"]
    proof = next((p for p in offer["evidence"] if p["id"] == period["evidence_id"]), {})
    # Only a labelled, unique range for this purpose can establish the
    # spending dates of an automatically extracted offer.
    matches = labelled_periods(raw)
    from .extractors import _normalize_roc_dates, _parse_period
    dates = {_parse_period(_normalize_roc_dates(m[1]), int(str(item.get("start_date") or "2026")[:4])) for m in matches}
    dates.discard(None)
    direct = len(dates) == 1 and any(proof.get("quote") in {m.group(), m.group(1)} for m in matches)
    if item["bank_id"] == "ctbc" and len(raw.splitlines()) >= 2:
        dateline = raw.splitlines()[1].strip()
        direct |= bool(re.fullmatch(DATE_RANGE, dateline) and proof.get("quote") == dateline
                       and set(re.findall(DATE_RANGE, raw)) == {dateline})
        if not fields.get("reward_condition_excerpt"):
            discount = next((line.strip() for line in raw.splitlines()[:6]
                             if len(line) <= 150 and re.search(r"享.{0,25}\d+(?:\.\d+)?折", line)), "")
            if discount:
                item["summary"] = "官方條款摘錄：" + discount
                offer["evidence"].append(evidence(raw, discount, "reward_condition", item["source_url"]))
                fields["reward_condition_excerpt"] = True
    from .offer_conditions import bind_issuer_header, fubon_purchase_period
    if proof.get("quote") and proof["quote"] in (fubon_purchase_period(item), bind_issuer_header(item)):
        direct = True
    competing = re.search(r"入住期限|預訂期限|預訂期間|各檔期|各館別", raw)
    if not (direct and not competing and fields["scope"] == "supported" or
            check.get("period") == [item["start_date"], item["end_date"]] and period["verification"] == "supported"):
        item.update(start_date="", end_date=None, activity_periods=[], lifecycle="unknown")
        fields.update(spend_period="unknown", period_kind="spending",
                      spend_period_reason="no_bound_spending_period",
                      period_note="消費期間尚未確認，請核對官方方案。")
        period.update(start=None, end=None, verification="unknown", evidence_id=None)
        offer["offer_period"].update(start=None, end=None, verification="unknown", kind="spending")
    retained_proofs = {w["evidence_id"] for w in windows} | {r["evidence_id"] for r in offer["reward_rules"]} | {period["evidence_id"]}
    offer["evidence"] = [p for p in offer["evidence"] if p["field"] not in
                         {"reward", "registration", "spend_period"} or p["id"] in retained_proofs]
    fields["issues"] = sorted(set(fields["issues"]) | {"offer_conditions_unconfirmed"})
    offer["issues"] = fields["issues"]
