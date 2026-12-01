import unittest

from card_promotions_monitor.extractors import _registration_windows
from card_promotions_monitor.offer_conditions import enrich_conditions


class OfferConditionTests(unittest.TestCase):
    def activity(self, raw, *, bank="dbs"):
        return {"title": "購物優惠", "bank_id": bank, "terms_raw": raw,
                "source_url": "https://example.org/campaign", "source_extraction": {}, "summary": "",
                "offer_v2": {"evidence": [], "reward_rules": []},
                "verification": {"scope": "supported", "issues": [], "reward": "unknown"}}

    def test_tier_keeps_qualifying_purchase_and_reward(self):
        row = self.activity("單筆分期滿NT$6,000\n送刷卡金NT$900")
        enrich_conditions(row)
        self.assertEqual(row["max_reward_amount_twd"], 900)
        self.assertEqual(row["offer_v2"]["reward_rules"][0]["conditions"], row["terms_raw"])

    def test_native_table_keeps_transaction_type_and_registration(self):
        row = self.activity("交易方式\n刷卡金額\n刷卡金回饋\n單筆且分期(限3/6/10期)\n15,000元\n400元\n登錄時間:2026/12/29 17:00 — 2026/12/31 23:59", bank="kgi")
        enrich_conditions(row)
        self.assertEqual(row["max_reward_amount_twd"], 400)
        self.assertIn("12/29 17:00", row["reward_label"])

    def test_excluded_reward_and_example_stay_out_of_rankings(self):
        row = self.activity("不可併用其他5%現金回饋。舉例享500元刷卡金")
        enrich_conditions(row)
        self.assertEqual(row["offer_v2"]["reward_rules"], [])

    def test_parenthesized_registration_times(self):
        windows = _registration_windows("登錄期間：2026/10/1 (10:00) – 12/31 (23:59)", 2026)
        self.assertEqual([(w.start, w.end) for w in windows],
                         [("2026-10-01T10:00:00+08:00", "2026-12-31T23:59:00+08:00")])

    def test_japan_registration_midnight_rolls_back_to_previous_day(self):
        windows = _registration_windows("登錄期間：2026年12月1日00:30至2026年12月5日12:00（日本時間）", 2026)
        self.assertEqual([(w.start, w.end) for w in windows],
                         [("2026-11-30T23:30:00+08:00", "2026-12-05T11:00:00+08:00")])

    def test_other_benefits_keep_prizes_out_of_numeric_rankings(self):
        from card_promotions_monitor.offer_conditions import classify_source_terms
        row = self.activity("消費滿千享抽獎機會，中獎獲500元刷卡金。分期享零利率。每桌贈保溫杯乙個")
        row["verification"].update(title="supported", spend_period="unknown",
                                   registration="unknown", registration_requirement="unknown")
        enrich_conditions(row)
        classify_source_terms(row)
        self.assertEqual(row["offer_v2"]["reward_rules"], [])
        self.assertEqual(set(row["verification"]["benefit_types"]), {"gift", "installment", "lottery"})

    def test_issuer_cash_table_distinguishes_threshold_reward_and_quota(self):
        row = self.activity("活動門檻\n回饋刷卡金\n限量回饋名額\n單筆分期滿6,000元\n180元\n400份\n單筆分期滿12,000元\n360元\n注意事項", bank="ubot")
        enrich_conditions(row)
        self.assertEqual(row["max_reward_amount_twd"], 360)
        self.assertEqual([r["value"] for r in row["offer_v2"]["reward_rules"]], [180, 360])
        self.assertIn("回饋刷卡金", row["offer_v2"]["evidence"][-1]["quote"])
