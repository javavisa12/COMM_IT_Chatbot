import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import maximo_service as ms
from backend.services import wo_lifecycle as wl
from backend.services.agent_service import plan_action
from backend.services.gateway_tools import match_gateway_request

WO = {"workorderid": 7, "wonum": "SG1-W00017", "siteid": "SG1", "status": "APPR", "description": "Fan",
      "href": "https://mx.example.com/maximo/api/os/mxapiwo/X"}
ASSIGNMENT = {"wfassignmentid": 132, "assignstatus": "ACTIVE", "processname": "GB_WO", "description": "TASK 7",
              "assigncode": "MAXADMIN", "nodeid": 7, "ownertable": "WORKORDER", "ownerid": 7,
              "startdate": "2026-10-25T09:49:00+08:00",
              "href": "https://mx.example.com/maximo/api/os/mxapiwfassignment/A",
              "wfaction": [{"actionid": 7, "instruction": "INPUT 8", "ispositive": True}]}


def _domain():
    values = dict(ms.WO_STATUS_DEFAULTS)
    values["WPCOND"] = ("APPR", "Waiting on plant cond")
    ms._WO_STATUS_CACHE.update(at=time.time(), values=values)


def _response(ok=True, payload=None, location=None):
    response = MagicMock(ok=ok, text=json.dumps(payload or {}), headers={"Location": location} if location else {})
    response.json.return_value = payload or {}
    return response


class StatusDomainTests(unittest.TestCase):
    def setUp(self):
        _domain()

    def test_synonyms(self):
        self.assertEqual(ms.internal_wo_status("WPCOND"), "APPR")
        self.assertEqual(ms.wo_status_label("WPCOND"), "WPCOND – Waiting on plant cond")


class MatchingTests(unittest.TestCase):
    def test_gateway_questions(self):
        self.assertEqual(match_gateway_request("show my inbox"), ("workflow_inbox", {}))
        self.assertEqual(match_gateway_request("who approved work order 1000 at BEDFORD"),
                         ("work_order_status_history", {"wonum": "1000", "siteid": "BEDFORD"}))
        self.assertEqual(match_gateway_request("next steps for wo 2006")[0], "work_order_next_steps")
        self.assertIsNone(match_gateway_request("how many open work orders"))

    def test_planner(self):
        plan = plan_action("reject wo 2006 memo wrong asset", ["BEDFORD"])
        self.assertEqual(plan, {"tool": "route_workflow",
                                "arguments": {"wonum": "2006", "accept": False, "memo": "wrong asset"}})
        self.assertTrue(plan_action("route WO 2006 at BEDFORD", ["BEDFORD"])["arguments"]["accept"])


class WorkflowServiceTests(unittest.TestCase):
    def setUp(self):
        _domain()
        self.patches = [patch.object(ms, "find_work_order", return_value=(WO, None)),
                        patch.object(ms, "get_active_wf_assignments", return_value=[ASSIGNMENT])]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_route_posts_complete_assignment(self):
        with patch.object(ms.requests, "post", return_value=_response()) as post:
            result = ms.route_workflow("SG1-W00017", "SG1", accept=False, memo="wrong asset")
        url = post.call_args.args[0]
        self.assertTrue(url.startswith(ASSIGNMENT["href"] + "?action=wsmethod:completeAssignment"))
        self.assertEqual(post.call_args.kwargs["json"], {"memo": "wrong asset", "accepted": False})
        self.assertEqual(post.call_args.kwargs["headers"]["x-method-override"], "PATCH")
        self.assertTrue(result["success"])
        self.assertEqual(result["next_assignments"][0]["task"], "TASK 7")

    def test_input_node_returns_choices(self):
        payload = {"member": [{"actionid": "8", "instruction": "Send to planner"},
                              {"actionid": "9", "instruction": "Close"}]}
        with patch.object(ms.requests, "post",
                          return_value=_response(payload=payload, location="https://mx.example.com/maximo/api/x")):
            with patch.object(ms, "BASE_URL", "https://web.example.com/maximo"):
                result = ms.route_workflow("SG1-W00017", "SG1")
        self.assertTrue(result["needs_choice"])
        self.assertEqual([o["actionid"] for o in result["options"]], ["8", "9"])

    def test_choice_rejects_foreign_location(self):
        with patch.object(ms, "BASE_URL", "https://web.example.com/maximo"), \
             patch.object(ms.requests, "post") as post:
            result = ms.choose_workflow_option("SG1-W00017", "SG1", "https://evil.test/x", "8")
        self.assertFalse(result["success"])
        post.assert_not_called()

    def test_no_assignment(self):
        with patch.object(ms, "get_active_wf_assignments", return_value=[]), \
             patch.object(ms.requests, "post") as post:
            result = ms.route_workflow("SG1-W00017")
        self.assertFalse(result["success"])
        post.assert_not_called()


