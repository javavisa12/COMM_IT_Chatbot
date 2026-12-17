import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

import app as app_module
import maximo_service
from backend import core
from backend.routers import _route_message, agent_action_requested, build_prompt, ChatRequest
from backend.services.agent_service import plan_action
from backend.services.use_cases import (
    asset_history_requested,
    get_storeroom_check_answer,
    get_supervisor_morning_brief,
    storeroom_check_requested,
    supervisor_morning_brief_requested,
)
from maximo_mcp_client import HybridMaximoMCPClient


class MaximoMCPAndUseCaseTests(unittest.TestCase):
    def test_hybrid_mcp_uses_remote_tool_when_present_and_overlays_missing_tools(self):
        remote = Mock()
        remote.url = "https://web-mcp.example/mcp"

        async def fake_list_tools(refresh=False):
            return SimpleNamespace(tools=[SimpleNamespace(name="apischema")])

        async def fake_remote_call(name, args):
            return SimpleNamespace(
                content=[SimpleNamespace(text=json.dumps({"properties": {"ticketid": {}, "reportedpriority": {}}}))],
                isError=False,
                structuredContent={"properties": {"ticketid": {}, "reportedpriority": {}}},
            )

        async def fake_get_fields(api):
            return {"ticketid": {}, "reportedpriority": {}}

        remote.list_tools = fake_list_tools
        remote.call_tool = fake_remote_call
        remote.get_fields = fake_get_fields
        remote.get_merged_fields = lambda api, custom_attributes=None: asyncio.sleep(
            0,
            result={
                "ticketid": {"source": "remote_mcp", "schema": {}},
                "reportedpriority": {"source": "remote_mcp", "schema": {}},
                "priority": {"source": "overlay", "schema": {"maps_to": "reportedpriority"}},
            },
        )

        client = HybridMaximoMCPClient(remote_client=remote)
        self.assertTrue(client.status()["local_mcp_on_hold"])

        # 1. Remote tool executes on remote MCP server
        schema_res = asyncio.run(client.call_tool("apischema", {"api": "mxapisr"}))
        self.assertFalse(schema_res.isError)
        self.assertIn("reportedpriority", schema_res.content[0].text)

        # 2. Missing tool overlays on top of maximo_service without local mcp_server.py
        with patch("maximo_service.get_asset", return_value={"member": [{"assetnum": "11340"}]}):
            asset_res = asyncio.run(client.call_tool("search_asset", {"assetnum": "11340"}))
        self.assertFalse(asset_res.isError)
        self.assertIn("11340", asset_res.content[0].text)

        # 3. Merged schema includes remote fields + custom overlay attributes
        merged = asyncio.run(client.get_schema_with_overlay("mxapisr"))
        self.assertEqual(merged["remote_attribute_count"], 2)
        self.assertIn("priority", merged["overlay_attributes"])

    def test_create_sr_sends_reportedpriority_and_fault_planner_routes_to_create_sr(self):
        msg = "Report a fault: pump leaking oil at BEDFORD priority 2"
        self.assertTrue(agent_action_requested(msg))
        plan = plan_action(msg)
        self.assertEqual(plan["tool"], "create_sr")
        self.assertEqual(plan["arguments"]["siteid"], "BEDFORD")
        self.assertEqual(plan["arguments"]["priority"], 2)
        self.assertIn("pump leaking oil", plan["arguments"]["description"])

        with patch("maximo_service.create_record", return_value={"record": {"ticketid": "SR101", "status": "NEW", "reportedpriority": 2}}) as mock_create:
            sr_res = maximo_service.create_sr("pump leaking oil", "BEDFORD", priority=2)

        payload = mock_create.call_args.args[1]
        self.assertEqual(payload["reportedpriority"], 2)
        self.assertNotIn("priority", payload)
        self.assertEqual(sr_res["ticketid"], "SR101")

    def test_supervisor_morning_brief_routes_and_summarizes(self):
        self.assertTrue(supervisor_morning_brief_requested("Supervisor morning brief"))
        with patch("backend.services.use_cases.get_object_count", side_effect=[3, 2, 7, 1, 4]), \
             patch("backend.services.use_cases.get_object", side_effect=[
                 {"member": [{"pmnum": "PM-1", "assetnum": "11340", "nextdate": "2026-01-01", "description": "Oil check"}]},
                 {"member": [{"wonum": "WO-9", "status": "WAPPR", "assetnum": "11340", "description": "Valve burst"}]},
                 {"member": [{"wonum": "WO-10", "status": "APPR", "siteid": "BEDFORD", "description": "Belt inspection"}]},
             ]):
            answer, _ = _route_message(ChatRequest(message="Supervisor morning brief"))

        self.assertIn("Supervisor Morning Brief", answer)
        self.assertRegex(answer, r"\| Overdue active PMs +\| +3 \|")
        self.assertIn("WO-9", answer)
        self.assertIn("WO-10", answer)
        self.assertRegex(answer, r"\| Unassigned open jobs \(no owner or owner group\) +\| +7 \|")
        self.assertRegex(answer, r"\| POs awaiting approval +\| +1 \|")
        self.assertRegex(answer, r"\| PRs awaiting approval +\| +4 \|")
        # A note directly under a table would be parsed as a table row.
        self.assertIn("|\n\n_Showing 1 of 3._", answer)
        self.assertNotIn("incomplete", answer)

    def test_supervisor_morning_brief_marks_failed_queries_unavailable_not_zero(self):
        def count(object_name, where=None):
            if object_name == "MXAPIPM":
                raise RuntimeError("Maximo down")
            return 5

        with patch("backend.services.use_cases.get_object_count", side_effect=count), \
             patch("backend.services.use_cases.get_object", return_value={"member": []}):
            answer = get_supervisor_morning_brief()

        self.assertRegex(answer, r"\| Overdue active PMs +\| Unavailable \|")
        self.assertNotRegex(answer, r"\| Overdue active PMs +\| +0 \|")
        self.assertRegex(answer, r"\| Open emergency work orders +\| +5 \|")
        self.assertIn("1 of 5 Maximo queries failed", answer)

    def test_supervisor_morning_brief_all_failed(self):
        with patch("backend.services.use_cases.get_object_count", side_effect=RuntimeError("down")):
            answer = get_supervisor_morning_brief()

        self.assertNotRegex(answer, r"\| +0 \|")
        self.assertRegex(answer, r"\| POs awaiting approval +\| Unavailable \|")
        self.assertIn("5 of 5 Maximo queries failed", answer)

    def test_supervisor_morning_brief_counts_unassigned_server_side(self):
        with patch("backend.services.use_cases.get_object_count", return_value=0) as mock_count, \
             patch("backend.services.use_cases.get_object", return_value={"member": []}):
            get_supervisor_morning_brief()

        wheres = [c.kwargs.get("where") for c in mock_count.call_args_list]
        self.assertTrue(any('owner!="*"' in w and 'ownergroup!="*"' in w for w in wheres))

    def test_asset_history_on_demand_routes_and_lists_recent_wos(self):
        q = "What was done on asset 11340 last time?"
        self.assertEqual(asset_history_requested(q), "11340")
        with patch("backend.services.use_cases.get_asset", return_value={"member": [{"assetnum": "11340", "description": "Main Pump", "status": "OPERATING", "siteid": "BEDFORD", "location": "PUMP"}]}), \
             patch("backend.services.use_cases.get_object", return_value={"member": [{"wonum": "1001", "status": "COMP", "worktype": "PM", "actfinish": "2026-11-01", "description": "Replaced seal"}]}):
            answer, _ = _route_message(ChatRequest(message=q))

        self.assertIn("Asset History: 11340 – Main Pump", answer)
        self.assertRegex(answer, r"\| 1001 +\| COMP +\| PM ")
        self.assertIn("Replaced seal", answer)
        self.assertIn("| Work order | Status | Type |", answer)

    def test_storeroom_check_routes_and_shows_balances_and_reorders(self):
        q = "Storeroom check for BEARING-01"
        self.assertEqual(storeroom_check_requested(q), "BEARING-01")
        with patch("backend.services.use_cases.get_object_count", side_effect=[1, 1]), \
             patch("backend.services.use_cases.get_object", side_effect=[
            {"member": [{"itemnum": "BEARING-01", "location": "CENTRAL", "siteid": "BEDFORD", "curbaltotal": 12}]},
            {"member": [{"itemnum": "BEARING-01", "location": "CENTRAL", "siteid": "BEDFORD", "binnum": "A1", "curbal": 12}]},
            {"member": [{"prnum": "PR-5", "status": "WAPPR", "description": "Restock bearings"}]},
            {"member": [{"ponum": "PO-9", "status": "APPR", "vendor": "DATACHIP", "description": "Bearings order"}]},
        ]):
            answer, _ = _route_message(ChatRequest(message=q))

        self.assertIn("Storeroom Check: BEARING-01", answer)
        self.assertRegex(answer, r"\| BEARING-01 +\| CENTRAL +\| BEDFORD +\| A1 +\| +12 \|")
        self.assertIn("1 PR(s), 1 PO(s)", answer)
        self.assertRegex(answer, r"\| PO +\| PO-9 +\| APPR +\| DATACHIP")

    def test_manuals_plus_maximo_preserves_both_rag_and_live_maximo_context(self):
        with patch.object(core, "SESSION_FILES", ["/tmp/pump_manual.pdf"]), \
             patch("backend.routers.SESSION_FILES", ["/tmp/pump_manual.pdf"]), \
             patch("backend.routers.build_file_context", return_value="[Source: pump_manual.pdf, chunk 0]\nTorque bolts to 45 Nm."), \
             patch("backend.routers.get_maximo_api_record", return_value={"member": [{"assetnum": "11340", "status": "OPERATING"}]}):
            answer, _ = _route_message(ChatRequest(message="Check asset 11340 against the uploaded manual"))
            self.assertIsNone(answer)  # falls through to LLM build_prompt()
            prompt = build_prompt("Check asset 11340 against the uploaded manual")

        self.assertIn("Torque bolts to 45 Nm.", prompt)
        self.assertIn("11340", prompt)

    def test_mcp_status_endpoint_reports_gateway(self):
        from unittest.mock import AsyncMock
        fake = SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[
            SimpleNamespace(name="apischema", description="[IBM Maximo MCP] schema"),
            SimpleNamespace(name="pm_compliance", description="PM compliance"),
        ])))
        with patch("backend.routers.mcp_client", fake):
            res = TestClient(app_module.app).get("/mcp/status")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["provider"], "gateway")
        self.assertEqual(data["remote_tools"], ["apischema"])
        self.assertEqual(data["gateway_tool_count"], 2)


