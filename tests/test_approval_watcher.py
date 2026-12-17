import os
import tempfile
import unittest
from unittest.mock import patch

from backend.notifications import approval_watcher as watcher


def _po(ponum, site="BEDFORD"):
    return {"ponum": ponum, "siteid": site, "description": f"PO {ponum}", "totalcost": 10.0}


class ApprovalWatcherTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "state.db")
        self.env = patch.dict(os.environ, {
            "APPROVAL_NOTIFY_OBJECTS": "PO",
            "APPROVAL_NOTIFY_TO": "admin@example.com",
            "APPROVAL_NOTIFY_SINCE": "",
            "APPROVAL_NOTIFY_DRY_RUN": "false",
        })
        self.env.start()
        self.pending = []
        self.fetch = patch.object(watcher, "fetch_pending", side_effect=lambda *a: list(self.pending))
        self.fetch.start()
        self.sent = []

    def tearDown(self):
        self.fetch.stop()
        self.env.stop()
        self.tmp.cleanup()

    def _sender(self, recipients, subject, body):
        self.sent.append((recipients, subject, body))

    def run_once(self, sender=None):
        return watcher.run_once(db_path=self.db, sender=sender or self._sender)

    def test_sends_new_records_once(self):
        self.pending = [_po("1"), _po("2")]
        self.assertTrue(self.run_once()["sent"])
        self.assertEqual(len(self.sent), 1)
        self.assertIn("2 new record(s)", self.sent[0][1])

        self.assertFalse(self.run_once()["sent"])
        self.assertEqual(len(self.sent), 1)

    def test_only_new_records_in_second_email(self):
        self.pending = [_po("1")]
        self.run_once()
        self.pending = [_po("1"), _po("2")]
        self.run_once()
        self.assertEqual(len(self.sent), 2)
        self.assertIn(">2<", self.sent[1][2])
        self.assertNotIn(">1<", self.sent[1][2])

    def test_record_leaving_wappr_is_notified_again_on_return(self):
        self.pending = [_po("1")]
        self.run_once()
        self.pending = []
        self.run_once()
        self.pending = [_po("1")]
        self.run_once()
        self.assertEqual(len(self.sent), 2)

    def test_failed_send_is_retried_next_run(self):
        def failing(*_):
            raise RuntimeError("smtp down")

        self.pending = [_po("1")]
        with self.assertRaises(RuntimeError):
            self.run_once(sender=failing)
        self.assertTrue(self.run_once()["sent"])

    def test_first_run_stores_cutoff(self):
        first = self.run_once()["cutoff"]
        self.assertEqual(self.run_once()["cutoff"], first)

    def test_dry_run_records_nothing(self):
        self.pending = [_po("1")]
        result = watcher.run_once(dry_run=True, db_path=self.db, sender=self._sender)
        self.assertFalse(result["sent"])
        self.assertEqual(self.sent, [])
        self.assertTrue(self.run_once()["sent"])

    def test_html_is_escaped(self):
        subject, body = watcher.build_email({"PO": [{"ponum": "<b>1</b>", "siteid": "X", "description": "a&b"}]})
        self.assertNotIn("<b>1</b>", body)
        self.assertIn("a&amp;b", body)


if __name__ == "__main__":
    unittest.main()
