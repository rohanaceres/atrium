"""Watchdog's pages: made-up stories, no network, a fake board command."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolation  # noqa: E402,F401  (must come first)
import datetime as dt
import http.client
import json
import os
import stat
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "watchdog"))
os.environ.setdefault("ATRIUM_WATCHDOG_HOME", tempfile.mkdtemp(prefix="watchdog-test-"))
import atrium_watchdog as watchdog  # noqa: E402
import atrium_watchdog_web as web  # noqa: E402

NOW = dt.datetime.now().astimezone().replace(microsecond=0)


def rss(*entries):
    items = "".join(
        "<item><title>%s</title><link>%s</link><description>%s</description><pubDate>%s</pubDate></item>"
        % (title, link, text, (NOW - dt.timedelta(hours=2)).strftime("%a, %d %b %Y %H:%M:%S %z"))
        for title, link, text in entries)
    return ("<rss><channel>%s</channel></rss>" % items).encode()


def verdict(relevant=True, severity=4, what="Made-up bridge lost funds in an exploit"):
    return lambda row, cfg: {"relevant": relevant, "severity": severity, "what": what,
                             "why": "It matters to bridges", "category": None, "confidence": "high"}


class Base(unittest.TestCase):
    def setUp(self):
        for name in ("watchdog.db", "sent-to-board.json", "config.json"):
            path = os.path.join(watchdog.HOME, name)
            if os.path.exists(path):
                os.remove(path)
        self.conn = watchdog.db()
        self.cfg = dict(watchdog.DEFAULTS, model="x")
        web._sends[:] = []

    def feed(self, by_name, judge=None):
        watchdog.sources = lambda: [dict({"name": n, "url": "https://example.invalid/" + n}, **extra)
                                for n, (extra, _) in by_name.items()]
        watchdog.collect(self.conn, self.cfg, NOW, fetch_fn=lambda src, state: by_name[src["name"]][1])
        watchdog.decide(self.conn, self.cfg, [], [], judge_fn=judge or verdict())
        self.conn.commit()

    def kept_and_dropped(self):
        self.feed({"one": ({}, rss(("Alpha bridge hacked, funds stolen from users", "https://one.example/a", ""))),
                   "two": ({}, rss(("Hackers stolen funds from Alpha bridge users", "https://two.example/b", ""),
                                   ("Ten tips for a tidy desk", "https://two.example/tips", "")))})


class Findings(Base):
    def test_only_kept_stories_with_every_source_link(self):
        self.kept_and_dropped()
        out = web.findings({})
        self.assertEqual(len(out["findings"]), 1)
        item = out["findings"][0]
        self.assertEqual([s["link"] for s in item["sources"]], ["https://one.example/a", "https://two.example/b"])
        self.assertEqual([s["host"] for s in item["sources"]], ["one.example", "two.example"])
        self.assertTrue(item["alert"])
        self.assertFalse(item["on_board"])

    def test_event_time_is_the_publication_time(self):
        self.kept_and_dropped()
        event = web.findings({})["findings"][0]["event"]
        self.assertEqual((event["precision"], event["basis"]), ("time", "published"))
        expect = (NOW - dt.timedelta(hours=2)).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(event["at"], expect)

    def test_a_day_only_source_stays_a_day(self):
        day = NOW.astimezone(dt.timezone.utc).strftime("%Y-%m-%d")
        body = json.dumps({"vulnerabilities": [{"cveID": "CVE-2026-99999", "vulnerabilityName": "Made-up flaw",
                                                "vendorProject": "Acme", "product": "Thing", "dateAdded": day,
                                                "shortDescription": "x", "knownRansomwareCampaignUse": "Known"}]}).encode()
        self.feed({"kev": ({"kind": "kev", "strong": True}, body)}, judge=verdict(severity=5, what="Acme Thing flaw is exploited"))
        event = web.findings({})["findings"][0]["event"]
        self.assertEqual(event, {"at": day, "precision": "day", "basis": "listed"})

    def test_cursor_and_bad_input(self):
        self.kept_and_dropped()
        first = web.findings({})["findings"][0]["id"]
        self.assertEqual(web.findings({"before": [str(first)]})["findings"], [])
        with self.assertRaises(web.Bad):
            web.findings({"limit": ["many"]})
        with self.assertRaises(web.Bad):
            web.findings({"category": ["nonsense"]})


class Status(Base):
    def test_parts_add_up_and_reasons_are_named(self):
        self.kept_and_dropped()
        out = web.state()
        card = out["alerts"][0]
        p = card["parts"]
        self.assertEqual(p["base"] + p["primary"] + p["sources"] + p["size"] + p["watch"] + p["severity"], card["score"])
        self.assertEqual(card["reason"], "alert")
        self.assertEqual(out["dropped"]["groups"], [{"reason": "no_category", "count": 1}])
        self.assertEqual(web.dropped({"reason": ["no_category"]})["stories"][0]["title"], "Ten tips for a tidy desk")

    def test_one_weak_source_is_digest_with_the_gate_named(self):
        self.feed({"one": ({}, rss(("Alpha bridge hacked, funds stolen from users", "https://one.example/a", "")))},
                  judge=verdict(severity=5))
        card = web.state()["digest"][0]
        self.assertEqual((card["score"], card["reason"]), (70, "no_gate"))

    def test_settings_never_leak(self):
        with open(os.path.join(watchdog.HOME, "config.json"), "w") as fh:
            json.dump({"signal_recipient": "SECRET-RECIPIENT", "signal_group": "SECRET-GROUP", "commit": "/x/commit"}, fh)
        self.kept_and_dropped()
        text = json.dumps(web.state()) + json.dumps(web.findings({}))
        self.assertNotIn("SECRET", text)
        self.assertNotIn("/x/commit", text)

    def test_the_database_is_not_changed(self):
        self.kept_and_dropped()
        self.conn.close()
        path = os.path.join(watchdog.HOME, "watchdog.db")
        before = open(path, "rb").read()
        web.state(); web.findings({}); web.dropped({"reason": ["no_category"]})
        self.assertEqual(open(path, "rb").read(), before)


class Send(Base):
    def setUp(self):
        super().setUp()
        self.calls = os.path.join(watchdog.HOME, "commit-calls.txt")
        if os.path.exists(self.calls):
            os.remove(self.calls)
        script = os.path.join(watchdog.HOME, "fake-commit")
        with open(script, "w") as fh:
            fh.write('#!/bin/sh\nprintf "%%s\\n" "$*" >> "%s"\necho "PER-7 · Read it · P4"\n' % self.calls)
        os.chmod(script, stat.S_IRWXU)
        with open(os.path.join(watchdog.HOME, "config.json"), "w") as fh:
            json.dump({"commit": script, "board_zone": "personal"}, fh)
        self.kept_and_dropped()
        self.story = web.findings({})["findings"][0]["id"]

    def test_adds_read_link_once(self):
        code, out = web.send_to_board(self.story)
        self.assertEqual((code, out["ok"], out["already"]), (200, True, False))
        args = open(self.calls).read()
        self.assertIn("--title Read https://one.example/a", args)
        self.assertIn("--zone personal", args)
        code, out = web.send_to_board(self.story)
        self.assertTrue(out["already"])
        self.assertEqual(len(open(self.calls).read().splitlines()), 1)
        self.assertTrue(web.findings({})["findings"][0]["on_board"])

    def test_unknown_or_dropped_story_is_refused(self):
        self.assertEqual(web.send_to_board(9999)[0], 404)
        dropped = self.conn.execute("SELECT id FROM stories WHERE state = 'dropped'").fetchone()[0]
        self.assertEqual(web.send_to_board(dropped)[0], 404)
        self.assertFalse(os.path.exists(self.calls))


class Http(Base):
    def setUp(self):
        super().setUp()
        self.kept_and_dropped()
        self.server = web.http.server.ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=body, headers=headers or {})
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res, data

    def test_pages_and_headers(self):
        for path in ("/watchdog/", "/watchdog/status/", "/watchdog/app.js", "/watchdog/watchdog.css", "/watchdog/findings.json", "/watchdog/state.json"):
            res, _ = self.call("GET", path)
            self.assertEqual(res.status, 200, path)
            self.assertIn("default-src 'none'", res.getheader("Content-Security-Policy"))
            self.assertEqual(res.getheader("Referrer-Policy"), "no-referrer")
        self.assertEqual(self.call("GET", "/watchdog/../etc/passwd")[0].status, 404)
        self.assertEqual(self.call("GET", "/watchdog/findings.json?limit=x")[0].status, 422)
        self.assertEqual(self.call("PUT", "/watchdog/send")[0].status, 405)

    def test_send_needs_the_pages_own_request(self):
        body = json.dumps({"id": 1})
        host = "127.0.0.1:%d" % self.port
        good = {"Content-Type": "application/json", "X-Atrium": "watchdog", "Origin": "http://" + host}
        self.assertEqual(self.call("POST", "/watchdog/send", body, {"Content-Type": "application/json"})[0].status, 403)
        self.assertEqual(self.call("POST", "/watchdog/send", body, dict(good, Origin="https://evil.example"))[0].status, 403)
        self.assertEqual(self.call("POST", "/watchdog/send", body,
                                   dict(good, **{"Content-Type": "application/x-www-form-urlencoded"}))[0].status, 403)
        self.assertEqual(self.call("POST", "/watchdog/send", "{\"id\": \"1\"}", good)[0].status, 422)
        res, data = self.call("POST", "/watchdog/send", body, good)      # allowed through; no board is configured
        self.assertEqual(res.status, 503)


if __name__ == "__main__":
    unittest.main()
