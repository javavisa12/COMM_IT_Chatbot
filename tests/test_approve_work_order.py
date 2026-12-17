import unittest
from unittest.mock import MagicMock, patch

import maximo_service as ms
from backend.services.agent_service import plan_action

SITES = ["BEDFORD", "NASHUA"]


def _wo(status="WAPPR", site="BEDFORD", wonum="2006"):
    return {"wonum": wonum, "siteid": site, "status": status, "description": "Bracket",
            "href": f"https://mx/api/os/mxapiwo/{wonum}{site}"}


def _response(ok=True, payload=None):
    response = MagicMock(ok=ok, text="err")
    response.json.return_value = payload or {}
    return response


class PlannerTests(unittest.TestCase):
    def test_phrasings(self):
        self.assertEqual(plan_action("approve work order 2006", SITES),
                         {"tool": "approve_work_order", "arguments": {"wonum": "2006"}})
        self.assertEqual(plan_action("please approve WO test1001 at NASHUA", SITES)["arguments"],
                         {"wonum": "TEST1001", "siteid": "NASHUA"})
        self.assertEqual(plan_action("approve wo #5008", SITES)["arguments"], {"wonum": "5008"})

    def test_not_confused_with_other_approvals(self):
        self.assertEqual(plan_action("approve PO 1067", SITES)["tool"], "approve_po")
        self.assertIsNone(plan_action("approve work orders for pump", SITES)["tool"])


def _use_status_domain():
    values = dict(ms.WO_STATUS_DEFAULTS)
    values["WPCOND"] = ("APPR", "Waiting on plant cond")
    ms._WO_STATUS_CACHE.update(at=__import__("time").time(), values=values)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        _use_status_domain()

    def _find(self, members):
        return patch.object(ms, "get_object", return_value={"member": members})

    def test_refusals(self):
        with self._find([]):
            self.assertIn("not found", ms.find_work_order_for_approval("1")[1])
        with self._find([_wo(site="BEDFORD"), _wo(site="NASHUA")]):
            record, problem = ms.find_work_order_for_approval("2006")
            self.assertIsNone(record)
            self.assertIn("more than one site (BEDFORD, NASHUA)", problem)
        with self._find([_wo("APPR")]):
            self.assertIn("already approved", ms.find_work_order_for_approval("2006")[1])
        with self._find([_wo("INPRG")]):
            self.assertIn("status is INPRG", ms.find_work_order_for_approval("2006")[1])
        with self._find([_wo("WPCOND")]):  # site synonym of APPR
            self.assertIn("already approved", ms.find_work_order_for_approval("2006")[1])
        with self._find([_wo()]):
            self.assertIsNone(ms.find_work_order_for_approval("2006", "bedford")[1])

    def test_site_filter_sent(self):
        with self._find([_wo()]) as get:
            ms.find_work_order_for_approval("2006", "nashua")
            self.assertEqual(get.call_args.kwargs["where"], 'wonum="2006" and siteid="NASHUA"')

    def test_approve_refused_when_in_workflow(self):
        with self._find([{**_wo(), "workorderid": 5}]), \
             patch.object(ms, "get_active_wf_assignments", return_value=[{"processname": "GB_WO",
                          "description": "TASK 7", "assigncode": "MAXADMIN"}]), \
             patch.object(ms.requests, "post") as post:
            result = ms.approve_work_order("2006")
        self.assertFalse(result["success"])
        self.assertIn("workflow GB_WO", result["message"])
        post.assert_not_called()

    def test_approve_success_reads_status_back(self):
        with self._find([_wo()]), \
             patch.object(ms.requests, "post", return_value=_response()) as post, \
             patch.object(ms.requests, "get", return_value=_response(payload={"status": "APPR"})):
            result = ms.approve_work_order("2006", "BEDFORD")
        self.assertTrue(result["success"])
        self.assertEqual((result["previous_status"], result["status"]), ("WAPPR", "APPR"))
        self.assertEqual(post.call_args.kwargs["json"], {"status": "APPR", "statusiface": True})

    def test_approve_refused_by_maximo(self):
        error = {"Error": {"message": "BMXAA4142E - workflow active"}}
        with self._find([_wo()]), patch.object(ms.requests, "post", return_value=_response(False, error)):
            result = ms.approve_work_order("2006")
        self.assertFalse(result["success"])
        self.assertIn("BMXAA4142E", result["message"])

    def test_no_write_when_not_approvable(self):
        with self._find([_wo("CLOSE")]), patch.object(ms.requests, "post") as post:
            result = ms.approve_work_order("2006")
        self.assertFalse(result["success"])
        post.assert_not_called()


class RouterTests(unittest.TestCase):
    def test_confirmation_pins_site_and_refusal_sets_no_plan(self):
        import backend.routers as r
        no_workflow = patch.object(r, "work_order_assignments", return_value=[])
        no_workflow.start()
        self.addCleanup(no_workflow.stop)
        r.PENDING_ACTIONS.pop("latest", None)
        with patch.object(r, "find_work_order_for_approval", return_value=(_wo(), None)):
            text = r._plan_agent_action("approve work order 2006")
        self.assertIn("Please confirm: Approve work order 2006", text)
        self.assertIn("| Current status | WAPPR", text)
        plan, _ = r._peek_pending_plan()
        self.assertEqual(plan["arguments"], {"wonum": "2006", "siteid": "BEDFORD"})

        r.PENDING_ACTIONS.pop("latest", None)
        with patch.object(r, "find_work_order_for_approval", return_value=(_wo("APPR"), "Work order 2006 is already approved.")):
            text = r._plan_agent_action("approve work order 2006")
        self.assertIn("already approved", text)
        self.assertEqual(r._peek_pending_plan()[0], None)


if __name__ == "__main__":
    unittest.main()
