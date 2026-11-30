"""Read Sunny's current, complete campaign grid instead of a frozen index."""
from __future__ import annotations

import re
from urllib.parse import urljoin

from .documents import receipt_for
from .fetch import is_allowed_url
from .html_tools import parse_page, strip_html
from .models import Alert, Promotion, SourceHealth


def campaign_cards(html: str, base_url: str) -> tuple[list[dict], int]:
    heading = re.search(r"<h3\b[^>]*>\s*專案活動專區\s*</h3>", html)
    if not heading:
        return [], 0
    cards, total = [], 0
    for block in re.split(r'''<div\b[^>]*class=["']card["'][^>]*>''', html[heading.end():], flags=re.I)[1:]:
        title = re.search(r"<h5\b[^>]*>(.*?)</h5>", block, re.S | re.I)
        description = re.search(r'''<p\b[^>]*class=["']card-text["'][^>]*>(.*?)</p>''', block, re.S | re.I)
        link = re.search(r'''<a\b[^>]*href=["']([^"']+)["']''', block, re.I)
        if not title or not description or not link:
            raise ValueError("Sunny campaign grid changed: incomplete card")
        total += 1
        text = strip_html(description.group(1))
        # The other cards are navigation/service hubs, not individual campaigns.
        if "活動期間" not in text:
            continue
        cards.append({"title": strip_html(title.group(1)), "period": text,
                      "url": urljoin(base_url, link.group(1))})
    if len({c["url"] for c in cards}) != len(cards):
        raise ValueError("Sunny campaign grid has duplicate destinations")
    return cards, total


def scoped_new_card_terms(title, body):
    if "新卡首刷禮" not in title or "─ 新卡首刷禮 ─" not in body:
        return None
    block = body.split("─ 新卡首刷禮 ─", 1)[1]
    boundary = re.search(r"\n[─｜|]\s*現金紅利", block)
    if not boundary:
        return None
    block = block[:boundary.start()].strip()
    segments = [block]
    marker = "新卡首刷禮「陽信領航‧禮遇起航」注意事項"
    if marker in body:
        notes = body.split(marker, 1)[1].split("\n一般消費享國內", 1)[0].strip()
        segments.append(marker + "\n" + notes)
    segments += [line for line in body.splitlines() if "此卡為邀請制" in line]
    scoped = "\n".join(segments)
    return {"method": "html_scoped", "text": scoped, "segments": segments, "review": {
        "scope": "single", "period_kind": "application", "registration_kind": "not_detected",
        "reward_excerpts": [line for line in scoped.splitlines() if "即贈現金紅利點數" in line],
        "summary": " ".join(dict.fromkeys(line for line in scoped.splitlines() if "活動內容" in line or "前核卡成功者" in line or "此卡為邀請制" in line))[:700]}}


def extract_live(source, entry, cards, total, *, now, percent_threshold, amount_threshold):
    from .extractors import (_fetch_many, _roc_period, _stable_id, _terms_content,
                             _categories, _lifecycle, _has_registration_requirement,
                             _registration_windows, _registration_excerpt, _promotion_invariants,
                             _reward_values, source_fingerprint)
    today, checked = now.date(), now.isoformat(timespec="seconds")
    allowed = [c["url"] for c in cards if is_allowed_url(c["url"], source["official_domains"])]
    fetched = _fetch_many(allowed, source["official_domains"], workers=8)
    rows, failures, image_only = [], 0, 0
    for card in cards:
        start, end = _roc_period(card["period"].split(":", 1)[-1], today)
        if end and end < today:
            continue
        result = fetched.get(card["url"])
        success = result is not None and not isinstance(result, Exception)
        page = parse_page(result.text, result.final_url) if success else None
        body = page.text if page else ""
        scoped_html = scoped_new_card_terms(card["title"], body)
        if scoped_html:
            body = scoped_html["text"]
        readable = bool(re.search(r"活動(?:內容|期間|辦法)|注意事項|優惠內容", body))
        extraction = scoped_html
        if success and not readable:
            from .image_terms import load_image_terms
            extraction = load_image_terms(card["url"], result.text)
            if extraction:
                body = extraction["text"]
                readable = True
        coverage = "text" if readable else "image_only" if success else "listing_only"
        if extraction and extraction.get("method") == "image_ocr":
            coverage = "ocr_reviewed"
        failures += not success
        image_only += success and not readable
        listing = card["title"] + "\n" + card["period"]
        raw, sections = _terms_content(listing + "\n" + body)
        percent, amount = _reward_values(body) if readable else (None, None)
        required = _has_registration_requirement(body) if readable else False
        windows = _registration_windows(body, start.year, start, end) if readable else []
        document = {**receipt_for(card["url"]), "text_coverage": coverage}
        activity = Promotion(id=_stable_id(source["id"], card["url"] + "|" + card["title"]),
            bank_id=source["id"], bank_name=source["bank_name"], title=card["title"], merchant=card["title"],
            categories=_categories(listing + "\n" + body, None), start_date=start.isoformat(),
            end_date=end.isoformat() if end else None, summary="請查看官方活動內容及適用資格。",
            source_url=result.final_url if success else card["url"], source_entry_url=entry.final_url,
            observed_at=checked, terms_raw=raw, terms_sections=sections,
            source_document=document, source_listing={"url": entry.final_url, "text": listing,
                "document": receipt_for(entry.final_url), "grid_cards": total, "campaign_cards": len(cards)},
            source_extraction=extraction or {},
            registration_required=required, registration_text=_registration_excerpt(body), registration_windows=windows,
            registration_url=card["url"] if required else "", registration_url_kind="official_instructions",
            max_reward_percent=percent, max_reward_amount_twd=amount,
            high_return=(percent or 0) >= percent_threshold or (amount or 0) >= amount_threshold,
            source_fingerprint=source_fingerprint(source["id"], card),
            last_detail_checked_at=checked if success else "", lifecycle=_lifecycle(start, end, today),
            needs_review=not readable, review_required=not readable,
            review_message="官方明細為圖片，尚未辨識條款；僅確認即時清單日期。" if success and not readable else
                           "官方明細讀取失敗，僅保留即時清單資訊。" if not success else "")
        _promotion_invariants(activity)
        rows.append(activity)
    partial = failures or image_only
    message = (f"即時網格共 {total} 張卡片，{len(cards)} 個期間活動、{total-len(cards)} 個分類/服務入口；"
               f"已核對 {len(rows)} 個未結束活動，{failures} 個明細讀取失敗、{image_only} 個圖片條款待辨識。")
    return rows, SourceHealth(source["id"], source["bank_name"], source["entry_url"], entry.final_url,
        "partial" if partial else "complete" if rows else "failed", len(rows), checked, message), [
            Alert("source_review_required", source["bank_name"], message, source["entry_url"])] if partial else []
