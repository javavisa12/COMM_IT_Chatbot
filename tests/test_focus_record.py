"""Follow-ups such as "approve this" resolve to the record discussed just before."""

import unittest
from unittest.mock import patch

import backend.routers as r
from backend import core
from backend.services import focus_record as fr

SITES = {"BEDFORD", "NASHUA"}


def _site_of(text):
    return next((word.upper() for word in text.split() if word.upper() in SITES), None)


def _related(focus, kind):
    table = {("1003", "asset"): (None, "BEDFORD"), ("1003", "location"): ("BOILER", "BEDFORD"),
             ("1148", "asset"): ("11430", "BEDFORD")}
    return table.get((focus["id"], kind))


class FocusTests(unittest.TestCase):
    def setUp(self):
        token = core.activate_session("focus-test-" + self.id()[-20:].replace(".", "_").ljust(32, "x"))
        self.addCleanup(core.deactivate_session, token)
        fr.forget()
        patcher = patch.object(fr, "_site_of", _site_of)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(fr, "_related", _related)
        patcher.start()
        self.addCleanup(patcher.stop)

    def show(self, message, answer="**Record**\n| Field | Value |"):
        fr.after_answer(message, answer)

    def resolved(self, message):
        return fr.resolve(message)[0]

    def test_pronouns_after_a_work_order(self):
        self.show("show work order 1114 at BEDFORD")
        cases = {
            "approve this": "approve work order 1114 at BEDFORD",
            "approve it": "approve work order 1114 at BEDFORD",
            "complete this work order": "complete work order 1114 at BEDFORD",
            "add a worklog to it saying badge printed":
                "add a worklog to work order 1114 at BEDFORD saying badge printed",
            "what is its status": "what is the status of work order 1114 at BEDFORD",
            "who is the supervisor?": "who is the supervisor of work order 1114 at BEDFORD",
            "close that one please": "close work order 1114 at BEDFORD please",
        }
        for message, expected in cases.items():
            self.assertEqual(self.resolved(message), expected, message)

    def test_left_alone(self):
        self.show("show work order 1114 at BEDFORD")
        for message in ["YES", "approve work order 2006", "show the work orders at BEDFORD",
                        "show work orders reported this month", "is it possible to export to excel?",
                        "email me this every morning", "save this view"]:
            self.assertEqual(fr.resolve(message), (message, None, None), message)

    def test_site_comes_from_answer_when_not_in_question(self):
        self.show("show work order 1114", "**Work order 1114**\n| Site | NASHUA |")
        self.assertEqual(self.resolved("approve it"), "approve work order 1114 at NASHUA")

    def test_related_records_of_a_work_order(self):
        self.show("show work order 1148 at BEDFORD")
        self.assertEqual(self.resolved("show its asset"), "show asset 11430 at BEDFORD")
        self.show("show work order 1003 at BEDFORD")
        self.assertEqual(self.resolved("show the location"), "show location BOILER at BEDFORD")
        self.assertEqual(fr.resolve("show its asset")[2], "Work order 1003 at BEDFORD has no asset.")

    def test_asset_work_orders_and_other_types(self):
        self.show("show asset 11430 at BEDFORD")
        self.assertEqual(self.resolved("show its open work orders"),
                         "show open work orders for asset 11430 at BEDFORD")
        self.show("show PO 1067 at BEDFORD")
        self.assertEqual(self.resolved("approve it"), "approve PO 1067 at BEDFORD")

    def test_list_or_missing_record_forgets(self):
        self.show("show work order 1114 at BEDFORD")
        self.show("show open work orders at BEDFORD", "**Work orders** — 552 found\n_Filter: site BEDFORD_")
        self.assertEqual(fr.resolve("approve it")[1], None)

        self.show("show work order 1114 at BEDFORD")
        self.show("show work orders reported today", "No work orders match this request.\n_Filter: today_")
        self.assertEqual(fr.resolve("approve it")[1], None)

        self.show("show work order 9999 at BEDFORD", "Work order **9999** was not found in Maximo.")
        self.assertEqual(fr.resolve("approve it")[1], None)

    def test_expires(self):
        self.show("show work order 1114 at BEDFORD")
        with patch.object(fr.time, "monotonic", return_value=fr.time.monotonic() + fr.FOCUS_TTL_SECONDS + 1):
            self.assertEqual(fr.resolve("approve it")[1], None)

    def test_each_session_has_its_own_record(self):
        self.show("show work order 1114 at BEDFORD")
        token = core.activate_session("other-browser".ljust(40, "y"))
        try:
            self.assertEqual(fr.resolve("approve it")[1], None)
        finally:
            core.deactivate_session(token)


class RouterWrapperTests(unittest.TestCase):
    def setUp(self):
        token = core.activate_session("router-focus".ljust(40, "z"))
        self.addCleanup(core.deactivate_session, token)
        fr.forget()
        self.addCleanup(patch.stopall)
        patch.object(fr, "_site_of", _site_of).start()

    def test_router_sees_the_resolved_message(self):
        seen = []

        def inner(request):
            seen.append(request.message)
            return "**Work order 1114**\n| Field | Value |", True

        with patch.object(r, "_route_resolved_message", side_effect=inner):
            r._route_message(r.ChatRequest(message="show work order 1114 at BEDFORD"))
            r._route_message(r.ChatRequest(message="approve this"))
        self.assertEqual(seen, ["show work order 1114 at BEDFORD", "approve work order 1114 at BEDFORD"])


if __name__ == "__main__":
    unittest.main()
