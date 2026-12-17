import os
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import maximo_service as ms
from backend.services import saved_views as sv
from backend.services import wo_filters

TZ = timezone(timedelta(hours=8))
ENV = {"MAIL_FROM": "maximo@example.com", "DIGEST_DEFAULT_TO": "me@example.com",
       "DIGEST_ALLOWED_DOMAINS": "", "DIGEST_DEFAULT_CHANNEL": "", "DIGEST_MORNING_TIME": "07:00",
       "TEAMS_WEBHOOK_URL": "https://example.invalid/webhook", "DIGEST_TIMEZONE": ""}


def setUpModule():
    ms._WO_STATUS_CACHE.update(at=time.time() + 10 ** 6, values=dict(ms.WO_STATUS_DEFAULTS))


def build(question):
    site = "BEDFORD" if "bedford" in question.lower() else None
    return wo_filters.parse(question, site=site)


class ParseCommandTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_example_request(self):
        cmd = sv.parse_command("every morning send me overdue priority 1 work orders at BEDFORD")
        self.assertEqual(cmd["action"], "schedule")
        self.assertEqual(cmd["schedule"]["days"], "0123456")
        self.assertEqual(cmd["schedule"]["time"], "07:00")
        self.assertEqual(cmd["schedule"]["channels"], ["email"])
        self.assertEqual(cmd["query"], "overdue priority 1 work orders at BEDFORD")

    def test_teams_weekday_time_and_skip_empty(self):
        cmd = sv.parse_command("every weekday at 7:30pm post emergency work orders at BEDFORD to Teams only if there are any")
        s = cmd["schedule"]
        self.assertEqual((s["days"], s["time"], s["channels"], s["skip_empty"]), ("01234", "19:30", ["teams"], True))
        self.assertEqual(cmd["query"], "emergency work orders at BEDFORD")

    def test_days_recipients_and_name(self):
        cmd = sv.parse_command('every monday and thursday email unassigned work orders at BEDFORD '
                               'to Planner@Example.com called "Bedford unassigned"')
        self.assertEqual(cmd["schedule"]["days"], "03")
        self.assertEqual(cmd["schedule"]["recipients"], ["planner@example.com"])
        self.assertEqual(cmd["name"], "Bedford unassigned")
        self.assertEqual(cmd["query"], "unassigned work orders at BEDFORD")

    def test_this_and_other_commands(self):
        self.assertTrue(sv.refers_to_last_list(sv.parse_command("email me this every morning")["query"]))
        self.assertTrue(sv.refers_to_last_list(sv.parse_command("every morning post this to Teams")["query"]))
        self.assertEqual(sv.parse_command("save this view as Bedford P1"), {"action": "save", "name": "Bedford P1"})
        self.assertEqual(sv.parse_command("save this view")["name"], None)
        self.assertEqual(sv.parse_command("list my saved views"), {"action": "list"})
        self.assertEqual(sv.parse_command("send digest Bedford P1 now"), {"action": "send_now", "ref": "Bedford P1"})
        self.assertEqual(sv.parse_command("pause digest Bedford P1")["action"], "pause")

    def test_ordinary_questions_are_not_commands(self):
        for text in ("overdue priority 1 work orders at BEDFORD", "how many work orders were reported every day last week?",
                     "save the results to excel", "save this chat", "send", "show me work order 1234",
                     "work orders reported this month"):
            self.assertIsNone(sv.parse_command(text), text)

    def test_check_schedule(self):
        schedule = {"channels": ["email"], "recipients": []}
        self.assertIsNone(sv.check_schedule(schedule))
        self.assertEqual(schedule["recipients"], ["me@example.com"])
        self.assertIn("only email", sv.check_schedule({"channels": ["email"], "recipients": ["x@gmail.com"]}))
        with patch.dict(os.environ, {"TEAMS_WEBHOOK_URL": ""}):
            self.assertIn("TEAMS_WEBHOOK_URL", sv.check_schedule({"channels": ["teams"], "recipients": []}))


