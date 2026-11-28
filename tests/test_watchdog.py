"""Watchdog with made-up feeds: no network, no model, no Signal."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolation  # noqa: E402,F401  (must come first)
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "watchdog"))
os.environ["ATRIUM_WATCHDOG_HOME"] = tempfile.mkdtemp(prefix="watchdog-test-")
import atrium_watchdog as watchdog  # noqa: E402

NOW = dt.datetime(2026, 11, 28, 15, 0, tzinfo=dt.timezone(dt.timedelta(hours=-3)))


def rss(*entries):
    items = "".join(
        "<item><title>%s</title><link>%s</link><description>%s</description><pubDate>%s</pubDate></item>"
        % (title, link, text, (NOW - dt.timedelta(hours=1)).strftime("%a, %d %b %Y %H:%M:%S %z"))
        for title, link, text in entries)
    return ("<rss><channel>%s</channel></rss>" % items).encode()


def yes(severity=4, what="Made-up bridge lost funds in an exploit", why="It shares a library with other bridges"):
    return lambda row, cfg: {"relevant": True, "severity": severity, "what": what, "why": why,
                             "category": None, "confidence": "high"}


class Base(unittest.TestCase):
    def setUp(self):
        path = os.path.join(watchdog.HOME, "watchdog.db")
        if os.path.exists(path):
            os.remove(path)
        self.conn = watchdog.db()
        self.cfg = dict(watchdog.DEFAULTS, model="x")
        self.sent, self.boarded = [], []

    def feed(self, by_name):
        watchdog.sources = lambda: [dict({"name": n, "url": "https://example.invalid/" + n}, **extra)
                                for n, (extra, _) in by_name.items()]
        watchdog.collect(self.conn, self.cfg, NOW, fetch_fn=lambda src, state: by_name[src["name"]][1])

    def send(self, text, cfg):
        self.sent.append(text)
        return True

    def board(self, row, cfg):
        self.boarded.append(row["link"])
        return True


class Parsing(unittest.TestCase):
    def test_rss_and_atom(self):
        got = list(watchdog.parse_feed(rss(("A <b>title</b>", "https://a.example/1", "<p>Body</p>"))))
        self.assertEqual((got[0]["title"], got[0]["summary"]), ("A title", "Body"))
        atom = (b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title>'
                b'<link href="https://a.example/2"/><updated>2026-11-28T10:00:00Z</updated></entry></feed>')
        self.assertEqual(list(watchdog.parse_feed(atom))[0]["link"], "https://a.example/2")

    def test_bad_links_and_entities_are_refused(self):
        self.assertEqual(list(watchdog.parse_feed(rss(("T", "javascript:alert(1)", "x")))), [])
        with self.assertRaises(ValueError):
            list(watchdog.parse_feed(b'<!DOCTYPE x [<!ENTITY a "b">]><rss/>'))

    def test_small_losses_are_ignored(self):
        body = json.dumps([{"name": "Tiny", "amount": 60000, "date": NOW.timestamp()},
                           {"name": "Big", "amount": 48e6, "date": NOW.timestamp(), "source": "https://x.example/p"}])
        got = list(watchdog.parse_llama(body.encode(), watchdog.DEFAULTS))
        self.assertEqual([g["title"] for g in got], ["Big exploited, about $48M lost"])


class Stories(Base):
    def test_two_outlets_make_one_story_and_an_alert(self):
        self.feed({"one": ({}, rss(("Made-up Bridge hacked, $48 million stolen from users", "https://one.example/a", ""))),
                   "two": ({}, rss(("Hackers stolen $48 million from Made-up Bridge users", "https://two.example/b", "")))})
        rows = self.conn.execute("SELECT * FROM stories").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(json.loads(rows[0]["sources"])), 2)
        watchdog.decide(self.conn, self.cfg, [], [], judge_fn=yes(4))
        self.assertEqual(self.conn.execute("SELECT state FROM stories").fetchone()[0], "alert")

    def test_one_outlet_alone_never_alerts(self):
        self.feed({"one": ({}, rss(("Made-up Bridge hacked, $48 million stolen", "https://one.example/a", "")))})
        watchdog.decide(self.conn, self.cfg, [], [], judge_fn=yes(5))
        self.assertNotEqual(self.conn.execute("SELECT state FROM stories").fetchone()[0], "alert")

    def test_story_without_a_category_never_reaches_the_model(self):
        self.feed({"one": ({}, rss(("Ten tips for a tidy desk", "https://one.example/a", "")))})
        calls = watchdog.decide(self.conn, self.cfg, [], [], judge_fn=yes(5))
        self.assertEqual(calls, 0)

    def test_model_saying_not_relevant_drops_it(self):
        self.feed({"p": ({"strong": True, "category": "outage"}, rss(("Minor delay in webhooks", "https://p.example/a", "")))})
        watchdog.decide(self.conn, self.cfg, [], [],
                    judge_fn=lambda row, cfg: dict(yes(1)(row, cfg), relevant=False))
        self.assertEqual(self.conn.execute("SELECT state FROM stories").fetchone()[0], "dropped")

    def test_muted_term_scores_zero(self):
        self.feed({"p": ({"strong": True}, rss(("Dogecoin exchange hacked and drained", "https://p.example/a", "")))})
        watchdog.decide(self.conn, self.cfg, [], ["dogecoin"], judge_fn=yes(5))
        self.assertEqual(self.conn.execute("SELECT score FROM stories").fetchone()[0], 0)


class Duplicates(Base):
    def test_two_rare_names_join_differently_worded_headlines(self):
        self.feed({"one": ({}, rss(("Q-Dir and DesktopOK official channels were compromised", "https://one.example/a", ""))),
                   "two": ({}, rss(("Hackers trojanized official Q-Dir and DesktopOK downloads", "https://two.example/b", "")))})
        rows = self.conn.execute("SELECT sources FROM stories").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(json.loads(rows[0][0])), 2)

    def test_one_shared_name_alone_does_not_join(self):
        self.feed({"one": ({}, rss(("Zentro exchange hacked and drained overnight", "https://one.example/a", ""))),
                   "two": ({}, rss(("Regulator approves Zentro licence in Brazil", "https://two.example/b", "")))})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0], 2)

    def test_same_event_in_two_languages_merges_after_the_model_describes_it(self):
        self.feed({"pt": ({}, rss(("Hackers atingem sistema da Força Aérea dos EUA e roubam dados", "https://pt.example/a", ""))),
                   "en": ({}, rss(("Breach hits Air Force platform, attackers stolen files", "https://en.example/b", "")))})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0], 2)
        watchdog.decide(self.conn, self.cfg, [], [],
                    judge_fn=yes(4, what="Hackers breached the US Air Force Cloud One platform"))
        self.assertEqual(watchdog.merge_duplicates(self.conn, NOW), 1)
        kept = self.conn.execute("SELECT * FROM stories WHERE state != 'merged'").fetchall()
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(json.loads(kept[0]["sources"])), 2)
        watchdog.decide(self.conn, self.cfg, [], [], judge_fn=yes(4))
        self.assertEqual(self.conn.execute("SELECT state FROM stories WHERE state != 'merged'").fetchone()[0], "alert")

    def test_different_events_are_not_merged(self):
        self.feed({"one": ({}, rss(("Alpha bridge drained overnight by attackers", "https://one.example/a", ""))),
                   "two": ({}, rss(("Bravo wallet keys stolen in phishing wave", "https://two.example/b", "")))})
        whats = iter(["Alpha bridge lost funds in an exploit", "Bravo wallet users lost keys to phishing"])
        watchdog.decide(self.conn, self.cfg, [], [],
                    judge_fn=lambda row, cfg: dict(yes(4)(row, cfg), what=next(whats)))
        self.assertEqual(watchdog.merge_duplicates(self.conn, NOW), 0)


class Delivery(Base):
    def alert_ready(self, count=1):
        names = ["Alpha bridge drained overnight", "Bravo wallet keys stolen", "Charlie exchange breach confirmed",
                 "Delta lender exploit found", "Echo custody ransomware attack"]
        entries = [(names[i], "https://p.example/%d" % i, "") for i in range(count)]
        self.feed({"p": ({"strong": True}, rss(*entries))})
        watchdog.decide(self.conn, self.cfg, [], [], judge_fn=yes(4))

    def test_shadow_sends_nothing(self):
        self.alert_ready()
        self.assertEqual(watchdog.deliver(self.conn, self.cfg, NOW, send=self.send, board=self.board), 1)
        self.assertEqual((self.sent, self.boarded), ([], []))

    def test_live_sends_and_adds_to_the_board(self):
        self.alert_ready()
        cfg = dict(self.cfg, mode="live")
        watchdog.deliver(self.conn, cfg, NOW, send=self.send, board=self.board)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Source: https://p.example/0", self.sent[0])
        self.assertEqual(self.boarded, ["https://p.example/0"])

    def test_caps_one_per_hour_three_per_day(self):
        self.alert_ready(5)
        cfg = dict(self.cfg, mode="live")
        for hour in range(5):
            watchdog.deliver(self.conn, cfg, NOW + dt.timedelta(hours=hour, minutes=1), send=self.send, board=self.board)
        self.assertEqual(len(self.sent), 3)

    def test_quiet_hours_hold_alerts(self):
        self.alert_ready()
        cfg = dict(self.cfg, mode="live")
        night = NOW.replace(hour=23)
        self.assertEqual(watchdog.deliver(self.conn, cfg, night, send=self.send, board=self.board), 0)
        self.assertEqual(self.sent, [])

    def test_digest_lists_would_be_alerts_once(self):
        self.alert_ready()
        watchdog.deliver(self.conn, self.cfg, NOW, send=self.send, board=self.board)
        evening = NOW.replace(hour=18, minute=5)
        self.assertTrue(watchdog.maybe_digest(self.conn, self.cfg, evening, send=self.send))
        self.assertIn("would have been an alert", self.sent[0])
        self.assertFalse(watchdog.maybe_digest(self.conn, self.cfg, evening, send=self.send))


class ModelOutput(unittest.TestCase):
    def test_advice_and_links_from_the_model_are_removed(self):
        self.assertTrue(watchdog.ADVICE.search(watchdog.fold("Investors should buy now")))
        self.assertTrue(watchdog.ADVICE.search(watchdog.fold("Hora de comprar")))
        self.assertFalse(watchdog.ADVICE.search(watchdog.fold("A short outage hit the exchange")))

    def test_alert_text_has_four_lines(self):
        row = {"category": "hack", "id": 12, "what": "W", "why": "Y", "link": "https://a.example/x",
               "sources": '["a", "b", "c"]', "confidence": "high"}
        self.assertEqual(watchdog.alert_text(row).split("\n"),
                         ["[HACK · W-0012] W", "Why: Y", "Source: https://a.example/x (+2 more)", "Confidence: high"])


if __name__ == "__main__":
    unittest.main()
