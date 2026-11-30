import json
import unittest
from copy import deepcopy

from card_promotions_monitor.extractors import _firstbank_rest_page
from card_promotions_monitor.v2 import apply_public_evidence, compile_offer, validate_offer


class ReleaseEvidenceTests(unittest.TestCase):
    def test_firstbank_json_uses_requested_category_and_paging(self):
        payload = {"activityListData": [{"activityTitle": "本分類"}],
                   "activityListDataAllCategory": [{"activityTitle": "其他分類"}],
                   "pageSpacingHtml": "<a title='第3頁'>3</a>"}
        self.assertEqual(_firstbank_rest_page(json.dumps(payload)),
                         ([{"activityTitle": "本分類"}], 3))

    def test_booking_dates_and_unscoped_amounts_stay_out_of_public_decisions(self):
        row = dict(id="example", bank_id="esun", bank_name="玉山", title="住宿活動",
                   merchant="商家", categories=[], source_url="https://www.esunbank.com/",
                   start_date="2026-02-01", end_date="2026-12-31", summary="",
                   terms_raw="住宿活動\n預訂期限 2026/02/01~2026/12/31\n入住期限依旅館規定。抽獎最高贈5,000元。")
        result = compile_offer(deepcopy(row))
        apply_public_evidence(result)
        validate_offer(result)
        self.assertEqual(result["verification"]["spend_period"], "unknown")
        self.assertIsNone(result["max_reward_amount_twd"])
        self.assertFalse(result["registration_windows"])