class ScheduleTests(unittest.TestCase):
    def view(self, **kw):
        base = {"enabled": 1, "channels": ["email"], "days": "01234", "at_time": "07:00",
                "scheduled_at": datetime(2026, 12, 1, tzinfo=TZ).isoformat(), "last_slot": None,
                "last_attempt_at": None}
        base.update(kw)
        return base

    def test_due_once_per_slot(self):
        now = datetime(2026, 12, 14, 7, 1, tzinfo=TZ)  # Monday
        slot = sv.is_due(self.view(), now)
        self.assertEqual(slot, datetime(2026, 12, 14, 7, 0, tzinfo=TZ))
        self.assertIsNone(sv.is_due(self.view(last_slot=slot.isoformat()), now))
        self.assertIsNone(sv.is_due(self.view(), datetime(2026, 12, 14, 6, 59, tzinfo=TZ)))  # Friday slot is stale

    def test_not_before_creation_or_after_grace_or_on_weekend(self):
        self.assertIsNone(sv.is_due(self.view(scheduled_at=datetime(2026, 12, 14, 7, 30, tzinfo=TZ).isoformat()),
                                    datetime(2026, 12, 14, 8, 0, tzinfo=TZ)))
        self.assertIsNone(sv.is_due(self.view(), datetime(2026, 12, 14, 14, 0, tzinfo=TZ)))
        self.assertIsNone(sv.is_due(self.view(), datetime(2026, 12, 13, 7, 5, tzinfo=TZ)))  # Sunday
        self.assertIsNone(sv.is_due(self.view(enabled=0), datetime(2026, 12, 14, 7, 5, tzinfo=TZ)))

    def test_retry_after_failure(self):
        failed = datetime(2026, 12, 14, 7, 1, tzinfo=TZ).isoformat()
        self.assertIsNone(sv.is_due(self.view(last_attempt_at=failed), datetime(2026, 12, 14, 7, 10, tzinfo=TZ)))
        self.assertIsNotNone(sv.is_due(self.view(last_attempt_at=failed), datetime(2026, 12, 14, 7, 20, tzinfo=TZ)))

    def test_next_slot(self):
        friday_evening = datetime(2026, 12, 18, 9, 0, tzinfo=TZ)
        self.assertEqual(sv.next_slot(self.view(), friday_evening), datetime(2026, 12, 21, 7, 0, tzinfo=TZ))


class RunTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.db = Path(tempfile.mkdtemp()) / "views.db"

    def test_digest_reparses_dates_and_sends(self):
        schedule = {"channels": ["email", "teams"], "recipients": ["me@example.com"], "days": "0123456",
                    "time": "07:00", "skip_empty": False}
        view = sv.save_view("BEDFORD P1 overdue", ["overdue priority 1 work orders at BEDFORD"], schedule, db_path=self.db)
        sv._update(view["id"], self.db, scheduled_at=datetime(2026, 12, 1, tzinfo=TZ).isoformat())
        wheres, mails, cards = [], [], []

        def fake_get(obj, **kw):
            wheres.append(kw["where"])
            return {"member": [{"wonum": "1001", "description": "Pump leak", "status": "INPRG", "wopriority": 1,
                                "siteid": "BEDFORD", "targcompdate": "2026-12-01T00:00:00"}]}

        with patch.object(ms, "get_object_count", return_value=1), patch.object(ms, "get_object", side_effect=fake_get), \
                patch.object(wo_filters, "date") as fake_date:
            fake_date.today.return_value = date(2026, 12, 20)
            results = sv.run_due(now=datetime(2026, 12, 20, 7, 2, tzinfo=TZ), db_path=self.db,
                                 mail_sender=lambda *a: mails.append(a), teams_sender=lambda *a: cards.append(a),
                                 build_spec=build)
        self.assertEqual(len(results), 1, results)
        self.assertIn('targcompdate<"2026-12-20T00:00:00"', wheres[0])  # today at run time, not save time
        self.assertIn('siteid="BEDFORD"', wheres[0])
        self.assertIn("wopriority=1", wheres[0])
        self.assertEqual(mails[0][0], ["me@example.com"])
        self.assertIn("1001", mails[0][2])
        self.assertIn("1001", cards[0][2][0])
        stored = sv.get_view(str(view["id"]), self.db)
        self.assertEqual(stored["last_slot"], datetime(2026, 12, 20, 7, 0, tzinfo=TZ).isoformat())
        # Same slot again: nothing sent.
        self.assertEqual(sv.run_due(now=datetime(2026, 12, 20, 7, 3, tzinfo=TZ), db_path=self.db,
                                    mail_sender=lambda *a: mails.append(a), build_spec=build), [])

    def test_skip_empty_and_failure_recorded(self):
        schedule = {"channels": ["email"], "recipients": ["me@example.com"], "days": "0123456",
                    "time": "07:00", "skip_empty": True}
        view = sv.save_view("x", ["open work orders at BEDFORD"], schedule, db_path=self.db)
        with patch.object(ms, "get_object_count", return_value=0):
            self.assertEqual(sv.send_digest(view, mail_sender=lambda *a: self.fail("sent"), build_spec=build),
                             "nothing matched – not sent")
        sv._update(view["id"], self.db, skip_empty=0, scheduled_at=datetime(2026, 12, 1, tzinfo=TZ).isoformat())

        def boom(*_a):
            raise RuntimeError("smtp down")

        with patch.object(ms, "get_object_count", return_value=0):
            sv.run_due(now=datetime(2026, 12, 20, 7, 2, tzinfo=TZ), db_path=self.db, mail_sender=boom, build_spec=build)
        stored = sv.get_view("x", self.db)
        self.assertIn("smtp down", stored["last_status"])
        self.assertIsNone(stored["last_slot"])

    def test_unique_names(self):
        a = sv.save_view("Same", ["q"], db_path=self.db)
        b = sv.save_view("same", ["q"], db_path=self.db)
        self.assertEqual((a["name"], b["name"]), ("Same", "same (2)"))


