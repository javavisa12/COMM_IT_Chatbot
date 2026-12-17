import time
import unittest
from datetime import date
from unittest.mock import patch

import maximo_service as ms
from backend.services import wo_filters as f

TODAY = date(2026, 12, 14)


def setUpModule():
    values = dict(ms.WO_STATUS_DEFAULTS)
    values["WPCOND"] = ("APPR", "Waiting on plant cond")
    ms._WO_STATUS_CACHE.update(at=time.time() + 10 ** 6, values=values)


def parse(question, site=None):
    return f.parse(question, site=site, today=TODAY)


class ParseTests(unittest.TestCase):
    def test_status_words_and_negation(self):
        self.assertEqual(parse("work orders that are in progress")[0]["statuses"], ["INPRG"])
        self.assertEqual(parse("work orders not approved yet")[0]["statuses"], ["WAPPR"])
        self.assertEqual(parse("work orders in progress or waiting for material")[0]["statuses"], ["INPRG", "WMATL"])
        spec = parse("open work orders not in progress")[0]
        self.assertTrue(spec["open"])
        self.assertEqual(spec["exclude_statuses"], ["INPRG"])

    def test_synonyms_included(self):
        self.assertIn('status in ["APPR","WPCOND"]', f.where(parse("approved work orders")[0]))
        self.assertEqual(parse("WPCOND work orders")[0]["status_codes"], ["WPCOND"])

    def test_type_priority_asset_people_keyword(self):
        spec = parse("unassigned emergency priority 1 and 2 work orders for asset 11430 about pump")[0]
        self.assertEqual(spec["worktypes"], ["EM"])
        self.assertEqual(spec["priorities"], [1, 2])
        self.assertEqual(spec["asset"], "11430")
        self.assertTrue(spec["unassigned"])
        self.assertEqual(spec["keyword"], "pump")
        clause = f.where(spec)
        for part in ('worktype="EM"', "wopriority in [1,2]", 'owner!="*"', 'description="%pump%"', "istask=0"):
            self.assertIn(part, clause)
        self.assertNotIn("CM", f.where(parse("work order status breakdown")[0]))

    def test_dates(self):
        window = parse("work orders reported this month")[0]["date"]
        self.assertEqual((window["field"], window["from"], window["to"]), ("reportdate", "2026-12-01", None))
        window = parse("completed work orders last week")[0]["date"]
        self.assertEqual((window["field"], window["from"], window["to"]), ("actfinish", "2026-12-07", "2026-12-14"))
        window = parse("work orders closed in March 2025")[0]["date"]
        self.assertEqual((window["field"], window["from"], window["to"]), ("statusdate", "2025-03-01", "2025-04-01"))
        self.assertEqual(parse("work orders since 1 Nov 2024")[0]["date"]["from"], "2024-11-01")
        self.assertEqual(parse("work orders older than 90 days")[0]["date"]["to"], "2026-09-15")

    def test_unparsed_date_and_sort_warn(self):
        self.assertTrue(parse("work orders from the week of the outage")[1])
        self.assertTrue(parse("work orders sorted by colour")[1])
        self.assertEqual(parse("work orders sorted by priority")[0]["sort"][0], "+wopriority")

    def test_overdue(self):
        clause = f.where(parse("overdue work orders", site="BEDFORD")[0])
        self.assertIn('targcompdate<"2026-12-14T00:00:00"', clause)
        self.assertIn('status!="COMP"', clause)

    def test_tasks_optional(self):
        self.assertNotIn("istask", f.where(parse("in progress work orders including tasks")[0]) or "")


class RefinementTests(unittest.TestCase):
    def test_detection(self):
        for text in ("only priority 1", "what about NASHUA", "sort oldest first", "just the emergency ones",
                     "exclude cancelled", "overdue only"):
            self.assertTrue(f.is_refinement(text), text)
        for text in ("show assets at BEDFORD", "what about PO 1067", "work orders at BEDFORD", "hello"):
            self.assertFalse(f.is_refinement(text), text)

    def test_merge(self):
        base = parse("in progress work orders", site="BEDFORD")[0]
        merged = f.merge(base, parse("what about NASHUA", site="NASHUA")[0])
        self.assertEqual((merged["site"], merged["statuses"]), ("NASHUA", ["INPRG"]))
        self.assertNotIn("keyword", merged)
        merged = f.merge(merged, parse("only open")[0])
        self.assertNotIn("statuses", merged)


class RouterTests(unittest.TestCase):
    def setUp(self):
        import backend.routers as r
        self.r = r
        r.LAST_WO_FILTER.clear()

    def test_list_then_refine(self):
        r = self.r
        calls = []

        def fake_get(obj, **kw):
            calls.append(kw)
            return {"member": [{"wonum": "1", "status": "INPRG", "siteid": "BEDFORD"}]}

        with patch.object(r, "get_object_count", return_value=1), patch.object(r, "get_object", side_effect=fake_get):
            text = r._route_message(r.ChatRequest(message="work orders in bedford that are in progress status"))[0]
            self.assertIn("site BEDFORD · status INPRG", text)
            self.assertIn("Refine:", text)
            text = r._route_message(r.ChatRequest(message="only priority 1"))[0]
        self.assertIn("priority 1", text)
        self.assertIn("wopriority=1", calls[-1]["where"])
        self.assertIn('siteid="BEDFORD"', calls[-1]["where"])

    def test_plain_asset_question_still_asset_history(self):
        self.assertIsNone(self.r.work_order_list_request("work orders for asset 11430"))
        self.assertIsNotNone(self.r.work_order_list_request("priority 1 work orders for asset 11430"))


if __name__ == "__main__":
    unittest.main()
