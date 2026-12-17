"""Two browsers must never see or act on each other's chat state."""

import io
import os
import shutil
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import backend.routers as r
from app import app
from backend import core
from backend.services import rag_service


def _wo(status="WAPPR"):
    return {"wonum": "2006", "siteid": "BEDFORD", "status": status, "description": "Bracket",
            "href": "https://mx/api/os/mxapiwo/2006BEDFORD"}


def _approve_result():
    content = MagicMock(text='{"success": true, "wonum": "2006", "siteid": "BEDFORD", '
                             '"previous_status": "WAPPR", "status": "APPR"}')
    return MagicMock(content=[content])


class TwoBrowsersTests(unittest.TestCase):
    def setUp(self):
        for target, value in [("find_work_order_for_approval", (_wo(), None)),
                              ("work_order_assignments", []),
                              ("generate_response", "(LLM)"),
                              ("record_exchange", None)]:
            patcher = patch.object(r, target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.run_tool = patch.object(r, "_run_mcp_tool", return_value=_approve_result()).start()
        self.addCleanup(patch.stopall)
        self.alice, self.bob = TestClient(app), TestClient(app)

    def chat(self, client, message):
        response = client.post("/chat", json={"message": message, "history": []})
        self.assertEqual(response.status_code, 200)
        return response.json()["response"]

    def test_cookie_is_random_httponly_and_lax(self):
        response = self.alice.get("/health")
        cookie = response.headers["set-cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.bob.get("/health")
        self.assertNotEqual(self.alice.cookies.get("chat_session"), self.bob.cookies.get("chat_session"))
        # A browser that already has a session is not given a new one.
        self.assertNotIn("set-cookie", self.alice.get("/health").headers)

    def test_yes_from_another_browser_does_not_run_the_plan(self):
        self.assertIn("Please confirm", self.chat(self.alice, "approve work order 2006"))

        self.chat(self.bob, "YES")
        self.run_tool.assert_not_called()

        self.chat(self.alice, "YES")
        self.run_tool.assert_called_once()
        self.assertEqual(self.run_tool.call_args.args[0], "approve_work_order")

    def test_cancel_from_another_browser_does_not_cancel(self):
        self.chat(self.alice, "approve work order 2006")
        self.chat(self.bob, "cancel")
        self.chat(self.alice, "YES")
        self.run_tool.assert_called_once()

    def test_forged_cookie_value_gets_a_fresh_session(self):
        response = TestClient(app, cookies={"chat_session": "too-short"}).get("/health")
        self.assertIn("chat_session=", response.headers.get("set-cookie", ""))


    def test_streamed_answer_is_recorded_in_the_askers_session(self):
        recorded = []
        with patch.object(r, "_route_message", return_value=(None, True)), \
             patch.object(r, "build_prompt", return_value="prompt"), \
             patch.object(r.llm, "create_chat_completion_stream", return_value=iter(["Hello"])), \
             patch.object(r, "record_exchange",
                          side_effect=lambda *_: recorded.append(core.current_session().id)):
            response = self.alice.post("/chat/stream", json={"message": "hi", "history": []})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(recorded, [self.alice.cookies.get("chat_session")])

class SessionStateTests(unittest.TestCase):
    def in_session(self, session_id):
        token = core.activate_session(session_id)
        self.addCleanup(core.deactivate_session, token)

    def test_memory_and_last_list_are_per_session(self):
        a, b = "a" * 40, "b" * 40
        token = core.activate_session(a)
        r.LAST_WO_FILTER.update(spec={"siteid": "BEDFORD"}, questions=["q"])
        core.CHAT_SUMMARY = "alice summary"
        core.RECENT_MESSAGES.append({"user": "alice"})
        core.deactivate_session(token)

        token = core.activate_session(b)
        self.assertEqual(dict(r.LAST_WO_FILTER), {})
        self.assertEqual(core.CHAT_SUMMARY, "")
        self.assertEqual(len(core.RECENT_MESSAGES), 0)
        core.deactivate_session(token)

        token = core.activate_session(a)
        self.assertEqual(r.LAST_WO_FILTER["questions"], ["q"])
        self.assertEqual(core.CHAT_SUMMARY, "alice summary")
        core.reset_chat_state(clear_knowledge=False)
        self.assertEqual(core.CHAT_SUMMARY, "")
        core.deactivate_session(token)

    def test_background_summary_writes_to_the_callers_session(self):
        self.in_session("c" * 40)
        seen, done = [], threading.Event()

        def fake_update():
            seen.append(core.current_session().id)
            done.set()

        with patch.object(r, "update_summary", fake_update):
            for _ in range(5):
                r.maybe_update_summary()
            self.assertTrue(done.wait(5))
        self.assertEqual(seen, ["c" * 40])


class UploadIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        for target, attribute, value in [
                (rag_service, "KNOWLEDGE_DB_PATH", os.path.join(self.tmp, "k.sqlite3")),
                (core, "UPLOAD_DIR", os.path.join(self.tmp, "uploads"))]:
            patcher = patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        rag_service.init_knowledge_db()
        self.alice, self.bob = TestClient(app), TestClient(app)

    def upload(self, client, text):
        response = client.post("/upload", files={"file": ("notes.txt", io.BytesIO(text.encode()), "text/plain")})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"], response.json())

    def files_of(self, client):
        session = core.get_session(client.cookies.get("chat_session"))
        return sorted(session.files), session

    def test_same_filename_does_not_collide_and_reset_is_private(self):
        self.upload(self.alice, "alice pump manual")
        self.upload(self.bob, "bob compressor manual")
        alice_files, alice = self.files_of(self.alice)
        bob_files, bob = self.files_of(self.bob)
        self.assertNotEqual(alice_files, bob_files)
        with open(alice_files[0]) as handle:
            self.assertEqual(handle.read(), "alice pump manual")

        # Bob replaces his files: Alice's indexed document must survive.
        self.upload(self.bob, "bob second manual")
        connection = rag_service._connect()
        contexts = {row[0] for row in connection.execute("SELECT context_id FROM knowledge_documents")}
        connection.close()
        self.assertIn(alice.context_id, contexts)

    def test_new_session_does_not_inherit_someone_elses_files(self):
        self.upload(self.alice, "alice pump manual")
        token = core.activate_session("d" * 40)
        try:
            rag_service.restore_persisted_session()
            self.assertEqual(len(core.SESSION_FILES), 0)
        finally:
            core.deactivate_session(token)

        # Alice, after a restart (memory lost), gets her own file back.
        alice_id = self.alice.cookies.get("chat_session")
        core.get_session(alice_id).files.clear()
        token = core.activate_session(alice_id)
        try:
            rag_service.restore_persisted_session()
            self.assertEqual(len(core.SESSION_FILES), 1)
        finally:
            core.deactivate_session(token)


if __name__ == "__main__":
    unittest.main()
