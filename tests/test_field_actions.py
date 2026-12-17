"""Field-technician actuals: labour, materials, meter readings, failure codes."""

import json
import unittest
from unittest.mock import MagicMock, patch

import backend.routers as r
from backend import core
from backend.services import field_actions as fa
from backend.services.agent_service import plan_action

SITES = ["BEDFORD", "NASHUA"]
WO = {"wonum": "1001", "siteid": "BEDFORD", "status": "APPR", "description": "Pump overhaul",
      "failurecode": "PUMPS", "actlabhrs": 2.0, "actmatcost": 0, "href": "https://mx/api/os/mxapiwo/X"}
DETAIL = {"wonum": "1001", "siteid": "BEDFORD", "href": "https://mx/api/os/mxapiwodetail/X"}
ASSET = {"assetnum": "11430", "siteid": "BEDFORD", "description": "Pump", "href": "https://mx/api/os/mxapiasset/A"}
METERS = {"assetmeter": [{"metername": "RUNHOURS", "active": True, "lastreading": "5,471", "measureunitid": "HOURS"},
                         {"metername": "O-PRESSUR", "active": True, "lastreading": "4,473", "measureunitid": "PSI"}]}


def _response(ok=True, payload=None):
    response = MagicMock(ok=ok, text="err")
    response.json.return_value = payload or {}
    return response


class PlannerTests(unittest.TestCase):
    def test_phrasings(self):
        cases = {
            "report 2.5 hours for WILSON on WO 1001":
                ("report_labor", {"wonum": "1001", "laborcode": "WILSON", "hours": 2.5}),
            "WILSON worked 3h on work order 1001 at BEDFORD":
                ("report_labor", {"wonum": "1001", "laborcode": "WILSON", "hours": 3.0, "siteid": "BEDFORD"}),
            "log 4 hours on wo 1001 by smith craft MECH":
                ("report_labor", {"wonum": "1001", "laborcode": "SMITH", "hours": 4.0, "craft": "MECH"}),
            "used 2 of item 0-0001 from CENTRAL on WO 1001":
                ("record_material", {"wonum": "1001", "itemnum": "0-0001", "quantity": 2.0, "storeloc": "CENTRAL"}),
            "issue 3 x PUMP-SEAL1 to work order 1001":
                ("record_material", {"wonum": "1001", "itemnum": "PUMP-SEAL1", "quantity": 3.0}),
            "enter meter reading 1234 for RUNHOURS on asset 11430":
                ("record_meter_reading", {"assetnum": "11430", "reading": "1234", "metername": "RUNHOURS"}),
            "asset 11430 TEMP meter is 55":
                ("record_meter_reading", {"assetnum": "11430", "reading": "55", "metername": "TEMP"}),
            "complete WO 1001 with problem LEAK cause SEALWORN remedy REPLSEAL":
                ("record_failure_report", {"wonum": "1001", "problem": "LEAK", "cause": "SEALWORN",
                                           "remedy": "REPLSEAL", "complete": True}),
            "record failure codes on wo 1001: problem LEAK, failure class PUMPS":
                ("record_failure_report", {"wonum": "1001", "problem": "LEAK", "failurecode": "PUMPS"}),
        }
        for message, (tool, arguments) in cases.items():
            self.assertEqual(plan_action(message, SITES), {"tool": tool, "arguments": arguments}, message)

    def test_missing_details_are_asked_for(self):
        self.assertIn("Whose hours", plan_action("I worked 2 hours on WO 1001", SITES)["message"])
        self.assertIn("new meter reading", plan_action("record a meter reading for asset 11430", SITES)["message"])

    def test_other_actions_unchanged(self):
        self.assertEqual(plan_action("complete work order 1001", SITES)["tool"], "change_work_order_status")
        self.assertEqual(plan_action("add a work log to wo 1001 saying spent 2 hours", SITES)["tool"], "add_work_log")
        self.assertEqual(plan_action("approve work order 1001", SITES)["tool"], "approve_work_order")