class AnswerTests(unittest.TestCase):
    def setUp(self):
        _domain()

    def test_inbox_folds_duplicates_and_flags_stranded(self):
        finished = {**ASSIGNMENT, "ownerid": 8, "nodeid": 11}
        with patch.object(ms, "get_active_wf_assignments", return_value=[ASSIGNMENT, ASSIGNMENT, finished]), \
             patch.object(ms, "get_object", return_value={"member": [
                 WO, {"workorderid": 8, "wonum": "SG1-W00022", "siteid": "SG1", "status": "COMP"}]}):
            text = wl.workflow_inbox()
        self.assertIn("2 items waiting (3 active assignments)", text)
        self.assertIn("2 assignments for this step", text)
        self.assertIn("assignment looks stranded", text)
        self.assertIn("(#say-route%20WO%20SG1-W00017%20at%20SG1)", text)

    def test_history_names_approver(self):
        rows = [{"status": "WAPPR", "changedate": "2026-10-24T17:43:00+08:00", "changeby": "A"},
                {"status": "WPCOND", "changedate": "2026-10-26T15:05:00+08:00", "changeby": "BOB"}]
        with patch.object(ms, "get_wo_status_history", return_value=(WO, rows, None)):
            text = wl.work_order_status_history("SG1-W00017")
        self.assertIn("Approved by **BOB** on 26 Oct 2026", text)

    def test_next_steps_in_workflow_and_final(self):
        with patch.object(ms, "find_work_order", return_value=(WO, None)), \
             patch.object(ms, "get_active_wf_assignments", return_value=[ASSIGNMENT]):
            self.assertIn("in a workflow", wl.work_order_next_steps("SG1-W00017"))
        with patch.object(ms, "find_work_order", return_value=({**WO, "status": "CLOSE"}, None)), \
             patch.object(ms, "get_active_wf_assignments", return_value=[]):
            self.assertIn("final status", wl.work_order_next_steps("SG1-W00017"))


class RouterFlowTests(unittest.TestCase):
    def setUp(self):
        _domain()
        import backend.routers as r
        self.r = r
        r.PENDING_ACTIONS.pop("latest", None)

    def test_approve_in_workflow_becomes_route(self):
        r = self.r
        with patch.object(r, "find_work_order_for_approval", return_value=({**WO, "status": "WAPPR"}, None)), \
             patch.object(r, "work_order_assignments", return_value=[ASSIGNMENT]):
            text = r._plan_agent_action("approve work order SG1-W00017")
        self.assertIn("Accept workflow step", text)
        self.assertIn("approved by routing the workflow", text)
        self.assertEqual(r._peek_pending_plan()[0]["tool"], "route_workflow")

    def test_cancel_clears_plan(self):
        r = self.r
        r._set_pending_plan({"tool": "approve_work_order", "arguments": {}}, "q")
        self.assertIn("Cancelled", r.handle_pending_reply("cancel"))
        self.assertIsNone(r._peek_pending_plan()[0])

    def test_choice_flow(self):
        r = self.r
        data = {"success": True, "needs_choice": True, "wonum": "SG1-W00017", "siteid": "SG1",
                "location": "https://mx.example.com/loc",
                "options": [{"actionid": "8", "instruction": "Send to planner"}]}
        text = r._workflow_result_answer("route_workflow", data, "route WO SG1-W00017")
        self.assertIn("needs a decision", text)
        self.assertIn("Send to planner", text)
        self.assertIn("This step needs a choice", r.handle_pending_reply("YES"))
        done = SimpleNamespace(content=[SimpleNamespace(text=json.dumps(
            {"success": True, "wonum": "SG1-W00017", "siteid": "SG1", "status": "APPR", "next_assignments": []}))])
        with patch.object(r, "_run_mcp_tool", return_value=done) as run:
            text = r.handle_pending_reply("1")
        self.assertEqual(run.call_args.args[1]["actionid"], "8")
        self.assertIn("Workflow choice – done", text)


if __name__ == "__main__":
    unittest.main()
