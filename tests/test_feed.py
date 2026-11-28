"""The change feed and the owner-edit rule. Made-up items, a fake board command, a temporary home."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolation  # noqa: E402,F401  (must come first)
import datetime as dt
import importlib
import json
import os
import socket
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "intake"))
import feed  # noqa: E402

T0 = dt.datetime(2026, 11, 28, 10, 0, tzinfo=dt.timezone(dt.timedelta(hours=-3)))


def item(task_id, ident, zone="work", done=False, closed_as=None, due=None, priority=None, title=None,
         source="api-corp", updated=T0, labels=()):
    return {"task_id": task_id, "ident": ident, "zone": zone, "title": title or "Made-up %s" % ident,
            "done": done, "closed_as": closed_as, "done_at": updated.isoformat() if done else None,
            "due": due, "priority": priority, "waiting": "waiting" in labels, "nature": None, "tier": None,
            "source": source, "updated": updated.isoformat()}


def mem():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""CREATE TABLE requests (id TEXT, client TEXT, ref TEXT, status TEXT, commitments TEXT);""")
    conn.executescript(feed.SCHEMA)
    return conn


class Snapshot(unittest.TestCase):
    def setUp(self):
        self.conn = mem()
        self.conn.execute("INSERT INTO requests VALUES ('r1', 'corp', 'ask-1', 'done', '[\"WORK-1\"]')")
        feed.record_write(self.conn, "WORK-1", "corp", "create", when=T0)

    def page(self, since=None, zones=("work",), client="corp"):
        return feed.read(self.conn, client, list(zones), since)

    def test_first_page_open_items_with_links(self):
        feed.refresh(self.conn, [item(1, "WORK-1"), item(2, "WORK-2", source="signal"),
                                 item(3, "PER-1", zone="personal", source="signal")], T0)
        out = self.page()
        self.assertTrue(out["complete"])
        got = {i["ident"]: i for i in out["items"]}
        self.assertEqual(sorted(got), ["WORK-1", "WORK-2"])               # personal never shown
        self.assertEqual((got["WORK-1"]["ref"], got["WORK-1"]["request_id"]), ("ask-1", "r1"))
        self.assertEqual((got["WORK-1"]["origin"], got["WORK-1"]["last_change_by"]), ("corp", "corp"))
        self.assertEqual((got["WORK-2"]["origin"], got["WORK-2"]["ref"]), ("assistant", None))
        for field in ("description", "comments", "reminders"):
            self.assertNotIn(field, got["WORK-1"])

    def test_owner_closes_and_feed_says_so(self):
        feed.refresh(self.conn, [item(1, "WORK-1")], T0)
        cursor = self.page()["cursor"]
        later = T0 + dt.timedelta(hours=2)
        feed.refresh(self.conn, [item(1, "WORK-1", done=True, updated=later)], later)
        out = self.page(cursor)
        self.assertEqual([(i["ident"], i["status"], i["last_change_by"], i["version"]) for i in out["items"]],
                         [("WORK-1", "done", "owner", 2)])
        self.assertEqual(self.page(out["cursor"])["items"], [])          # nothing new since

    def test_cancelled_moved_and_deleted(self):
        feed.refresh(self.conn, [item(1, "WORK-1"), item(2, "WORK-2"), item(3, "WORK-3")], T0)
        cursor = self.page()["cursor"]
        later = T0 + dt.timedelta(hours=1)
        feed.refresh(self.conn, [item(1, "WORK-1", done=True, closed_as="cancelled", updated=later),
                                 item(2, "PER-9", zone="personal", title="Private now", updated=later)], later)
        got = {i["ident"]: i for i in self.page(cursor)["items"]}
        self.assertEqual(got["WORK-1"]["status"], "cancelled")
        self.assertEqual((got["WORK-2"]["status"], got["WORK-2"]["title"]), ("moved_out", "Made-up WORK-2"))
        self.assertNotIn("PER-9", json.dumps(got))                        # its new place is not disclosed
        self.assertEqual(got["WORK-3"]["status"], "deleted")

    def test_echo_of_our_own_change(self):
        feed.refresh(self.conn, [item(1, "WORK-1")], T0)
        cursor = self.page()["cursor"]
        later = T0 + dt.timedelta(hours=1)
        feed.record_write(self.conn, "WORK-1", "corp", "change", when=later)
        feed.refresh(self.conn, [item(1, "WORK-1", priority=1, updated=later)], later)
        self.assertEqual(self.page(cursor)["items"][0]["last_change_by"], "corp")

    def test_owner_change_on_the_page_is_the_owners(self):
        feed.refresh(self.conn, [item(1, "WORK-1")], T0)
        later = T0 + dt.timedelta(hours=1)
        feed.record_write(self.conn, "WORK-1", "corp", "change", by="owner", when=later)
        feed.refresh(self.conn, [item(1, "WORK-1", priority=2, updated=later)], later)
        self.assertEqual(feed.item_for(self.conn, "WORK-1")["last_change_by"], "owner")

    def test_owner_since_last_write(self):
        feed.refresh(self.conn, [item(1, "WORK-1")], T0)
        row = feed.item_for(self.conn, "WORK-1")
        self.assertFalse(feed.owner_since_last_write(self.conn, row, "corp", T0.isoformat()))
        later = T0 + dt.timedelta(hours=1)
        feed.refresh(self.conn, [item(1, "WORK-1", due="2026-12-05T18:00:00-03:00", updated=later)], later)
        row = feed.item_for(self.conn, "WORK-1")
        self.assertTrue(feed.owner_since_last_write(self.conn, row, "corp", T0.isoformat()))

    def test_paging_and_bad_cursor(self):
        feed.refresh(self.conn, [item(i, "WORK-%d" % i, source="signal") for i in range(1, 6)], T0)
        first = feed.read(self.conn, "corp", ["work"], None, 2)
        self.assertEqual((len(first["items"]), first["complete"]), (2, False))
        rest = feed.read(self.conn, "corp", ["work"], first["cursor"], 200)
        self.assertEqual(len(rest["items"]), 3)
        self.assertTrue(rest["complete"])
        for bad in ("x", "s999", "s-1"):
            with self.assertRaises(feed.Bad):
                feed.read(self.conn, "corp", ["work"], bad)
        with self.assertRaises(feed.Bad):
            feed.read(self.conn, "corp", ["work"], None, 0)

    def test_old_closed_items_are_left_out_of_the_first_page(self):
        old = T0 - dt.timedelta(days=40)
        feed.refresh(self.conn, [item(1, "WORK-1", done=True, updated=old), item(2, "WORK-2")], T0)
        self.assertEqual([i["ident"] for i in self.page()["items"]], ["WORK-2"])

    def test_another_client_gets_no_refs(self):
        feed.refresh(self.conn, [item(1, "WORK-1")], T0)
        got = self.page(client="other")["items"][0]
        self.assertEqual((got["ref"], got["request_id"]), (None, None))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Http(unittest.TestCase):
    """The route, the rate limit, the 409 rule and priority 5, through the real handler."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ.update(ATRIUM_INTAKE_HOME=cls.tmp.name, ATRIUM_INTAKE_PORT=str(free_port()),
                          ATRIUM_INTAKE_RUNNER="echo")
        sys.modules.pop("atrium_intake", None)
        cls.mod = importlib.import_module("atrium_intake")
        cls.mod.HOME = cls.tmp.name
        cls.mod.DB_PATH = os.path.join(cls.tmp.name, "intake.db")
        cls.board = os.path.join(cls.tmp.name, "board.json")
        cls.commit = os.path.join(cls.tmp.name, "fake-commit")
        with open(cls.commit, "w") as fh:
            fh.write('#!/bin/bash\nif [ "$1" = export ]; then cat "%s"; exit 0; fi\n'
                     'printf "%%s\\n" "$@" > "$0.args"\necho "WORK-1 · Made-up · changed"\n' % cls.board)
        os.chmod(cls.commit, 0o755)
        cls.mod.run_config = lambda: {"commit": cls.commit}
        cls.key = cls.mod.key_add("corp", "work")
        cls.base = "http://127.0.0.1:%d" % cls.mod.LISTEN[1]
        cls.server = cls.mod.http.server.ThreadingHTTPServer(cls.mod.LISTEN, cls.mod.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()
        sys.modules.pop("atrium_intake", None)       # the API tests import their own copy

    def setBoard(self, items, expire=True):
        """Change the board by hand. The API's copy is let go, as it would be after FEED_FRESH seconds,
        unless `expire` is False (the change is what a write through the API just did)."""
        with open(self.board, "w") as fh:
            json.dump({"items": items}, fh)
        if expire:
            self.mod.query("DELETE FROM feed_meta WHERE key = 'refreshed_at'", (), write=True)

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + self.key,
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, json.loads(res.read() or b"null"), dict(res.headers)
        except urllib.error.HTTPError as err:
            with err:
                return err.code, json.loads(err.read() or b"null"), dict(err.headers)

    def finished_request(self, ref, ident="WORK-1"):
        status, body, _ = self.call("POST", "/v1/requests", {"prompt": "gist", "ref": ref,
                                                             "item": {"title": "Made-up thing", "priority": 5}})
        self.assertEqual(status, 201)
        self.assertEqual(body["item"]["priority"], 4)                    # 5 is kept as the board's lowest
        rid = body["id"]
        created = (T0 - dt.timedelta(hours=1)).isoformat()
        self.mod.query("UPDATE requests SET status = 'done', commitments = ?, finished_at = ? "
                       "WHERE id = ?", (json.dumps([ident]), created, rid), write=True)
        return rid

    def test_flow(self):
        rid = self.finished_request("ask-flow")
        self.setBoard([item(1, "WORK-1", source="api-corp", updated=T0 - dt.timedelta(hours=1))])
        self.mod.FEED_CALLS.clear()
        status, page, _ = self.call("GET", "/v1/items")
        self.assertEqual(status, 200, page)
        self.assertEqual((page["items"][0]["ref"], page["items"][0]["request_id"]), ("ask-flow", rid))
        status, _, headers = self.call("GET", "/v1/items?since=" + page["cursor"])
        self.assertEqual(status, 429)
        self.assertIn("Retry-After", headers)

        # the owner moves the due date on the board; an escalation is refused with the item as it is now
        self.setBoard([item(1, "WORK-1", source="api-corp", due="2026-12-09T18:00:00-03:00", updated=T0)])
        status, body, _ = self.call("PATCH", "/v1/requests/" + rid, {"due": "2026-12-01T18:00:00-03:00"})
        self.assertEqual((status, body["error"]["code"]), (409, "owner_changed"))
        self.assertEqual(body["item"]["due"], "2026-12-09T18:00:00-03:00")

        # the same change made by the owner on the laptop's page goes through
        status, body, _ = self.call("PATCH", "/v1/requests/" + rid,
                                    {"priority": 5, "by": "owner"})
        self.assertEqual(status, 200, body)
        with open(self.commit + ".args") as fh:
            self.assertEqual(fh.read().split("\n")[:4], ["change", "WORK-1", "--priority", "4"])

        # the owner closes it; resolving afterwards is a quiet success
        self.setBoard([item(1, "WORK-1", source="api-corp", done=True, updated=T0 + dt.timedelta(hours=3))])
        status, body, _ = self.call("PATCH", "/v1/requests/" + rid, {"resolved": True})
        self.assertEqual((status, body["item"]["status"]), (200, "done"))
        status, body, _ = self.call("PATCH", "/v1/requests/" + rid, {"priority": 1, "by": "owner"})
        self.assertEqual((status, body["error"]["code"]), (409, "item_closed"))

        self.assertEqual(self.call("PATCH", "/v1/requests/" + rid, {"by": "robot", "priority": 1})[0], 422)
        self.assertEqual(self.call("POST", "/v1/items")[0], 405)

    def test_feed_is_fresh_after_a_write(self):
        """A read right after a write sees the board as the write left it, not the copy taken before it."""
        rid = self.finished_request("ask-fresh", "WORK-2")
        self.setBoard([item(2, "WORK-2", source="api-corp", updated=T0 - dt.timedelta(hours=1))])
        self.mod.FEED_CALLS.clear()
        status, page, _ = self.call("GET", "/v1/items")
        self.assertEqual(status, 200, page)
        status, body, _ = self.call("PATCH", "/v1/requests/" + rid, {"resolved": True, "by": "owner"})
        self.assertEqual(status, 200, body)
        self.setBoard([item(2, "WORK-2", source="api-corp", done=True, updated=feed.now())], expire=False)
        self.mod.FEED_CALLS.clear()
        status, page, _ = self.call("GET", "/v1/items?since=" + page["cursor"])
        self.assertEqual(status, 200, page)
        self.assertEqual([(i["ident"], i["status"], i["last_change_by"]) for i in page["items"]],
                         [("WORK-2", "done", "owner")])


if __name__ == "__main__":
    unittest.main()
