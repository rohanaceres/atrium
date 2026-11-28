"""Tests for the calendar page's merge. Run: python3 -m unittest discover -s tests

Feed tests need the icalendar packages and are skipped without them (the
service's own environment has them: ~/.atrium/agenda/venv/bin/python).
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolation  # noqa: E402,F401  (must come first)
import datetime as dt
import importlib
import os
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "agenda"))
sys.path.insert(0, os.path.join(HERE, "..", "intake"))

try:
    import icalendar
except ImportError:
    icalendar = None

ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:weekly
SUMMARY:Pilates
DTSTART;TZID=America/Sao_Paulo:20261102T070000
DTEND;TZID=America/Sao_Paulo:20261102T080000
RRULE:FREQ=WEEKLY;BYDAY=MO
EXDATE;TZID=America/Sao_Paulo:20261130T070000
END:VEVENT
BEGIN:VEVENT
UID:trip
SUMMARY:Trip
DTSTART;VALUE=DATE:20261127
DTEND;VALUE=DATE:20261130
END:VEVENT
BEGIN:VEVENT
UID:gone
SUMMARY:Cancelled dinner
STATUS:CANCELLED
DTSTART:20261125T220000Z
DTEND:20261125T230000Z
END:VEVENT
BEGIN:VEVENT
UID:utc
SUMMARY:Call   with    the bank
DTSTART:20261125T170000Z
DTEND:20261125T173000Z
END:VEVENT
END:VCALENDAR
"""


def owner(tmp):
    return {"id": "alex", "name": "Alex", "role": "owner", "feeds_dir": os.path.join(tmp, "feeds"),
            "intake_clients": ["corp"], "board_token": os.path.join(tmp, "token")}


class AgendaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ.update(ATRIUM_AGENDA_HOME=cls.tmp.name,
                          ATRIUM_INTAKE_DB=os.path.join(cls.tmp.name, "intake.db"))
        cls.mod = importlib.import_module("atrium_agenda")
        cls.events = importlib.import_module("events")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.mod.FEEDS.clear()
        self.mod._board.update(at=0.0, tasks=[])
        self.real_tasks = self.mod.board_tasks
        self.mod.board_tasks = lambda token: []
        if os.path.exists(self.mod.INTAKE_DB):
            os.remove(self.mod.INTAKE_DB)

    def tearDown(self):
        self.mod.board_tasks = self.real_tasks

    def task(self, title, when, **more):
        when = self.mod.local(dt.datetime.fromisoformat(when))
        return dict({"source": "work", "kind": "board", "title": title, "all_day": False,
                     "start": self.mod.iso(when), "end": self.mod.iso(when), "id": "WORK-1", "task": 1,
                     "priority": None, "waiting": False, "_when": when}, **more)

    @unittest.skipUnless(icalendar, "icalendar is not installed")
    def test_feed_repeats_all_day_and_cancelled(self):
        feed = self.mod.Feed("personal", "unused")
        feed.calendar, feed.read_at, feed.error = icalendar.Calendar.from_ical(ICS), __import__("time").time(), None
        self.mod.FEEDS[os.path.join(self.tmp.name, "feeds", "personal.url")] = feed
        out = self.mod.merged(dt.date(2026, 11, 23), 14, person=owner(self.tmp.name))
        titles = [(e["title"], e["start"][:10], e["all_day"]) for e in out["events"]]
        # Mondays 23 Nov yes, 30 Nov excluded by the exception; the cancelled dinner is absent
        self.assertEqual(titles, [("Pilates", "2026-11-23", False), ("Call with the bank", "2026-11-25", False),
                                  ("Trip", "2026-11-27", True)])
        trip = out["events"][2]
        self.assertEqual((trip["start"], trip["end"]), ("2026-11-27", "2026-11-30"))
        self.assertEqual(out["sources"][0], dict(out["sources"][0], name="personal", ok=True, problem=None))

    def test_feed_problem_is_reported_not_fatal(self):
        feed = self.mod.Feed("personal", os.path.join(self.tmp.name, "missing.url"))
        self.mod.FEEDS[os.path.join(self.tmp.name, "feeds", "personal.url")] = feed
        out = self.mod.merged(dt.date(2026, 11, 23), 7, person=owner(self.tmp.name))
        self.assertEqual(out["events"], [])
        self.assertFalse(out["sources"][0]["ok"])
        self.assertTrue(all(s["ok"] for s in out["sources"][1:]))

    def test_board_due_and_overdue(self):
        now = self.mod.local(dt.datetime.fromisoformat("2026-11-24T12:00:00-03:00"))
        self.mod.board_tasks = lambda token: [
            self.task("Late thing", "2026-11-20T18:00:00-03:00"),
            self.task("Due this week", "2026-11-26T18:00:00-03:00", priority=1, waiting=True),
            self.task("Far away", "2027-01-10T18:00:00-03:00")]
        out = self.mod.merged(dt.date(2026, 11, 23), 14, now, person=owner(self.tmp.name))
        self.assertEqual([e["title"] for e in out["events"]], ["Due this week"])
        self.assertEqual([e["title"] for e in out["overdue"]], ["Late thing"])
        self.assertNotIn("_when", out["events"][0])
        self.assertTrue(out["events"][0]["waiting"])
        # a window that does not include now shows no overdue list
        self.assertEqual(self.mod.merged(dt.date(2026, 12, 7), 14, now, person=owner(self.tmp.name))["overdue"], [])

    def test_board_failure_leaves_the_rest(self):
        def broken(token):
            raise OSError("no token")
        self.mod.board_tasks = broken
        out = self.mod.merged(dt.date(2026, 11, 23), 7, person=owner(self.tmp.name))
        board = [s for s in out["sources"] if s["kind"] == "board"][0]
        self.assertFalse(board["ok"])
        self.assertNotIn("no token", board["problem"])

    def test_pushed_events_and_order(self):
        conn = sqlite3.connect(self.mod.INTAKE_DB)
        conn.executescript(self.events.SCHEMA)
        data = self.events.clean_sync({
            "from": "2026-11-23T00:00:00-03:00", "to": "2026-11-30T00:00:00-03:00",
            "events": [{"ref": "a", "title": "Staff meeting", "start": "2026-11-24T13:00:00+00:00",
                        "end": "2026-11-24T14:00:00+00:00", "started": "2026-11-24T13:02:00+00:00"},
                       {"ref": "b", "title": "Offsite", "start": "2026-11-24", "end": "2026-11-25", "all_day": True}]},
            ["work"])
        with conn:
            self.events.sync(conn, "corp", data, "2026-11-23T09:00:00-03:00")
        conn.close()
        self.mod.board_tasks = lambda token: [self.task("Send report", "2026-11-24T09:00:00-03:00")]
        out = self.mod.merged(dt.date(2026, 11, 24), 1,
                              self.mod.local(dt.datetime.fromisoformat("2026-11-24T08:00:00-03:00")),
                              person=owner(self.tmp.name))
        self.assertEqual([e["title"] for e in out["events"]], ["Offsite", "Send report", "Staff meeting"])
        staff = out["events"][2]
        self.assertEqual(staff["kind"], "pushed")
        # stored with the sender's offset, shown in the server's zone
        self.assertEqual(dt.datetime.fromisoformat(staff["start"]).utcoffset(),
                         dt.datetime.fromisoformat(staff["start"]).astimezone().utcoffset())
        self.assertTrue(staff["started"])


if __name__ == "__main__":
    unittest.main()
