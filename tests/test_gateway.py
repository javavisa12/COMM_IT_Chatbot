"""Gateway MCP server: tool registry, IBM proxying, routing, and the custom logic."""

import asyncio
import unittest
import unittest.mock
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from mcp.types import CallToolResult, TextContent, Tool

from backend.services import analytics, approval_predictions, business_rules, recommendations
from backend.services.gateway_tools import GATEWAY_TOOLS, GATEWAY_TOOL_HANDLERS, match_gateway_request

# mcp_server redirects print() to stderr (stdout is its stdio protocol channel).
# Import it once here and put print back so other tests that capture stdout work.
import builtins  # noqa: E402
_print = builtins.print
import mcp_server  # noqa: E402
builtins.print = _print


class GatewayServerTests(unittest.TestCase):

    def setUp(self):
        self.server = mcp_server.mcp
        self.remote_tool = Tool(name="apischema", description="Schema tool", inputSchema={"type": "object"})
        self.server._remote = SimpleNamespace(
            list_tools=AsyncMock(return_value=SimpleNamespace(tools=[self.remote_tool])),
            call_tool=AsyncMock(return_value=SimpleNamespace(
                content=[TextContent(type="text", text="{schema}")], isError=False, structuredContent=None,
            )),
        )

    def test_lists_ibm_and_custom_tools(self):
        tools = asyncio.run(self.server.list_tools())
        names = {t.name for t in tools}
        self.assertIn("apischema", names)
        self.assertTrue({fn.__name__ for fn in GATEWAY_TOOLS} <= names)
        ibm = next(t for t in tools if t.name == "apischema")
        self.assertTrue(ibm.description.startswith("[IBM Maximo MCP]"))

    def test_proxies_ibm_tool_calls(self):
        result = asyncio.run(self.server.call_tool("apischema", {"api": "mxapiwo"}))
        self.assertIsInstance(result, CallToolResult)
        self.assertEqual(result.content[0].text, "{schema}")
        self.server._remote.call_tool.assert_awaited_once_with("apischema", {"api": "mxapiwo"})

    def test_ibm_outage_keeps_custom_tools(self):
        self.server._remote.list_tools = AsyncMock(side_effect=ConnectionError("down"))
        names = {t.name for t in asyncio.run(self.server.list_tools())}
        self.assertNotIn("apischema", names)
        self.assertIn("predict_po_approval", names)

    def test_hybrid_overlay_has_gateway_tools(self):
        from maximo_mcp_client import OVERLAY_TOOL_HANDLERS
        self.assertTrue(set(GATEWAY_TOOL_HANDLERS) <= set(OVERLAY_TOOL_HANDLERS))


class RoutingTests(unittest.TestCase):

    def test_matches(self):
        cases = {
            "recommend actions for asset A14DM999": ("recommend_asset_actions", {"assetnum": "A14DM999"}),
            "what should we focus on in maintenance?": ("recommend_maintenance_priorities", {}),
            "will PO 1067 be approved?": ("predict_po_approval", {"ponum": "1067"}),
            "predict approval for PR 1017": ("predict_pr_approval", {"prnum": "1017"}),
            "which PRs are likely to be approved": ("predict_pending_approvals", {"doc_type": "PR"}),
            "can I approve PO 1067": ("validate_po_approval", {"ponum": "1067"}),
            "show backlog aging": ("work_order_backlog_aging", {}),
            "pm compliance": ("pm_compliance", {}),
        }
        for question, expected in cases.items():
            self.assertEqual(match_gateway_request(question), expected, question)

    def test_leaves_other_routes_alone(self):
        for question in ("approve PO 1067", "morning brief", "asset history A14DM999",
                         "maintenance dashboard", "show pending PO approvals", "show work order 1001"):
            self.assertIsNone(match_gateway_request(question), question)


