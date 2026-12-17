"""Answer presentation and the query-logic fixes behind the chat answers."""

import io
import contextlib
import unittest
from unittest.mock import patch

from backend.services import presentation as p
from backend.services.agent_service import plan_action

with contextlib.redirect_stdout(io.StringIO()):
    from backend import routers


def where(question, obj):
    with contextlib.redirect_stdout(io.StringIO()):
        return routers.maximo_collection_where(question, obj)


class WhereClauseTests(unittest.TestCase):

    def test_open_work_orders_exclude_closed_and_tasks(self):
        clause = where("how many open work orders are there?", "MXAPIWO")
        for part in ('status!="COMP"', 'status!="CLOSE"', 'status!="CAN"', "istask=0"):
            self.assertIn(part, clause)

    def test_wappr_is_not_also_appr(self):
        self.assertEqual(where("how many work orders are in WAPPR status", "MXAPIWO"), 'status="WAPPR" and istask=0')

    def test_plain_state_words(self):
        self.assertEqual(where("how many assets are operating", "MXAPIASSET"), 'status="OPERATING"')
        self.assertEqual(where("show inactive PMs", "MXAPIPM"), 'status="INACTIVE"')
        self.assertEqual(where("show active PMs", "MXAPIPM"), 'status="ACTIVE"')

    def test_work_order_words(self):
        # Work-order lists exclude task sub-records, like Maximo's own list.
        self.assertEqual(where("show work orders waiting for material", "MXAPIWO"), 'status="WMATL" and istask=0')
        self.assertEqual(where("show emergency work orders", "MXAPIWO"), 'worktype="EM" and istask=0')
        self.assertEqual(where("show high priority work orders", "MXAPIWO"), "wopriority=1 and istask=0")
        self.assertIn('assetnum="11430"', where("show open work orders for asset 11430", "MXAPIWO"))

    def test_open_service_requests(self):
        self.assertEqual(where("show open service requests", "MXAPISR"), routers.OPEN_SR_WHERE)

    def test_work_order_number_ignores_sentence_words(self):
        self.assertIsNone(routers.maximo_work_order_number("monthly work order trend"))
        self.assertEqual(routers.maximo_work_order_number("show work order 1001"), "1001")
        self.assertEqual(routers.maximo_work_order_number("show work order ABC"), "ABC")


class PresentationTests(unittest.TestCase):

    def test_values(self):
        self.assertEqual(p.fmt_value("2021-03-30T15:00:00+08:00"), "30 Mar 2021 15:00")
        self.assertEqual(p.fmt_value("2020-02-07T00:00:00+08:00"), "07 Feb 2020")
        self.assertEqual(p.fmt_value(67923), "67,923")
        self.assertEqual(p.fmt_value(12300.0, "totalcost"), "12,300.00")
        self.assertEqual(p.fmt_value(None), "—")
        self.assertEqual(p.fmt_value(True), "Yes")

    def test_record_card_has_field_header_and_no_duplicates(self):
        card = p.record_card("Contract 1000", [("Status", "Approved"), ("Vendor", "X"), ("Status", "APPR")])
        self.assertTrue(card.startswith("**Contract 1000**"))
        self.assertIn("| Field  | Value    |", card)
        self.assertEqual(card.count("Status"), 1)

    def test_describe_where(self):
        self.assertEqual(p.describe_where('siteid="BEDFORD" and ' + routers.OPEN_WO_WHERE),
                         "site = BEDFORD · open (not completed, closed or cancelled; tasks excluded)")
        self.assertEqual(p.describe_where(None), "no filter (all records)")

    def test_count_answer(self):
        self.assertIn("**1 asset**", p.count_answer("assets", 1, None))
        self.assertIn("**6,759 work orders**", p.count_answer("work orders", 6759, None))

    def test_list_answer_drops_empty_columns_and_notes_truncation(self):
        record = [{"wonum": "1", "status": "APPR", "description": "Pump"}]
        # Complete list: empty columns are dropped.
        self.assertNotIn("Priority", p.list_answer("MXAPIWO", record, total=1))
        # More rows to load: columns are kept so later rows line up, and a Show-more link is added.
        text = p.list_answer("MXAPIWO", record, total=5, where='status="APPR"')
        self.assertIn("**Work orders** — 5 found", text)
        self.assertIn("Priority", text)
        self.assertIn("_Showing 1 of 5._ [Show 4 more](#more-", text)

    def test_list_select_keeps_standard_columns(self):
        self.assertIn("description", p.list_select("MXAPIWO", "wonum,wopriority").split(","))


class ActionTests(unittest.TestCase):

    def test_confirmation_is_plain_language(self):
        text = p.action_confirmation({"tool": "change_work_order_status",
                                      "arguments": {"wonum": "1001", "status": "CLOSE"}})
        self.assertIn("**Please confirm: Change work order status**", text)
        self.assertIn("| New status | CLOSE |", text)
        self.assertNotIn("{", text)

    def test_planner(self):
        sites = ["BEDFORD", "NASHUA"]
        self.assertEqual(plan_action("create a work order for leaking pump at NASHUA", sites)["arguments"],
                         {"description": "Leaking pump", "siteid": "NASHUA"})
        self.assertEqual(plan_action("add work log to work order 1001 saying checked seals", sites)["arguments"],
                         {"wonum": "1001", "text": "checked seals"})

    def test_refusal_is_not_reported_as_done(self):
        from types import SimpleNamespace
        plan = {"tool": "approve_po", "arguments": {"ponum": "1"}}
        result = SimpleNamespace(isError=False, content=[SimpleNamespace(text="**PO 1 was NOT approved** – ⛔ Blocked")])
        with patch("backend.routers._peek_pending_plan", return_value=(plan, "approve po 1")), \
             patch("backend.routers._run_mcp_tool", return_value=result), \
             patch("backend.routers._audit"):
            text = routers._execute_pending_plan("YES")
        self.assertIn("not completed", text)


if __name__ == "__main__":
    unittest.main()
