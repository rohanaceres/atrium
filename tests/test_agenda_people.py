"""The calendar shows each person their own data only (needs the agenda's packages)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolation  # noqa: E402,F401  (must come first)
import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="agenda-people-")
os.environ["ATRIUM_AGENDA_HOME"] = TMP
os.environ["ATRIUM_PEOPLE"] = os.path.join(TMP, "people.json")
DB = os.path.join(TMP, "intake.db")
os.environ["ATRIUM_INTAKE_DB"] = DB
sys.path.insert(0, os.path.join(HERE, "..", "agenda"))
try:
    import icalendar  # noqa: E402
    import recurring_ical_events  # noqa: E402,F401
    import atrium_agenda as agenda  # noqa: E402
except ImportError:
    agenda = None

ALEX = {"id": "alex", "name": "Alex", "role": "owner", "feeds_dir": os.path.join(TMP, "feeds"),
         "intake_clients": ["work-laptop"], "board_token": os.path.join(TMP, "none-c")}
SAM = {"id": "sam", "name": "Sam", "role": "member", "feeds_dir": os.path.join(TMP, "feeds-sam"),
           "intake_clients": [], "board_token": None}
ICS = "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "BEGIN:VEVENT", "UID:%s", "SUMMARY:%s",
                 "DTSTART:%sT120000Z", "DTEND:%sT130000Z", "END:VEVENT", "END:VCALENDAR", ""])


@unittest.skipUnless(agenda, "the agenda's packages are not installed for this Python")
class PerPerson(unittest.TestCase):
    def setUp(self):
        agenda.ident.REGISTRY = os.path.join(TMP, "people.json")
        with open(agenda.ident.REGISTRY, "w") as fh:
            json.dump({"people": [ALEX, SAM]}, fh)
        agenda.ident._registry["mtime"] = None
        day = dt.date.today().isoformat()
        conn = sqlite3.connect(DB)
        conn.executescript("DROP TABLE IF EXISTS events; CREATE TABLE events (client TEXT, ref TEXT, zone TEXT, "
                           "title TEXT, start TEXT, end TEXT, all_day INTEGER, started TEXT, ended TEXT, "
                           "start_utc TEXT, end_utc TEXT, updated_at TEXT)")
        conn.execute("INSERT INTO events VALUES ('work-laptop','r1','work','Alex work meeting',?,?,0,NULL,NULL,?,?,'x')",
                     (day + "T15:00:00+00:00", day + "T16:00:00+00:00", day + "T15:00:00Z", day + "T16:00:00Z"))
        conn.commit(); conn.close()
        agenda.INTAKE_DB = DB
        agenda.FEEDS.clear()
        for person, title in ((ALEX, "Alex dentist"), (SAM, "Sam exam")):
            os.makedirs(person["feeds_dir"], exist_ok=True)
            feed = agenda.Feed("personal", os.path.join(person["feeds_dir"], "personal.url"))
            compact = day.replace("-", "")
            feed.calendar = icalendar.Calendar.from_ical(ICS % (person["id"], title, compact, compact))
            feed.read_at = __import__("time").time()
            agenda.FEEDS[feed.path] = feed

    def titles(self, person):
        out = agenda.merged(dt.date.today(), 1, person=person)
        return sorted(e["title"] for e in out["events"]), out["viewer"]

    def test_each_person_sees_only_their_own(self):
        self.assertEqual(self.titles(ALEX), (["Alex dentist", "Alex work meeting"], "Alex"))
        self.assertEqual(self.titles(SAM), (["Sam exam"], "Sam"))


if __name__ == "__main__":
    unittest.main()