class BusinessRuleTests(unittest.TestCase):

    def test_po_blockers(self):
        findings = business_rules.check_po_record({"status": "WAPPR", "vendor": None, "totalcost": 0})
        messages = " ".join(m for _, m in findings)
        self.assertTrue(business_rules.has_blockers(findings))
        self.assertIn("no vendor", messages)
        self.assertIn("total is 0", messages)

    def test_po_limit_only_when_configured(self):
        po = {"status": "WAPPR", "vendor": "ACME", "totalcost": 50000}
        with patch.dict("os.environ", {"PO_APPROVAL_LIMIT": ""}):
            self.assertEqual(business_rules.check_po_record(po), [])
        with patch.dict("os.environ", {"PO_APPROVAL_LIMIT": "10000"}):
            self.assertEqual(business_rules.check_po_record(po)[0][0], business_rules.WARN)

    def test_approve_po_enforcement_is_opt_in(self):
        with patch("mcp_server.business_rules.check_po_approval",
                   return_value=[(business_rules.BLOCK, "PO has no vendor.")]), \
             patch("mcp_server.maximo_service.approve_po", return_value={"ok": True}) as approve:
            with patch.dict("os.environ", {"ENFORCE_BUSINESS_RULES": "true"}):
                self.assertIn("NOT approved", mcp_server.approve_po("1"))
            approve.assert_not_called()
            with patch.dict("os.environ", {"ENFORCE_BUSINESS_RULES": "false"}):
                self.assertEqual(mcp_server.approve_po("1"), {"ok": True})


class PredictionTests(unittest.TestCase):

    HISTORY = [
        {"ponum": str(i), "status": "APPR", "vendor": "ACME", "totalcost": 100.0 + i,
         "orderdate": "2024-01-01T00:00:00+00:00", "statusdate": "2024-01-03T00:00:00+00:00"}
        for i in range(20)
    ]

    def test_clean_po_scores_high(self):
        po = {"ponum": "X", "status": "WAPPR", "vendor": "ACME", "totalcost": 105.0,
              "statusdate": "2024-06-01T00:00:00+00:00"}
        result = approval_predictions.score_document(
            po, self.HISTORY, "PO", now=datetime(2024, 6, 2, tzinfo=timezone.utc))
        self.assertEqual(result["band"], "High")
        self.assertEqual(result["typical_days"], 2)
        self.assertEqual(result["waiting_days"], 1)

    def test_blocker_caps_likelihood(self):
        po = {"ponum": "X", "status": "WAPPR", "vendor": "", "totalcost": 105.0}
        result = approval_predictions.score_document(po, self.HISTORY, "PO")
        self.assertLessEqual(result["likelihood"], 0.25)
        self.assertEqual(result["band"], "Low")

    def test_already_decided_po_is_not_predicted(self):
        with patch("backend.services.approval_predictions.get_object",
                   return_value={"member": [{"ponum": "1", "status": "APPR", "statusdate": "2023-02-07"}]}):
            text = approval_predictions.predict_approval("PO", "1")
        self.assertIn("not waiting for approval", text)


class RecommendationTests(unittest.TestCase):

    def test_rules(self):
        recs = recommendations.evaluate_rules({
            "corrective_recent": 6, "emergency_recent": 3, "active_pms": 0,
            "overdue_pms": [{"pmnum": "PM1", "nextdate": "2024-01-01", "description": "Lube"}],
            "waiting_material": 1, "stale_open_wos": 0, "top_failure_codes": [("PUMPS", 4)],
        })
        actions = [r["action"] for r in recs]
        self.assertIn("Run a root-cause analysis on repeat failures", actions)
        self.assertIn("Create a preventive maintenance (PM) plan for this asset", actions)
        self.assertIn("Schedule overdue PM PM1", actions)
        self.assertEqual(recs[0]["priority"], "High")
        self.assertEqual(recs[-1]["priority"], "Medium")

    def test_quiet_asset_gets_no_recommendations(self):
        self.assertEqual(recommendations.evaluate_rules({
            "corrective_recent": 0, "emergency_recent": 0, "active_pms": 2, "corrective_all_time": 1,
        }), [])


class AnalyticsTests(unittest.TestCase):

    def test_backlog_buckets_add_up_and_show_missing_dates(self):
        counts = iter([100, 10, 20, 30, 15, 5])  # total, then the 5 buckets (sum 80)
        with patch("backend.services.analytics.get_object_count", side_effect=lambda *a, **k: next(counts)) as mock:
            text = analytics.work_order_backlog_aging(today=date(2026, 12, 10))
        self.assertIn("No report date", text)
        self.assertRegex(text, r"No report date +\| +20 \| +20% \|")
        wheres = [c.kwargs["where"] for c in mock.call_args_list]
        self.assertIn('reportdate>="2026-12-03T00:00:00"', wheres[1])
        self.assertIn('reportdate<"2026-12-03T00:00:00"', wheres[2])
        self.assertIn('reportdate<"2025-12-10T00:00:00"', wheres[5])

    def test_pm_compliance(self):
        counts = iter([162, 135, 4])
        with patch("backend.services.analytics.get_object_count", side_effect=lambda *a, **k: next(counts)):
            text = analytics.pm_compliance(today=date(2026, 12, 10))
        self.assertRegex(text, r"On schedule +\| +27 \| +17% \|")