class RouterTests(unittest.TestCase):
    def setUp(self):
        import backend.routers as r
        self.r = r
        r.LAST_WO_FILTER.clear()
        self.db = Path(tempfile.mkdtemp()) / "views.db"
        for patcher in (patch.dict(os.environ, ENV), patch.object(sv, "DB_PATH", self.db)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, message):
        return self.r._route_message(self.r.ChatRequest(message=message))[0]

    def test_schedule_from_chat(self):
        text = self.ask("every morning send me overdue priority 1 work orders at BEDFORD")
        self.assertIn("Scheduled: BEDFORD P1 overdue work orders", text)
        self.assertIn("email to me@example.com", text)
        views = sv.list_views()
        self.assertEqual(views[0]["questions"], ["overdue priority 1 work orders at BEDFORD"])
        self.assertIn("BEDFORD P1 overdue", self.ask("list my saved views"))
        self.assertIn("Paused", self.ask("pause digest BEDFORD P1 overdue work orders"))
        self.assertFalse(sv.list_views()[0]["enabled"])

    def test_save_list_with_refinement_then_digest_it(self):
        member = {"member": [{"wonum": "1", "status": "INPRG", "siteid": "BEDFORD"}]}
        with patch.object(self.r, "get_object_count", return_value=1), patch.object(self.r, "get_object", return_value=member):
            text = self.ask("work orders in bedford that are in progress status")
            self.assertIn("Save this view", text)
            self.ask("only priority 1")
            self.assertIn("Saved as **BEDFORD P1 INPRG work orders**", self.ask("save this view"))
            self.assertIn("Scheduled", self.ask("email me this every morning"))
            shown = self.ask("show view BEDFORD P1 INPRG work orders (2)")
        views = sv.list_views()
        self.assertEqual(views[0]["questions"], ["work orders in bedford that are in progress status", "only priority 1"])
        self.assertIn("Saved view", shown)

    def test_needs_a_filter_and_a_recipient(self):
        self.assertIn("couldn't find any filter", self.ask("every morning send me work orders"))
        with patch.dict(os.environ, {"DIGEST_DEFAULT_TO": ""}):
            self.assertIn("Which email address", self.ask("every morning send me overdue work orders at BEDFORD"))


if __name__ == "__main__":
    unittest.main()