class MaintenanceKpiTests(unittest.TestCase):
    """KPI definitions shared by the dashboard, the Teams digest and the brief."""

    def _wheres(self, mock_count):
        return {c.args[0] + ":" + str(c.kwargs.get("where")) for c in mock_count.call_args_list}

    def test_every_work_order_kpi_is_open_and_excludes_tasks(self):
        from backend.services.use_cases import MAINTENANCE_KPIS
        for label, object_name, where in MAINTENANCE_KPIS:
            if object_name == "MXAPIWO":
                with self.subTest(label=label):
                    self.assertIn('status!="COMP"', where)
                    self.assertIn('status!="CLOSE"', where)
                    self.assertIn('status!="CAN"', where)
                    self.assertIn("istask=0", where)

    def test_active_pms_filters_on_status(self):
        from backend.services.use_cases import MAINTENANCE_KPIS
        pm = [k for k in MAINTENANCE_KPIS if k[0] == "Active PMs"][0]
        self.assertEqual(pm[2], 'status="ACTIVE"')

    def test_kpi_table_marks_failures_unavailable(self):
        from backend.services.use_cases import maintenance_kpi_table

        def count(object_name, where=None):
            if object_name == "MXAPIPM":
                raise RuntimeError("down")
            return 1234

        with patch("backend.services.use_cases.get_object_count", side_effect=count):
            text = maintenance_kpi_table()
        self.assertRegex(text, r"\| Active PMs +\| Unavailable \|")
        self.assertRegex(text, r"\| Open work orders +\| +1,234 \|")
        self.assertIn("1 of 6 Maximo queries failed", text)

    def test_digest_uses_shared_definitions(self):
        from backend.services.use_cases import format_daily_maintenance_digest
        with patch("backend.services.use_cases.get_object_count", return_value=7) as mock_count:
            text = format_daily_maintenance_digest()
        self.assertIn("Open priority 1 work orders: 7", text)
        self.assertFalse(any(w.endswith(":wopriority=1") or w.endswith(':worktype="EM"')
                             for w in self._wheres(mock_count)))

    def test_dashboard_renders_tables(self):
        from backend import routers
        with patch("backend.services.use_cases.get_object_count", return_value=10), \
             patch("backend.services.analytics.group_count", side_effect=[[("A1", 50), ("A2", 40)], [("P1", 3)]]):
            text = routers.get_maintenance_dashboard()
        self.assertIn("| KPI ", text)
        self.assertRegex(text, r"\| +1 \| A1 +\| +50 \|")
        self.assertRegex(text, r"\| +1 \| P1 +\| +3 \|")
        self.assertNotIn("MAINTENANCE DASHBOARD", text)