if __name__ == "__main__":
    unittest.main()


class IbmSchemaTests(unittest.TestCase):
    """The chatbot's use of IBM's Maximo MCP server (apischema)."""

    SCHEMA = {
        "required": ["siteid", "status", "actlabcost"],
        "properties": {
            "wonum": {"type": "string", "maxLength": 25, "title": "Work Order", "default": "&AUTOKEY&"},
            "description": {"type": "string", "maxLength": 100, "title": "Description"},
            "wopriority": {"type": "integer", "maxLength": 11, "title": "Priority",
                           "minimum": -2147483648.0, "maximum": 2147483647.0,
                           "description": "Importance of the work order."},
            "siteid": {"type": "string", "maxLength": 8, "title": "Site"},
            "status": {"type": "string", "maxLength": 16, "title": "Status"},
            "actlabcost": {"type": "number", "title": "Actual Labor Cost"},
            "estlabcost": {"type": "number", "title": "Estimated Labor Cost"},
        },
    }

    def test_question_detection(self):
        from backend.services.maximo_schema import schema_question
        self.assertEqual(schema_question("what fields does a work order have?")["mode"], "search")
        self.assertEqual(schema_question("which fields are required to create an asset?"),
                         {"api": "mxapiasset", "mode": "required", "words": unittest.mock.ANY})
        self.assertEqual(schema_question("what does wopriority mean?")["words"], ["wopriority"])
        self.assertEqual(schema_question("show me the PO schema")["api"], "mxapipo")
        for not_schema in ("set field description on work order 1001 to pump", "show work order 1001",
                           "create a work order for leaking pump", "morning brief"):
            self.assertIsNone(schema_question(not_schema), not_schema)

    def test_answers(self):
        from backend.services.maximo_schema import format_schema_answer
        field = format_schema_answer(self.SCHEMA, {"api": "mxapiwo", "mode": "field", "words": ["wopriority"]})
        self.assertIn("Importance of the work order.", field)
        self.assertIn("up to 11 digits", field)
        required = format_schema_answer(self.SCHEMA, {"api": "mxapiwo", "mode": "required", "words": []})
        self.assertIn("you only need to give **siteid**", required)
        self.assertIn("Maximo – defaults to 0", required)
        search = format_schema_answer(self.SCHEMA, {"api": "mxapiwo", "mode": "search", "words": ["labor", "cost"]})
        self.assertIn("actlabcost", search)
        self.assertNotIn("wonum ", search)
        self.assertIn("IBM Maximo MCP server", search)

    def test_write_validation(self):
        from backend.services.maximo_schema import validate_tool_arguments
        errors = validate_tool_arguments(
            "create_work_order", {"description": "x" * 101, "siteid": "BEDFORD", "wopriority": "high"}, self.SCHEMA)
        self.assertEqual(len(errors), 2)
        errors = validate_tool_arguments(
            "update_work_order", {"wonum": "1", "siteid": "B", "fields": {"descripton": "Pump"}}, self.SCHEMA)
        self.assertIn("Did you mean `description`", errors[0])
        self.assertEqual(validate_tool_arguments(
            "create_work_order", {"description": "Pump leak", "siteid": "BEDFORD", "wopriority": 2,
                                  "location": None}, self.SCHEMA), [])

    def test_gateway_blocks_bad_write_before_maximo(self):
        server = mcp_server.mcp
        server._remote = SimpleNamespace(
            get_schema=AsyncMock(return_value=self.SCHEMA),
            list_tools=AsyncMock(return_value=SimpleNamespace(tools=[])),
        )
        with patch("mcp_server.maximo_service.create_work_order") as create:
            result = asyncio.run(server.call_tool(
                "create_work_order", {"description": "x" * 150, "siteid": "BEDFORD"}))
        self.assertTrue(result.isError)
        self.assertIn("Not sent to Maximo", result.content[0].text)
        create.assert_not_called()

    def test_ibm_outage_does_not_block_writes(self):
        server = mcp_server.mcp
        server._remote = SimpleNamespace(get_schema=AsyncMock(side_effect=ConnectionError("down")))
        self.assertEqual(asyncio.run(server._schema_check("create_work_order", {"description": "x" * 150})), [])
