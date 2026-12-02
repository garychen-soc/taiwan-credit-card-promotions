"""Apply field decisions bound to one offer's terms and an identified source."""
from .v2 import evidence, scoped_derivation_text


def apply_clauses(item, review):
    offer = item["offer_v2"]
    fields = item["verification"]
    scope = scoped_derivation_text(item["terms_raw"], item["title"])
    kinds = set(fields.get("benefit_types", []))
    display = []
    for fact in review.get("field_clauses", []):
        quote = fact["quote"]
        if quote not in scope:
            continue
        proof = evidence(item["terms_raw"], quote, "offer_condition", item["source_url"])
        sources = review["sources"]
        source = sources[fact["source"]]
        if source.get("sha256") != fact["source_sha256"] or source.get("status") != 200:
            raise ValueError(f"Unbound issuer field decision for {item['id']}")
        kind = fact["field"]
        if kind == "benefit":
            kinds.add(fact["value"])
        if kind == "merchant_rates":
            item["reward_label"] = fact["value"]
        if kind == "registration_rule" and fields["registration"] != "supported":
            fields["review_notes"]["registration"] = quote
        label = fact["value"] if kind == "benefit" else kind
        clauses = offer.setdefault("condition_clauses", [])
        row = next((entry for entry in clauses if entry["evidence_id"] == proof["id"]), None)
        if row is None:
            if not any(p["id"] == proof["id"] for p in offer["evidence"]):
                offer["evidence"].append(proof)
            clauses.append({"fields":[label], "evidence_id":proof["id"]})
        elif label not in row["fields"]:
            row["fields"].append(label)
        display.append(fact)
    fields["benefit_types"] = sorted(kinds)
    if kinds and fields["reward"] != "supported":
        fields["review_notes"]["reward"] = "優惠形式及適用條件見下方官方條款。可比較的回饋數值仍待確認。"
    offer["issuer_review"]["field_clauses"] = display