class GroupCountTests(unittest.TestCase):

    @patch("maximo_service.API_KEY", "test-key")
    @patch("maximo_service.requests.get")
    def test_group_count_uses_server_side_group_by_and_skips_blank(self, mock_get):
        mock_get.return_value = Mock(status_code=200, json=Mock(return_value=[
            {"assetnum": None, "count": 802},
            {"assetnum": "A14", "count": 577},
            {"assetnum": "A17", "count": 555},
        ]))
        mock_get.return_value.raise_for_status = Mock()
        result = maximo_service.group_count("MXAPIWO", "assetnum", limit=2)
        params = mock_get.call_args.kwargs["params"]
        self.assertEqual(params["gbcols"], "assetnum,count.*")
        self.assertEqual(params["gbsortby"], "-count")
        self.assertEqual(result, [("A14", 577), ("A17", 555)])

    def test_group_count_rejects_bad_column(self):
        with self.assertRaises(ValueError):
            maximo_service.group_count("MXAPIWO", "assetnum;drop")


class FormatterFigureListTests(unittest.TestCase):

    def test_figure_list_gets_metric_count_header(self):
        from backend.services.answer_formatter import format_answer
        text = format_answer("Assets: 5,441\nOpen Work Orders: 6,759\nActive PMs: 162")
        self.assertTrue(text.startswith("| Metric "), text)
        self.assertRegex(text, r"\| Assets +\| 5,441 \|")

    def test_record_keeps_id_title_row(self):
        from backend.services.answer_formatter import format_answer
        text = format_answer("Work Order: 1001\nPriority: 1\nAsset: 11430")
        self.assertTrue(text.startswith("| Work Order | 1001"), text)


