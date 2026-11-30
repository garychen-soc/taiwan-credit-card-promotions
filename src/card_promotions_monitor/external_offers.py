"""Narrow, issuer-observed external offer verification. Never guess another OID."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import urllib.request
import urllib.error
from urllib.parse import urlsplit, parse_qs
import re
from .documents import receipt_for_body
from .fetch import SystemCurlSession
from .html_tools import strip_html

FLYWIRE_LINK = "https://mstr.cd/4hUrCUc"
FLYWIRE_OID = "202610210001"
API_URL = "https://origin-apac.mastercard.com/website/api/v1/offer-detail"
PAGE_URL = "https://origin-apac.mastercard.com/zh-tw/offers/Flywire?Oid=202610210001&issuerId=&productId="


def valid_redirect(url):
    parsed = urlsplit(url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    return (parsed.scheme == "https" and parsed.hostname == "specials.priceless.com"
            and parsed.path == "/zh-tw/offers/Flywire" and query.get("Oid") == [FLYWIRE_OID]
            and not any(value for key in ("issuerId", "productId") for value in query.get(key, [])))


def verify_shortlink():
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs): return None
    try:
        urllib.request.build_opener(NoRedirect()).open(FLYWIRE_LINK, timeout=20)
    except urllib.error.HTTPError as exc:
        target = exc.headers.get("Location", "")
        if exc.code in {301, 302, 303, 307, 308} and valid_redirect(target):
            return target
    return None


def verify_external_offer(promotion, destination, *, session_factory=SystemCurlSession):
    if promotion.bank_id != "esun" or destination != FLYWIRE_LINK:
        return False
    try:
        target = verify_shortlink()
        if not target:
            return False
        with session_factory(["origin-apac.mastercard.com"]) as session:
            response, payload = session.fetch_json(API_URL, json_body={
                "language": "ZH", "sourceMarketCountry": "TW", "offerId": FLYWIRE_OID})
        data = payload["data"]
        if response.status_code != 200 or payload["code"] != 1 or data["offerId"] != FLYWIRE_OID:
            return False
        if data.get("sourceMarketNameList") != ["台灣地區"] or data.get("offerTitle") != "Flywire":
            return False
        terms = strip_html(data["offerTermsAndConditions"])
        if "台灣發卡機構所發行之所有萬事達卡信用卡及Debit簽帳金融卡" not in terms:
            return False
        start = datetime.fromtimestamp(data["offerStartDate"] / 1000, ZoneInfo("Asia/Taipei")).date().isoformat()
        end = datetime.fromtimestamp(data["offerEndDate"] / 1000, ZoneInfo("Asia/Taipei")).date().isoformat()
        if data["endDate"] != end:
            return False
        description = strip_html(data["offerDescription"])
        raw = f"活動期間：{start}~{end}\n{data['offerSubTitle']}\n{description}\n參加資格：{terms}"
        receipt = receipt_for_body(response.text)
        promotion.terms_raw = raw
        promotion.start_date, promotion.end_date = start, end
        promotion.merchant = "Flywire"
        promotion.summary = "台灣發行的Mastercard信用卡及簽帳金融卡，透過Flywire支付海外學費享優惠費率；單筆須超過USD 5,000，實際金額以付款前顯示為準。"
        promotion.source_document = {**receipt, "text_coverage": "structured_verified"}
        promotion.source_extraction = {"method": "structured_external", "verification": "supported",
            "page_url": PAGE_URL, "api_url": API_URL, "issuer_observed_link": destination,
            "offer_id": FLYWIRE_OID, "market": "TW", "product_kind": "credit_and_debit_card",
            "redirect_target": target,
            "document": receipt, "structured_period": {"start": start, "end": end,
                "start_field": "offerStartDate", "end_field": "offerEndDate"},
            "text": raw, "review": {"scope": "single", "registration_kind": "payment_flow",
                "suppress_reward": True, "summary": promotion.summary}}
        promotion.source_extraction["attachments"] = [{"url": "https://origin-apac.mastercard.com/mastercard/images/" + name,
            "name": label} for name, label in zip(data.get("pdfPaths", []), data.get("pdfRealNames", []))
            if re.fullmatch(r"[a-f0-9-]{36}\.pdf", name)]
        promotion.last_detail_checked_at = receipt.get("fetched_at", "")
        promotion.review_message = ""
        promotion.needs_review = promotion.review_required = False
        promotion.registration_required = False
        promotion.registration_windows = []
        return True
    except (RuntimeError, ValueError, KeyError, TypeError, OSError):
        return False