class DetectionTests(unittest.TestCase):
    def test_actions_and_questions(self):
        with patch.object(r, "tool_status_update_request", return_value=False):
            for message in ["report 2 hours for WILSON on WO 1001", "WILSON worked 3h on work order 1001",
                            "used 2 of item 0-0001 on wo 1001", "meter reading 1234 on asset 11430",
                            "asset 11430 TEMP meter is 55", "complete WO 1001 with problem LEAK"]:
                self.assertTrue(r.agent_action_requested(message), message)
            for message in ["how many hours on wo 1001", "show meter readings for asset 11430",
                            "what is the problem code of wo 1001"]:
                self.assertFalse(r.agent_action_requested(message), message)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        self.find = patch.object(fa.ms, "find_work_order", return_value=(dict(WO), None)).start()
        self.get_object = patch.object(fa.ms, "get_object", return_value={"member": [DETAIL]}).start()
        patch.object(fa.ms, "internal_wo_status", side_effect=lambda s: s).start()
        patch.object(fa.ms, "wo_status_label", side_effect=lambda s: s).start()
        self.post = patch.object(fa.requests, "post", return_value=_response()).start()
        self.get = patch.object(fa.requests, "get", return_value=_response(payload={"actlabhrs": 4.5})).start()

    def _labour_objects(self, before, after, crafts=({"craft": "ELECT", "defaultcraft": True},)):
        calls = {"MXAPILABTRANS": iter([before, after])}

        def get_object(name, **kwargs):
            if name == "MXAPILABORCRAFTRATE":
                return {"member": list(crafts)}
            if name == "MXAPILABTRANS":
                return {"member": [{"labtransid": i} for i in next(calls[name])]}
            return {"member": [DETAIL]}
        self.get_object.side_effect = get_object

    def test_labour_creates_a_labour_transaction(self):
        self._labour_objects([7], [7, 8])
        self.post.return_value = _response(payload={"labtransid": 8, "genapprservreceipt": False})
        result = fa.report_labor("1001", "wilson", 2.5, siteid="BEDFORD")
        self.assertTrue(result["success"], result)
        self.assertTrue(self.post.call_args.args[0].endswith("/api/os/mxapilabtrans"))
        self.assertNotIn("x-method-override", self.post.call_args.kwargs["headers"])
        body = self.post.call_args.kwargs["json"]
        self.assertEqual((body["refwo"], body["siteid"], body["laborcode"], body["craft"], body["regularhrs"],
                          body["transtype"]), ("1001", "BEDFORD", "WILSON", "ELECT", 2.5, "WORK"))
        self.assertEqual(result["labtransid"], 8)
        self.assertIn("waiting for approval", result["message"])

    def test_labour_accepted_but_not_created_is_a_failure(self):
        self._labour_objects([7], [7])
        result = fa.report_labor("1001", "WILSON", 1)
        self.assertFalse(result["success"])
        self.assertIn("Nothing was recorded", result["message"])

    def test_labour_needs_a_craft(self):
        self._labour_objects([], [], crafts=())
        self.assertIn("no default craft", fa.report_labor("1001", "WILSON", 1)["message"])
        self.post.assert_not_called()

    def test_refusals(self):
        self.assertFalse(fa.report_labor("1001", "WILSON", 0)["success"])
        self.assertFalse(fa.report_labor("1001", "WILSON", 30)["success"])
        self.find.return_value = (dict(WO, status="CLOSE"), None)
        self.assertIn("does not take actuals", fa.report_labor("1001", "WILSON", 1)["message"])
        self.post.assert_not_called()
        with self.assertRaises(ValueError):
            fa.report_labor("1001", 'WILSON" or 1=1', 1)

    def test_work_order_that_does_not_accept_charges(self):
        self.find.return_value = (dict(WO, chargestore=False), None)
        self.assertIn("Accepts Charges", fa.report_labor("1001", "WILSON", 1, craft="MECH")["message"])
        self.assertIn("Accepts Charges", fa.record_material("1001", "0-0001", 1)["message"])
        self.post.assert_not_called()
        self.get.return_value = _response(payload={"problemcode": "LEAK",
                                                   "failurereport": [{"failurecode": "LEAK", "type": "PROBLEM"}]})
        self.assertTrue(fa.record_failure_report("1001", "LEAK")["success"])

    def test_maximo_error_is_passed_through(self):
        self._labour_objects([], [])
        self.post.return_value = _response(False, {"Error": {"message": "BMXAA1234E - no such labor"}})
        result = fa.report_labor("1001", "NOBODY", 1, craft="MECH")
        self.assertFalse(result["success"])
        self.assertIn("BMXAA1234E", result["message"])

    def test_material_uses_positive_quantity(self):
        self.get.side_effect = [_response(payload={"matusetrans": []}),
                                _response(payload={"matusetrans": [{"matusetransid": 1}]}),
                                _response(payload={"actmatcost": 12.0})]
        result = fa.record_material("1001", "0-0001", 2, storeloc="central")
        self.assertTrue(result["success"], result)
        row = self.post.call_args.kwargs["json"]["matusetrans"][0]
        self.assertEqual(row, {"itemnum": "0-0001", "positivequantity": 2.0, "issuetype": "ISSUE",
                               "siteid": "BEDFORD", "storeloc": "CENTRAL"})

    def test_material_ignored_by_maximo_is_a_failure(self):
        self.get.return_value = _response(payload={"matusetrans": [{"matusetransid": 1}]})
        result = fa.record_material("1001", "0-0001", 2)
        self.assertFalse(result["success"])
        self.assertIn("Nothing was recorded", result["message"])

    def test_failure_codes_then_complete(self):
        self.get.return_value = _response(payload={"problemcode": "LEAK", "failurereport": [
            {"failurecode": "LEAK", "type": "PROBLEM"}, {"failurecode": "WORN", "type": "CAUSE"},
            {"failurecode": "REPLACE", "type": "REMEDY"}]})
        result = fa.record_failure_report("1001", "leak", cause="worn", remedy="replace", complete=True)
        self.assertTrue(result["success"], result)
        first, second = self.post.call_args_list
        self.assertEqual(first.kwargs["json"]["failurereport"], [
            {"failurecode": "LEAK", "type": "PROBLEM"}, {"failurecode": "WORN", "type": "CAUSE"},
            {"failurecode": "REPLACE", "type": "REMEDY"}])
        self.assertEqual(first.kwargs["json"]["failurecode"], "PUMPS")
        self.assertEqual(second.args[0], WO["href"])
        self.assertEqual(second.kwargs["json"], {"status": "COMP", "statusiface": True})

    def test_failure_codes_that_do_not_stick_do_not_complete(self):
        self.get.return_value = _response(payload={"problemcode": None, "failurereport": []})
        result = fa.record_failure_report("1001", "leak", cause="worn", complete=True)
        self.assertFalse(result["success"])
        self.assertIn("did not stick", result["message"])
        self.assertEqual(len(self.post.call_args_list), 1)

    def test_failure_codes_need_a_class(self):
        self.find.return_value = (dict(WO, failurecode=None), None)
        self.assertIn("no failure class", fa.record_failure_report("1001", "LEAK")["message"])
        self.post.assert_not_called()

    def test_meter_reading(self):
        self.get_object.return_value = {"member": [ASSET]}
        self.get.side_effect = [_response(payload=METERS),
                                _response(payload={"assetmeter": [{"metername": "RUNHOURS", "lastreading": "6,000"}]})]
        result = fa.record_meter_reading("11430", "6000", metername="runhours")
        self.assertTrue(result["success"])
        self.assertEqual(self.post.call_args.args[0], ASSET["href"])
        row = self.post.call_args.kwargs["json"]["assetmeter"][0]
        self.assertEqual((row["metername"], row["newreading"]), ("RUNHOURS", "6000"))
        self.assertEqual((result["previous_reading"], result["last_reading_now"]), ("5,471", "6,000"))

    def test_meter_reading_ignored_by_maximo_is_a_failure(self):
        self.get_object.return_value = {"member": [ASSET]}
        self.get.side_effect = [_response(payload=METERS), _response(payload=METERS)]
        result = fa.record_meter_reading("11430", "6000", metername="runhours")
        self.assertFalse(result["success"])
        self.assertIn("still reads 5,471", result["message"])

    def test_meter_must_be_named_when_there_are_several(self):
        asset = dict(ASSET, **METERS)
        self.assertIn("Which meter?", fa.pick_meter(asset)[1])
        self.assertIn("no active meter TEMP", fa.pick_meter(asset, "temp")[1])
        self.assertEqual(fa.pick_meter(asset, "o-pressur")[0]["metername"], "O-PRESSUR")