class PendingApprovalTableTests(unittest.TestCase):

    def test_po_approvals_render_as_table_with_placeholders(self):
        from backend.services.use_cases import format_pending_po_approvals
        text = format_pending_po_approvals([
            {"ponum": "1001", "vendor": "BEX", "siteid": "MCLEAN", "description": "Laptops"},
            {"ponum": "1087", "vendor": None, "siteid": "BEDFORD", "description": None},
        ])
        self.assertIn("**Purchase orders waiting for approval** — 2", text)
        self.assertIn("| PO   | Vendor | Site    | Description |", text)
        self.assertRegex(text, r"\| 1087 +\| — +\| BEDFORD +\| — +\|")
        self.assertNotIn("None", text)

    def test_pr_approvals_note_when_truncated(self):
        from backend.services.use_cases import format_pending_pr_approvals
        records = [{"prnum": str(n), "requestedby": "WILSON"} for n in range(30)]
        text = format_pending_pr_approvals(records)
        self.assertIn("_Showing 25 of 30._", text)

    def test_empty_approvals(self):
        from backend.services.use_cases import format_pending_po_approvals
        self.assertEqual(format_pending_po_approvals([]), "No POs are waiting for approval.")


class OrderByTests(unittest.TestCase):
    """Maximo oslc.orderBy only accepts +field/-field (400 for "field asc")."""

    def test_normalize_order_by(self):
        cases = {
            "+nextdate": "+nextdate",
            "-reportdate": "-reportdate",
            "nextdate": "+nextdate",
            "nextdate asc": "+nextdate",
            "reportdate DESC": "-reportdate",
            "-a, b desc": "-a,-b",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(maximo_service._normalize_order_by(value), expected)

    def test_normalize_order_by_rejects_bad_input(self):
        for value in ("+a desc", "x;drop", "1abc", ", ,"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    maximo_service._normalize_order_by(value)

    @patch("maximo_service.API_KEY", "test-key")
    @patch("maximo_service.requests.get")
    def test_get_object_sends_oslc_order_by(self, mock_get):
        mock_get.return_value = Mock(status_code=200, json=Mock(return_value={"member": []}))
        mock_get.return_value.raise_for_status = Mock()
        maximo_service.get_object("MXAPIWO", where='assetnum="1"', order_by="-reportdate")
        self.assertEqual(mock_get.call_args.kwargs["params"]["oslc.orderBy"], "-reportdate")


class UseCaseIdExtractionTests(unittest.TestCase):
    """Regression tests: record IDs must survive natural phrasings."""

    def test_asset_history_extracts_asset_number(self):
        cases = {
            "Show asset history for 11430": "11430",
            "asset history for pump P-100": "P-100",
            "What was done on asset 11430 last time?": "11430",
            "work history of asset 11430": "11430",
            "last time we serviced asset #11430": "11430",
            "asset number 11430 history": "11430",
            "asset history for PUMPA": "PUMPA",
        }
        for question, expected in cases.items():
            with self.subTest(question=question):
                self.assertEqual(asset_history_requested(question), expected)

    def test_asset_history_needs_asset_and_history_intent(self):
        self.assertIsNone(asset_history_requested("show asset 11430"))
        self.assertIsNone(asset_history_requested("work order history"))

    def test_storeroom_check_extracts_item_number(self):
        cases = {
            "check stock balance for part 12345": "12345",
            "stock balance of item 0-1234": "0-1234",
            "Is item 0-1234 in stock?": "0-1234",
            "Storeroom check for BEARING-01": "BEARING-01",
            "stock balance for item 0-1234 in storeroom CENTRAL": "0-1234",
            "check stock balance for part 12345 at site BEDFORD": "12345",
            "what is in storeroom CENTRAL": "*",
            "show all stock balances": "*",
        }
        for question, expected in cases.items():
            with self.subTest(question=question):
                self.assertEqual(storeroom_check_requested(question), expected)

    def test_storeroom_reorders_filtered_by_item(self):
        with patch("backend.services.use_cases.get_object", return_value={"member": []}) as mock_get:
            get_storeroom_check_answer("12345")

        wheres = {c.args[0]: c.kwargs.get("where") for c in mock_get.call_args_list}
        self.assertIn('prline.itemnum="12345"', wheres["MXAPIPR"])
        self.assertIn('poline.itemnum="12345"', wheres["MXAPIPO"])

    def test_storeroom_reorders_unfiltered_for_all_items(self):
        with patch("backend.services.use_cases.get_object", return_value={"member": []}) as mock_get:
            get_storeroom_check_answer("*")

        wheres = {c.args[0]: c.kwargs.get("where") for c in mock_get.call_args_list}
        self.assertNotIn("itemnum", wheres["MXAPIPR"])
        self.assertNotIn("itemnum", wheres["MXAPIPO"])


if __name__ == "__main__":
    unittest.main()
