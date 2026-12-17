import asyncio
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import UploadFile
from fastapi.testclient import TestClient

import app as app_module
import maximo_service
from backend import chat_history, core
from backend.routers import history_details, history_meta, maybe_update_summary
from backend.services import file_service, rag_service
from mcp_client import MaximoMCPClient


class UpgradeTests(unittest.TestCase):
    @patch("maximo_service.API_KEY", "test-key")
    @patch("maximo_service.requests.post")
    @patch("maximo_service.get_tool")
    def test_change_tool_status_updates_without_recursion(self, mock_get_tool, mock_post):
        mock_get_tool.side_effect = [
            {"member": [{"itemnum": "T-10", "siteid": "BEDFORD", "location": "TOOLROOM", "href": "https://maximo/tool/1"}]},
            {"member": [{"itemnum": "T-10", "status": "NOTACTIVE"}]},
        ]
        post_resp = Mock(ok=True, status_code=200)
        mock_post.return_value = post_resp

        result = maximo_service.change_tool_status("T-10", "notactive")

        self.assertTrue(result["success"])
        self.assertEqual(result["status"], "NOTACTIVE")
        mock_post.assert_called_once()
        self.assertEqual(mock_post.call_args.kwargs["json"]["status"], "NOTACTIVE")

    def test_sanitize_upload_filename_prevents_traversal_and_bad_extensions(self):
        self.assertEqual(
            file_service.sanitize_upload_filename("../../etc/report.pdf"),
            "report.pdf",
        )
        self.assertEqual(
            file_service.sanitize_upload_filename("C:\\fakepath\\data.xlsx"),
            "data.xlsx",
        )
        with self.assertRaises(ValueError):
            file_service.sanitize_upload_filename("../../evil.exe")

    def test_save_uploaded_file_rejects_oversized_upload(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(core, "UPLOAD_DIR", tmpdir), \
                 patch.object(file_service, "MAX_UPLOAD_BYTES", 10):
                upload = UploadFile(
                    filename="../big.txt",
                    file=io.BytesIO(b"0123456789ABCDEF"),
                )
                result = asyncio.run(file_service.save_uploaded_file(upload))

        self.assertFalse(result["success"])
        self.assertIn("upload limit", result["error"])

    def test_rag_chunking_preserves_overlap_and_semantic_fallback(self):
        long_text = ("Pump maintenance check at building north. " * 40).strip()
        chunks = rag_service._chunk_text(long_text, chunk_size=200, overlap=50)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 220 for c in chunks))

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "knowledge.sqlite3")
            txt_path = os.path.join(tmpdir, "notes.txt")
            Path(txt_path).write_text("Centrifugal pump seal replacement procedure.", encoding="utf-8")

            with patch.object(rag_service, "KNOWLEDGE_DB_PATH", db_path), \
                 patch.object(core, "UPLOAD_DIR", tmpdir), \
                 patch.object(core, "SESSION_FILES", [txt_path]), \
                 patch.object(core, "ACTIVE_CONTEXT_ID", "ctx-upgrade-test"):
                rag_service.init_knowledge_db()
                rag_service.index_file(
                    "notes.txt",
                    "Centrifugal pump seal replacement procedure.\n\n" * 25,
                    context_id="ctx-upgrade-test",
                    documents=[f"Section {i}: Centrifugal pump seal replacement steps." for i in range(25)],
                )
                # Query with slight spelling variation ("centrifugl pmp") to exercise trigram fallback
                context = rag_service.search_context("centrifugl pmp", limit=3)

        self.assertIn("Centrifugal pump seal replacement", context)

    def test_history_details_and_metadata_preserve_conversation_id(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "chat_history.db")
            with patch.object(chat_history, "CHAT_DIR", tmpdir), \
                 patch.object(chat_history, "DB_PATH", db_path):
                filename = chat_history.save_chat(
                    "Pump WO Inquiry",
                    [{"role": "user", "content": "WO 1001"}, {"role": "assistant", "content": "Details"}],
                    conversation_id="conv-123",
                )
                details = chat_history.list_history_details()
                meta = chat_history.get_chat_metadata(filename)

        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["title"], "Pump WO Inquiry")
        self.assertEqual(details[0]["message_count"], 2)
        self.assertEqual(meta["conversation_id"], "conv-123")

    def test_optional_api_auth_middleware(self):
        client = TestClient(app_module.app)
        with patch.object(app_module, "API_AUTH_TOKEN", "secret-token-123"):
            # Health remains public
            health_res = client.get("/health")
            self.assertEqual(health_res.status_code, 200)
            self.assertIn("maximo_configured", health_res.json())

            # Protected endpoint rejects missing/wrong token
            denied = client.get("/history")
            self.assertEqual(denied.status_code, 401)

            # Valid bearer token succeeds
            allowed = client.get(
                "/history",
                headers={"Authorization": "Bearer secret-token-123"},
            )
            self.assertEqual(allowed.status_code, 200)

    def test_maybe_update_summary_dispatches_background_thread(self):
        from backend import core
        core.current_session().messages_since_summary = 4
        with patch("backend.routers.threading.Thread") as mock_thread:
            maybe_update_summary()

        mock_thread.assert_called_once()
        self.assertTrue(mock_thread.call_args.kwargs.get("daemon"))
        mock_thread.return_value.start.assert_called_once()

    def test_mcp_client_reuses_session_and_resets_on_error(self):
        client = MaximoMCPClient()
        fake_session = Mock()

        async def ok_call(name, args):
            return {"tool": name, "args": args}

        call_count = {"n": 0}

        async def flaky_call(name, args):
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise BrokenPipeError("pipe closed")
            return {"ok": True}

        fake_session.call_tool = flaky_call

        with patch.object(client, "_ensure_session", return_value=fake_session), \
             patch.object(client, "_reset_session") as mock_reset:
            result = asyncio.run(client.call_tool("search_asset", {"assetnum": "100"}))

        self.assertEqual(result, {"ok": True})
        mock_reset.assert_called_once()
        client.close()


if __name__ == "__main__":
    unittest.main()
