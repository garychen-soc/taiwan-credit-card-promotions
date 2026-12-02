"""Apply field decisions bound to one offer's terms and an identified source."""
from .v2 import evidence, scoped_derivation_text


def apply_clauses(item, review):
    offer = item["offer_v2"]
    fields = item["verification"]
    scope = scoped_derivation_text(item["terms_raw"], item["title"])
    kinds = set(fields.get("benefit_types", []))
    heading = review.get("scoped_heading")
    if heading and heading["quote"] in scope:
        source = review["sources"][heading["source"]]
        if source.get("status") == 200 and source.get("sha256") == heading["sha256"]:
            item["title"] = offer["title"] = heading["quote"]
            fields["title"] = "supported"
            offer["title_source"] = {"url": source["url"], "quote": heading["quote"]}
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
    cash = review.get("cash_amount")
    if cash and cash["quote"] in scope and any(f.get("value") == "cashback" and f["quote"] == cash["quote"] for f in display):
        from .semantics import reward_claims, reward_unit
        amount = cash["amount"]
        if not any(c["kind"] == "amount" and c["value"] == amount and reward_unit(c) == "TWD"
                   for c in reward_claims(cash["quote"])):
            raise ValueError("Review amount differs from the issuer terms for " + item["id"])
        proof = evidence(item["terms_raw"], cash["quote"], "reward", item["source_url"])
        offer["evidence"].append(proof)
        offer["reward_rules"] = [{"kind": "amount", "unit": "TWD", "value": amount,
                                  "conditions": cash["quote"], "evidence_id": proof["id"]}]
        item.update(max_reward_amount_twd=amount, reward_label=f"NT${amount:,} 回饋")
        bonus = cash.get("bonus_amount")
        if bonus:
            quote = cash["bonus_quote"]
            if not any(f["field"] == "reward" and f["quote"] == quote for f in display) or not any(
                    c["kind"] == "amount" and c["value"] == bonus and reward_unit(c) == "TWD" for c in reward_claims(quote)):
                raise ValueError("Unverified additional cash award for " + item["id"])
            extra = evidence(item["terms_raw"], quote, "reward", item["source_url"])
            offer["evidence"].append(extra)
            offer["reward_rules"].append({"kind": "amount", "unit": "TWD", "value": bonus,
                                         "conditions": quote, "evidence_id": extra["id"]})
            item.update(max_reward_amount_twd=max(amount, bonus),
                        reward_label=f"NT${amount:,} 回饋，符合限時加碼條件再贈 NT${bonus:,}")
        item["high_return"] = item["max_reward_amount_twd"] >= 500
        fields["reward"] = "supported"
    fields["benefit_types"] = sorted(kinds)
    if kinds and fields["reward"] != "supported":
        fields["review_notes"]["reward"] = "優惠形式及適用條件見下方官方條款。可比較的回饋數值仍待確認。"
    offer["issuer_review"]["field_clauses"] = display
