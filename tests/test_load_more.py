import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.services import load_more as lm
from backend.services.answer_formatter import format_answer


def _page(n, size=20, total=45):
    start = (n - 1) * size
    return {"member": [{"wonum": f"WO{i}", "description": f"Job {i}", "status": "WAPPR", "siteid": "BEDFORD"}
                       for i in range(start, min(start + size, total))]}


class LoadMoreTests(unittest.TestCase):
    def _token(self, line):
        return line.split("(#more-")[1].rstrip(")")

    def test_more_line_empty_when_everything_shown(self):
        self.assertEqual(lm.more_line("list:MXAPIWO", "MXAPIWO", "", 5, 5), "")
        self.assertEqual(lm.more_line("list:MXAPIWO", "MXAPIWO", "", 5, None), "")

    def test_load_more_pages_and_slices(self):
        line = lm.more_line("list:MXAPIWO", "MXAPIWO", 'siteid="BEDFORD"', 5, 45, order_by="-reportdate")
        self.assertIn("_Showing 5 of 45._ [Show 20 more](#more-", line)
        calls = []

        def fake_get(obj, **kw):
            calls.append(kw["page_number"])
            self.assertEqual(kw["page_size"], 20)
            self.assertEqual(kw["where"], 'siteid="BEDFORD"')
            self.assertEqual(kw["order_by"], "-reportdate")
            return _page(kw["page_number"])

        with patch.object(lm, "get_object", side_effect=fake_get):
            data = lm.load_more(self._token(line))
            self.assertEqual(calls, [1, 2])
            self.assertEqual(len(data["rows"]), 20)
            self.assertIn("WO5", data["rows"][0])
            self.assertIn("WO24", data["rows"][-1])
            self.assertEqual((data["shown"], data["total"], data["next_label"]), (25, 45, "Show 20 more"))

            calls.clear()
            data = lm.load_more(data["next_token"])
            self.assertEqual(calls, [2, 3])
            self.assertEqual(data["shown"], 45)
            self.assertIsNone(data["next_token"])
            self.assertIsNone(data["next_label"])

    def test_tampered_invalid_and_expired_tokens_are_rejected(self):
        line = lm.more_line("list:MXAPIWO", "MXAPIWO", "", 5, 45)
        token = self._token(line)
        body, sig = token.split(".")
        forged = lm._b64(b'{"tb":"list:MXAPIWO","o":"PERSON","w":"","off":0,"tot":99,"t":%d}' % int(time.time()))
        self.assertIsNone(lm.load_more(f"{forged}.{sig}"))
        self.assertIsNone(lm.load_more("not-a-token"))
        self.assertIsNone(lm.load_more(None))
        with patch.object(lm.time, "time", return_value=time.time() + lm.TOKEN_TTL_SECONDS + 5):
            self.assertIsNone(lm.load_more(token))

    def test_format_answer_keeps_link(self):
        line = lm.more_line("list:MXAPIWO", "MXAPIWO", "", 5, 45)
        answer = "| A |\n|---|\n| 1 |\n\n" + line
        self.assertIn(line, format_answer(answer))

    def test_endpoint(self):
        from app import app
        client = TestClient(app)
        self.assertEqual(client.post("/chat/more", json={"token": "bad"}).status_code, 410)
        line = lm.more_line("list:MXAPIWO", "MXAPIWO", "", 5, 45)
        with patch.object(lm, "get_object", side_effect=lambda o, **kw: _page(kw["page_number"])):
            response = client.post("/chat/more", json={"token": self._token(line)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["shown"], 25)


if __name__ == "__main__":
    unittest.main()