class RouterFlowTests(unittest.TestCase):
    def setUp(self):
        token = core.activate_session("field-actions".ljust(40, "f"))
        self.addCleanup(core.deactivate_session, token)
        self.addCleanup(patch.stopall)
        patch.object(r, "record_exchange").start()
        patch.object(r, "_audit").start()
        patch.object(r, "generate_response", return_value="(LLM)").start()
        patch.object(r.field_actions, "work_order_for_actuals", return_value=(dict(WO), None)).start()
        self.tool = patch.object(r, "_run_mcp_tool").start()
        r.PENDING_ACTIONS.pop("latest", None)

    def result(self, payload):
        self.tool.return_value = MagicMock(isError=False, content=[MagicMock(text=json.dumps(payload))])

    def test_confirm_pins_site_then_yes_writes(self):
        answer = r._plan_agent_action("report 2.5 hours for WILSON on WO 1001")
        self.assertIn("Please confirm: Report labour", answer)
        self.assertIn("WILSON", answer)
        self.tool.assert_not_called()
        self.result({"success": True, "wonum": "1001", "siteid": "BEDFORD", "laborcode": "WILSON",
                     "hours": 2.5, "actlabhrs_before": 2.0, "actlabhrs_after": 4.5})
        done = r._execute_pending_plan("YES")
        self.tool.assert_called_once_with("report_labor", {"wonum": "1001", "laborcode": "WILSON",
                                                           "hours": 2.5, "siteid": "BEDFORD"})
        self.assertIn("Report labour – done", done)
        self.assertIn("2 → 4.50", done)

    def test_refused_write_is_not_shown_as_done(self):
        r._plan_agent_action("used 2 of item 0-0001 on WO 1001")
        self.result({"success": False, "message": "Maximo refused the material issue: BMXAA0001E"})
        answer = r._execute_pending_plan("YES")
        self.assertIn("not completed", answer)
        self.assertIn("BMXAA0001E", answer)


if __name__ == "__main__":
    unittest.main()
