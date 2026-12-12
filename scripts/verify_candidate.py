#!/usr/bin/env python3
"""Offline, exhaustive bank and published-calendar migration acceptance.

This never fetches a bank, changes docs/, pushes, or deploys. It verifies the
separately built candidate and writes an acceptance record to the chosen path.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from card_promotions_monitor.calendar_feed import parse_feed_events
from card_promotions_monitor.cli import implementation_manifest, load_previous_public_payload
from card_promotions_monitor.extractors import _parse_period
from card_promotions_monitor.html_tools import parse_page
from card_promotions_monitor.image_terms import normalize as normalize_ocr
from card_promotions_monitor.v2 import digest, expand_offers, merge_document_aliases, validate_offer
from scripts.validate_public_artifacts import validate


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def has_parent_context(activity, context, captures, previous_rows=()):
    parent_id = activity.get('parent_activity_id')
    for row in (*captures, *previous_rows):
        if row['source_url'] != activity['source_url']:
            continue
        if row['id'] == parent_id and row.get('terms_raw') == context['text']:
            return True
        # Replay may start from a published child retaining the original parent.
        stored = row.get('source_extraction', {})
        if (row['id'] == parent_id == row.get('parent_activity_id')
                and stored.get('method') == 'text_context' and stored.get('text') == context['text']
                and stored.get('text_hash') == context['text_hash']
                and any(child['id'] == activity['id'] and child['terms_raw'] == activity['terms_raw']
                        for child in expand_offers(row))):
            return True
        if (row['id'] == activity['id'] and parent_id
                and row.get('parent_activity_id') == parent_id
                and row.get('terms_raw') == activity.get('terms_raw')
                and stored.get('method') == 'text_context'
                and stored.get('text') == context['text']
                and stored.get('text_hash') == context['text_hash']):
            return True
    # A shared portal can have several listing IDs but only one compiled
    # parent. Recreate it from this capture and reproduce the exact child.
    aliases = {row['id']: row for row in captures
               if row['bank_id'] == activity['bank_id']
               and row['source_url'] == activity['source_url']
               and not row.get('parent_activity_id')
               and row.get('terms_raw') == context['text']}
    if len(aliases) < 2:
        return False
    for parent in merge_document_aliases(list(aliases.values())):
        if parent['id'] == parent_id and parent.get('source_aliases'):
            return any(child['id'] == activity['id']
                       and child['terms_raw'] == activity['terms_raw']
                       and child.get('source_extraction', {}).get('text_hash') == context['text_hash']
                       for child in expand_offers(parent))
    return False


def verify(candidate_path: Path, data_root: Path, baseline_path: Path, captures: Path, reviewed_cases_path: Path) -> dict:
    candidate = read(candidate_path)
    index = read(data_root / "promotions.json")
    artifacts = validate(data_root)
    require(candidate["generated_at"] == index["generated_at"], "candidate report and site differ")
    manifest = implementation_manifest()
    require(candidate["implementation_sha256"] == manifest["sha256"], "candidate/runtime mismatch")
    ui_files = 0
    for reference, expected_hash in manifest["files"].items():
        if reference.startswith("docs/"):
            packaged = data_root.parent / reference.removeprefix("docs/")
            require(packaged.is_file() and hashlib.sha256(packaged.read_bytes()).hexdigest() == expected_hash,
                    f"candidate UI/runtime mismatch: {reference}")
            ui_files += 1
    require(not candidate["publish_guard"]["blocked"], "publish guard blocked candidate")
    configured = {s["id"] for s in read(ROOT / "config/sources.json")["sources"]}
    require(len(configured) == 18, "expected 18 configured bank sources")
    require({h["id"] for h in candidate["source_health"]} == configured, "source-health coverage incomplete")
    require({r["bank_id"] for r in candidate["bank_validation"]} == configured, "bank-validation coverage incomplete")
    activities = candidate["activities"]
    by_id = {a["id"]: a for a in activities}
    require(len(by_id) == len(activities), "duplicate offer identity")
    require(len(activities) == artifacts["catalog_activities"], "candidate catalog count differs")
    published_ids = set()
    for bank_id, reference in index["catalog"]["bank_files"].items():
        for light in read(data_root / reference)["activities"]:
            require(light["id"] in by_id, "shard contains an unknown offer")
            full = by_id[light["id"]]
            require(full["bank_id"] == bank_id, "offer in wrong bank shard")
            detail = read(data_root / light["detail_ref"])
            for field in ("offer_v2", "terms_raw", "terms_sections", "registration_windows", "source_listing", "source_extraction", "source_alternate_evidence"):
                require(detail[field] == full.get(field, [] if field == "source_alternate_evidence" else {}), f"report/detail mismatch: {light['id']} {field}")
            published_ids.add(light["id"])
    require(published_ids == set(by_id), "candidate offers missing from site shards")

    capture_rows, bank_rows = {}, []
    supported_actions, reminder_scopes = {}, defaultdict(list)
    document_cache = {}
    previous_rows = (load_previous_public_payload(ROOT / 'docs/data/promotions.json') or {}).get('activities', [])
    for bank_id in sorted(configured):
        capture = read(captures / f"{bank_id}.json")
        capture_rows[bank_id] = capture
        require(capture["source_health"]["id"] == bank_id, "wrong capture bank")
        age = (datetime.fromisoformat(candidate["generated_at"]) - datetime.fromisoformat(capture["generated_at"])).total_seconds()
        require(0 <= age <= 86400, f"bank capture not within replay freshness limit: {bank_id}")
        rows = [a for a in activities if a["bank_id"] == bank_id]
        receipt_rows = scoped_rows = rewards = review_rows = exact_rows = actions_count = 0
        for activity in rows:
            validate_offer(activity)
            verification = activity['verification']
            if verification['spend_period'] == 'unknown':
                require(bool(verification.get('spend_period_reason')) and bool(verification.get('period_note')), 'unknown period missing user-facing reason')
                require(activity['lifecycle'] == 'unknown', 'unconfirmed dates determined lifecycle')
            if 'registration_scope_unresolved' in verification['issues']:
                require(not any(w['verification']=='supported' for w in activity['registration_windows']), 'overlapping unresolved registration still supported')
            if 'incomplete_terms_text' in verification['issues']:
                require(not activity['offer_v2']['reward_rules'] and not activity['offer_v2']['registration_actions'], 'insufficient text unlocked claims')
            require(not activity['reward_tiers'], 'unbound legacy reward tiers still visible')
            require(bool(activity["title"].strip()) and len(activity["title"]) <= 200, f"invalid display title: {activity['id']}")
            offer = activity["offer_v2"]
            require(offer["id"] == activity["id"] and offer["bank_id"] == bank_id, "v2 identity differs")
            require(offer["title"] == activity["title"], "v2 title differs")
            require(offer["source"]["text_hash"] == digest(activity["terms_raw"]), "source text hash mismatch")
            proofs = {p["id"]: p for p in offer["evidence"]}
            period = offer["spend_period"]
            if period["verification"] == "supported":
                proof = proofs[period["evidence_id"]]
                parsed = _parse_period(proof["quote"], int(activity["start_date"][:4]))
                require(parsed is not None and parsed[0].isoformat() == activity["start_date"] and parsed[1].isoformat() == activity["end_date"], f"displayed spending period differs from evidence: {activity['id']}")
                scoped_rows += 1
            receipt = activity.get("source_document", {})
            if receipt:
                hash_key = receipt["content_hash"]
                if hash_key not in document_cache:
                    stored = read(ROOT / "data/source_documents" / f"{hash_key}.json")
                    require(digest(stored["body"]) == hash_key, "archived source document corrupted")
                    document_cache[hash_key] = stored
                require(receipt["status_code"] == 200, "non-success source receipt")
                receipt_rows += 1
            listing = activity.get("source_listing", {})
            if listing:
                listing_receipt = listing["document"]
                hash_key = listing_receipt["content_hash"]
                if hash_key not in document_cache:
                    stored = read(ROOT / "data/source_documents" / f"{hash_key}.json")
                    require(digest(stored["body"]) == hash_key, "archived listing corrupted")
                    document_cache[hash_key] = stored
                observed = parse_page(document_cache[hash_key]["body"], listing["url"]).text
                require(all(part in observed for part in listing["text"].splitlines() if part.strip()), "listing text not present in original source")
            if receipt.get("text_coverage") in {"image_only", "listing_only"}:
                require(not offer["reward_rules"] and not offer["registration_actions"], "incomplete terms generated reward/reminder")
            extraction = activity.get("source_extraction", {})
            if extraction.get('method') == 'html_components':
                from card_promotions_monitor.html_components import native_offers
                document = read(ROOT/'data/source_documents'/(extraction['document']['content_hash']+'.json'))
                require(digest(document['body']) == extraction['document']['content_hash'], 'component archive corrupted')
                require(extraction['document']['requested_url'] == activity['source_url'], 'component belongs to another campaign')
                plan=read(ROOT/'config/source_section_plans.json')[activity['source_url']]
                expected={row['id']:row for row in native_offers(activity,document['body'],extraction['document'],plan)}.get(activity['id'])
                require(expected is not None and expected['title']==activity['title'] and expected['terms_raw']==activity['terms_raw'] and expected['source_extraction']==extraction, 'native component binding differs')
            if extraction.get('method') == 'native_table':
                from card_promotions_monitor.firstbank_terms import native_offers
                document = read(ROOT/'data/source_documents'/(extraction['document']['content_hash']+'.json'))
                require(digest(document['body']) == extraction['document']['content_hash'], 'native HTML archive corrupted')
                require(extraction['document']['requested_url'] == activity['source_url'], 'native table belongs to another campaign')
                plan=read(ROOT/'config/source_table_plans.json')[activity['source_url']]
                expected={row['id']:row for row in native_offers(activity,document['body'],extraction['document'],plan)}.get(activity['id'])
                require(expected is not None and expected['terms_raw']==activity['terms_raw'] and expected['source_extraction']==extraction, 'native row/cell binding differs')
            if extraction.get('method') == 'aem_components':
                from card_promotions_monitor.aem_terms import at, render
                document = read(ROOT/'data/source_documents'/(extraction['document']['content_hash']+'.json'))
                require(digest(document['body']) == extraction['document']['content_hash'], 'AEM archive corrupted')
                require(extraction['document']['requested_url'] == activity['source_url'].removesuffix('.html')+'.model.json', 'AEM model belongs to another page')
                model = json.loads(document['body'])
                for segment in extraction['segments']:
                    require(render(at(model, segment['path']), activity['source_url']) == segment['text'], 'native AEM component differs')
                context = '\n'.join(s['text'] for s in extraction['segments'])
                require(context == extraction['text'], 'AEM context composition differs')
                require(all(proof['quote'] in context for proof in offer['evidence']), 'claim absent from native AEM component')
            for alternate in activity.get('source_alternate_evidence', []):
                require(alternate['source_extraction']['review']['canonical_of'] == activity['id'], 'alternate scope points to another campaign')
                alias_policy = read(ROOT/'config/source_document_reviews.json').get(alternate['id'], {})
                require(alias_policy.get('text_hash') == digest(alternate['terms_raw']) and alias_policy.get('review', {}).get('canonical_of') == activity['id'], 'alternate canonical review changed')
                context = alternate['source_extraction']
                if context['method'] == 'aem_components':
                    from card_promotions_monitor.aem_terms import at, render
                    original = read(ROOT/'data/source_documents'/(alternate['document']['content_hash']+'.json'))
                    require(digest(original['body']) == alternate['document']['content_hash'], 'alternate AEM archive corrupted')
                    model = json.loads(original['body'])
                    for segment in context['segments']:
                        require(render(at(model,segment['path']),alternate['source_url']) == segment['text'], 'alternate native component differs')
                elif context['method'] == 'text_context':
                    require(digest(context['text']) == context['text_hash'], 'alternate parent context corrupted')
                    require(any(parent['source_url']==alternate['source_url'] and parent.get('terms_raw')==context['text'] for parent in [*capture['activities'],*previous_rows]), 'alternate scope absent from captured parent')
                    require(all(line in context['text'] for line in alternate['terms_raw'].splitlines() if line.strip()), 'alternate terms absent from parent context')
                else:
                    raise ValueError('unsupported canonical source alias method')
            if extraction.get('method') in {'linked_html','issuer_partner'}:
                from urllib.parse import urldefrag
                for source in extraction['sources']:
                    document = read(ROOT/'data/source_documents'/(source['document']['content_hash']+'.json'))
                    require(digest(document['body']) == source['document']['content_hash'], 'linked source archive corrupted')
                    observed = parse_page(document['body'], source['document']['url']).text
                    require(all(s in observed for s in source['segments']), 'linked terms absent from publisher')
                text = '\n'.join(s for source in extraction['sources'] for s in source['segments'])
                require(text == extraction['text'] and digest(text) == extraction['text_hash'], 'linked source composition differs')
                link = extraction.get('issuer_link')
                require(bool(link), 'external publisher has no issuer link')
                document = read(ROOT/'data/source_documents'/(link['document']['content_hash']+'.json'))
                require(digest(document['body']) == link['document']['content_hash'], 'issuer archive corrupted')
                require(any(urldefrag(a['url'])[0] == urldefrag(link['url'])[0] for a in parse_page(document['body'], link['document']['url']).links), 'external publisher not observed in issuer anchors')
                require(all(proof['quote'] in text for proof in offer['evidence']), 'claim absent from linked official terms')
            if extraction.get('method') == 'api_image_ocr':
                import base64
                from urllib.parse import urlsplit, parse_qs
                api = extraction['api_url']
                require(urlsplit(api).hostname == 'www.tcbbank.com.tw' and urlsplit(api).path == '/WWWAPI/api/Promotion/Info', 'unexpected image API')
                require(parse_qs(urlsplit(api).query).get('ID') == parse_qs(urlsplit(activity['source_url']).query).get('ID'), 'image API belongs to another campaign')
                stored = read(ROOT/'data/source_documents'/(extraction['document']['content_hash']+'.json'))
                require(digest(stored['body']) == extraction['document']['content_hash'], 'image API archive corrupted')
                image_bytes = base64.b64decode(json.loads(stored['body'])['row'][0]['Image'], validate=True)
                image_hash = extraction['image_sha256']
                require(hashlib.sha256(image_bytes).hexdigest() == image_hash, 'API image differs')
                require((ROOT/'data/source_media'/(image_hash+'.image')).read_bytes() == image_bytes, 'archived image differs from API')
                transcript = ROOT/'data/source_ocr'/(image_hash+'.json')
                require(hashlib.sha256(transcript.read_bytes()).hexdigest() == extraction['ocr_sha256'], 'API image OCR changed')
                ocr_text = normalize_ocr(read(transcript)['text'])
                reviewed = read(ROOT/'config/source_poster_reviews.json').get(image_hash, {})
                if reviewed:
                    require(reviewed['offer_id'] == activity['id'] and digest(ocr_text) == reviewed['ocr_text_hash'], 'poster review binding differs')
                expected_text = reviewed.get('reviewed_transcript', ocr_text)
                require(expected_text == extraction['text'] and digest(expected_text) == extraction['text_hash'], 'API poster text differs')
            policy = read(ROOT/'config/source_document_reviews.json').get(activity['id'])
            if extraction.get('method') == 'api_image_ocr':
                policy = read(ROOT/'config/source_poster_reviews.json').get(extraction['image_sha256'], policy)
            if extraction.get('method') == 'reviewed_revision':
                revision = read(ROOT/'config/source_campaign_revisions.json')[activity['id']]
                require(revision['url'] == activity['source_url'] and revision['sections'] == extraction['sections'], 'revised campaign does not match source sections')
                if revision.get('document_hash'):
                    original = parse_page(document_cache[receipt['content_hash']]['body'], activity['source_url']).text
                    require(receipt['content_hash'] == revision['document_hash'] or digest(original) == revision.get('page_text_sha256'), 'revised issuer document changed')
                else:
                    captured = next(r for r in capture['activities'] if r['id'] == activity['id'])
                    original = captured['terms_raw']
                    if (captured['source_url'] == activity['source_url'] and original == activity['terms_raw']
                            and captured.get('source_extraction', {}).get('sections') == revision['sections']
                            and revision.get('captured_text')):
                        original = revision['captured_text']
                    require(digest(original) == revision['raw_hash'], 'original campaign terms changed')
                require(all(s in original for s in revision['sections']), 'revised section absent from official response')
                policy = None
            if policy and extraction and extraction.get('method') != 'unresolved_scope' and not policy['review'].get('sections') and (not policy.get('extraction_method') or policy['extraction_method']==extraction.get('method')):
                require(policy['text_hash'] == digest(activity['terms_raw']), 'document semantic review changed')
            if extraction.get("method") == "image_ocr":
                policy = read(ROOT / "config/source_image_reviews.json")[activity["source_url"]]
                require([d["image_sha256"] for d in extraction["documents"]] == policy["image_hashes"], "image review does not match source images")
                require([d["ocr_sha256"] for d in extraction["documents"]] == policy["ocr_hashes"], "OCR review does not match current transcripts")
                for document in extraction["documents"]:
                    media = ROOT / "data/source_media" / (document["image_sha256"] + ".image")
                    transcript = ROOT / "data/source_ocr" / (document["image_sha256"] + ".json")
                    require(hashlib.sha256(media.read_bytes()).hexdigest() == document["image_sha256"], "archived image corrupted")
                    require(hashlib.sha256(transcript.read_bytes()).hexdigest() == document["ocr_sha256"], "archived OCR corrupted")
                    require(document["text"] == normalize_ocr(read(transcript)["text"]), "OCR normalization does not match archived transcript")
                require(extraction["text"] == "\n".join(d["text"] for d in extraction["documents"] if d["text"]), "OCR page composition differs")
            if extraction.get("method") == "structured_external":
                from card_promotions_monitor.external_offers import API_URL, FLYWIRE_OID, valid_redirect
                from zoneinfo import ZoneInfo
                document = read(ROOT / "data/source_documents" / (extraction["document"]["content_hash"] + ".json"))
                require(digest(document["body"]) == extraction["document"]["content_hash"], "external response corrupted")
                payload = json.loads(document["body"])["data"]
                require(extraction["api_url"] == API_URL and payload["offerId"] == FLYWIRE_OID and payload["sourceMarketNameList"] == ["台灣地區"], "wrong external offer or market")
                require(valid_redirect(extraction.get("redirect_target", "")), "external redirect binding differs")
                require(activity["start_date"] == datetime.fromtimestamp(payload["offerStartDate"]/1000, ZoneInfo("Asia/Taipei")).date().isoformat(), "external start date/timezone differs")
                require(activity["end_date"] == payload["endDate"], "external end date differs")
            if extraction.get('plan_id') == 'reviewed_html_scopes_v1':
                from card_promotions_monitor.reviewed_html import native_offers
                original=read(ROOT/'data/source_documents'/(receipt['content_hash']+'.json'))
                plan=read(ROOT/'config/source_html_plans.json')[activity['source_url']]
                expected={row['id']:row for row in native_offers(activity,original['body'],receipt,plan)}.get(activity['id'])
                require(expected is not None and expected['title']==activity['title'] and expected.get('official_status')==activity.get('official_status') and expected['terms_raw']==activity['terms_raw'] and expected['source_extraction']==extraction, 'reviewed HTML scope plan binding differs')
            if extraction.get("method") == "html_scoped":
                source_text = parse_page(document_cache[receipt["content_hash"]]["body"], activity["source_url"]).text
                segments = extraction.get("segments", [extraction["text"]])
                require(all(segment in source_text for segment in segments) and extraction["text"] == "\n".join(segments), "scoped HTML not present in source document")
            if extraction.get('method') == 'text_context':
                require(digest(extraction['text']) == extraction['text_hash'], 'parent text context corrupted')
                require(has_parent_context(activity, extraction, capture['activities'], previous_rows),
                        f"parent context is absent from captures and published baseline: {activity['id']}")
            row_actions = {action["id"]: action for action in offer["registration_actions"]}
            require(len(row_actions) == len(offer["registration_actions"]), "duplicate action identity within offer")
            exact = False
            for window in activity["registration_windows"]:
                action = row_actions.get(window.get("action_id"))
                require(action is not None, "window missing its canonical action")
                require(action["offer_id"] == activity["id"] and action["verification"] == window["verification"], "action/window identity or verification differs")
                require(action["opens_at"] == (window["start"] if window["kind"] == "open" else None), "action open time differs")
                require(action["closes_at"] == (window["start"] if window["kind"] == "deadline" else window["end"]), "action close time differs")
                if window["verification"] == "supported" and window["precision"] == "datetime":
                    require(activity["verification"]["scope"] == "supported", "ambiguous scope has a timed reminder")
                    uid = window.get("calendar_uid") or f"{window['action_id']}@card-promotion-radar"
                    start = datetime.fromisoformat(window["start"])
                    if start >= datetime.fromisoformat(candidate["generated_at"]) and activity.get("official_status") not in {"cancelled", "ended_by_official"} and activity["registration_required"]:
                        require(uid not in supported_actions, "same calendar UID belongs to multiple actions")
                        supported_actions[uid] = (activity, window)
                    key = (bank_id, activity["source_url"], offer["source"]["text_hash"], window["kind"], window["start"], window["end"])
                    reminder_scopes[key].append(activity["id"])
                    exact = True
                    actions_count += 1
            require(len(row_actions) == len(activity["registration_windows"]), "action/window counts differ")
            exact_rows += exact
            rewards += bool(offer["reward_rules"])
            review_rows += bool(activity["needs_review"])
        bank_rows.append({"bank_id": bank_id, "bank_name": capture["source_health"]["bank_name"],
                          "source_status": capture["source_health"]["status"],
                          "capture_generated_at": capture["generated_at"], "capture_age_hours": round(age / 3600, 2),
                          "input_listing_rows": len(capture["activities"]), "output_offers": len(rows),
                          "offers_with_document_receipts": receipt_rows, "offers_with_text_only_provenance": len(rows) - receipt_rows,
                          "supported_spend_period_offers": scoped_rows, "supported_reward_offers": rewards,
                          "supported_exact_registration_offers": exact_rows, "supported_exact_registration_actions": actions_count,
                          "review_offers": review_rows, "checks": "passed"})
    duplicates = [ids for ids in reminder_scopes.values() if len(ids) > 1]
    require(not duplicates, f"identical official scope generates duplicate reminders: {duplicates[:3]}")
    require(sum(b["output_offers"] for b in bank_rows) == len(activities), "bank accounting not reconciled")

    reviewed_cases = read(reviewed_cases_path)
    cases = reviewed_cases["cases"]
    require({case["bank_id"] for case in cases} == configured, "source case coverage must include every bank")
    for case in cases:
        require(case["offer_id"] in by_id, f"reviewed source case missing: {case['offer_id']}")
        activity = by_id[case["offer_id"]]
        require(activity["bank_id"] == case["bank_id"], "reviewed case bank differs")
        for field, expected_value in case.get("expected", {}).items():
            require(activity.get(field) == expected_value, f"reviewed case differs: {case['offer_id']} {field}")
        for quote in case.get("source_fragments", []):
            require(quote in activity["terms_raw"], f"reviewed source fragment missing: {case['offer_id']}")
        supported = [w for w in activity["registration_windows"] if w["verification"] == "supported"]
        starts = {w["start"] for w in supported}
        require(set(case.get("required_starts", [])) <= starts, f"reviewed registration missing: {case['offer_id']}")
        require(not set(case.get("forbidden_starts", [])) & starts, f"incorrect registration retained: {case['offer_id']}")
        if "supported_actions" in case:
            require(len(supported) == case["supported_actions"], f"reviewed registration count differs: {case['offer_id']}")
        if "period_verification" in case:
            require(activity["verification"]["spend_period"] == case["period_verification"], "unknown period incorrectly confirmed")

    baseline_bytes = baseline_path.read_bytes()
    baseline = {e["UID"]: e for e in parse_feed_events(baseline_bytes.decode("utf-8"))}
    feed_bytes = (data_root.parent / "calendars/registration.ics").read_bytes()
    events = parse_feed_events(feed_bytes.decode("utf-8"))
    live = {e["UID"]: e for e in events if e.get("STATUS") != "CANCELLED"}
    cancelled = {e["UID"]: e for e in events if e.get("STATUS") == "CANCELLED"}
    require(candidate["calendar_migration"]["baseline_sha256"] == hashlib.sha256(baseline_bytes).hexdigest(), "migration did not use the published feed")
    require(set(live) == set(supported_actions), "feed does not match every supported future action")
    require(set(cancelled) == set(baseline) - set(live), "missing cancellations or never-published tombstones")
    require(not set(live) & set(cancelled), "live and cancelled UID overlap")
    for uid, event in live.items():
        activity, window = supported_actions[uid]
        expected = datetime.fromisoformat(window["start"]).astimezone(timezone.utc)
        require(event["DTSTART"] == expected.strftime("%Y%m%dT%H%M%SZ"), "ICS UTC start differs from action")
        actual_start = datetime.strptime(event["DTSTART"], "%Y%m%dT%H%M%SZ")
        actual_end = datetime.strptime(event["DTEND"], "%Y%m%dT%H%M%SZ")
        require((actual_end - actual_start).total_seconds() == 900, "registration event is not 15 minutes")
        require(event["URL"] == activity["registration_url"].replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;"), "ICS destination differs from verified offer")
        if uid in baseline:
            require(int(event["SEQUENCE"]) > int(baseline[uid].get("SEQUENCE", 0)), "update sequence did not increase")
    for uid, event in cancelled.items():
        require(event["DTSTART"] == baseline[uid]["DTSTART"], "cancellation changed original DTSTART")
        require(event.get("RRULE") == baseline[uid].get("RRULE"), "recurring cancellation lost original rule")
        require(int(event["SEQUENCE"]) > int(baseline[uid].get("SEQUENCE", 0)), "cancellation sequence did not increase")
    # Apply by UID and SEQUENCE, including recurring master cancellation. The
    # remaining active set must converge exactly, with no superseded events.
    simulated_client = dict(baseline)
    for event in events:
        old = simulated_client.get(event["UID"])
        if old is None or int(event.get("SEQUENCE", 0)) >= int(old.get("SEQUENCE", 0)):
            simulated_client[event["UID"]] = event
    remaining = {uid for uid, event in simulated_client.items() if event.get("STATUS") != "CANCELLED"}
    require(remaining == set(live), "subscriber state did not converge")
    return {"status": "passed", "generated_at": candidate["generated_at"],
            "implementation": manifest, "candidate_report_sha256": hashlib.sha256(candidate_path.read_bytes()).hexdigest(),
            "artifact_validation": artifacts, "banks_checked": len(bank_rows), "offers_checked": len(activities),
            "candidate_ui_files_checked": ui_files,
            "source_case_checks": {"status": "passed", "banks": len({case["bank_id"] for case in cases}),
                                   "cases": len(cases), "record_sha256": hashlib.sha256(reviewed_cases_path.read_bytes()).hexdigest(),
                                   "offer_ids": [case["offer_id"] for case in cases]},
            "banks": bank_rows, "calendar_migration": {**candidate["calendar_migration"],
                "live_events": len(live), "cancellation_events": len(cancelled),
                "feed_sha256": hashlib.sha256(feed_bytes).hexdigest(), "subscriber_convergence": "passed",
                "duplicate_uids": 0, "never_published_cancellations": 0},
            "limitations": ["逐銀行驗證涵蓋全部候選方案的資料、原文證據與發布一致性，不等同人工逐條核准。",
                            "部分來源及未知欄位保持隔離；未驗證即時額滿狀態。",
                            "ICS 為檔案與離線訂閱狀態遷移驗證，未在 Apple、Google 或 Outlook 帳戶實際匯入。"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-report", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--baseline-feed", type=Path, required=True)
    parser.add_argument("--captures", type=Path, default=ROOT / "reports/v2-staging")
    parser.add_argument("--reviewed-cases", type=Path, required=True, help="Source-reviewed expectations covering all banks")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.candidate_report, args.data_root, args.baseline_feed, args.captures, args.reviewed_cases)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("status", "banks_checked", "offers_checked", "artifact_validation", "calendar_migration")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
