"""Tests for the intake API. Run: python3 -m unittest discover -s tests -v

Uses a temporary home, a free port and an echo runner, so the assistant and the
real database are never touched.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolation  # noqa: E402,F401  (must come first)
import importlib
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "intake"))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class IntakeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ.update(ATRIUM_INTAKE_HOME=cls.tmp.name, ATRIUM_INTAKE_PORT=str(free_port()),
                          ATRIUM_INTAKE_RUNNER="echo")
        cls.mod = importlib.import_module("atrium_intake")
        cls.base = "http://127.0.0.1:%d" % cls.mod.LISTEN[1]
        cls.key = cls.mod.key_add("alpha")
        cls.other = cls.mod.key_add("beta")
        cls.server = cls.mod.http.server.ThreadingHTTPServer(cls.mod.LISTEN, cls.mod.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def call(self, method, path, body=None, key="default"):
        headers = {"Content-Type": "application/json"}
        key = self.key if key == "default" else key
        if key:
            headers["Authorization"] = "Bearer " + key
        data = body if isinstance(body, bytes) else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                raw = res.read()
                return res.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as err:
            with err:
                raw = err.read()
            return err.code, json.loads(raw) if raw else None

    def make(self, prompt="review documentation xyz", **extra):
        status, body = self.call("POST", "/v1/requests", dict(prompt=prompt, **extra))
        self.assertEqual(status, 201, body)
        return body

    def test_health_needs_no_key(self):
        self.assertEqual(self.call("GET", "/health", key=None), (200, {"ok": True}))

    def test_missing_and_wrong_keys_are_refused(self):
        for key in (None, "atr_wrong", ""):
            status, body = self.call("GET", "/v1/requests", key=key)
            self.assertEqual((status, body["error"]["code"]), (401, "unauthorized"))
        self.assertEqual(self.call("POST", "/v1/requests", {"prompt": "x"}, key=None)[0], 401)

    def test_revoked_key_stops_working(self):
        key = self.mod.key_add("gamma")
        self.assertEqual(self.call("GET", "/v1/requests", key=key)[0], 200)
        self.mod.key_revoke("gamma")
        self.assertEqual(self.call("GET", "/v1/requests", key=key)[0], 401)

    def test_keys_are_stored_hashed(self):
        with open(self.mod.DB_PATH, "rb") as fh:
            self.assertNotIn(self.key.encode(), fh.read())

    def test_create_read_update_delete(self):
        made = self.make()
        self.assertEqual((made["status"], made["prompt"]), ("queued", "review documentation xyz"))
        rid = made["id"]
        self.assertEqual(self.call("GET", "/v1/requests/" + rid)[1]["id"], rid)
        status, body = self.call("PATCH", "/v1/requests/" + rid, {"prompt": "review documentation abc"})
        self.assertEqual((status, body["prompt"]), (200, "review documentation abc"))
        listed = self.call("GET", "/v1/requests?status=queued")[1]["requests"]
        self.assertIn(rid, [r["id"] for r in listed])
        self.assertEqual(self.call("DELETE", "/v1/requests/" + rid), (204, None))
        self.assertEqual(self.call("GET", "/v1/requests/" + rid)[0], 404)

    def test_cancel_then_no_more_changes(self):
        rid = self.make()["id"]
        status, body = self.call("PATCH", "/v1/requests/" + rid, {"status": "cancelled"})
        self.assertEqual((status, body["status"]), (200, "cancelled"))
        status, body = self.call("PATCH", "/v1/requests/" + rid, {"prompt": "again"})
        self.assertEqual((status, body["error"]["code"]), (409, "not_queued"))

    def test_clients_cannot_see_each_other(self):
        rid = self.make("only for alpha")["id"]
        self.assertEqual(self.call("GET", "/v1/requests/" + rid, key=self.other)[0], 404)
        self.assertEqual(self.call("DELETE", "/v1/requests/" + rid, key=self.other)[0], 404)
        self.assertEqual(self.call("PATCH", "/v1/requests/" + rid, {"prompt": "x"}, key=self.other)[0], 404)
        ids = [r["id"] for r in self.call("GET", "/v1/requests", key=self.other)[1]["requests"]]
        self.assertNotIn(rid, ids)

    def test_same_ref_is_not_duplicated(self):
        first = self.make("weekly sync notes", ref="slack-123")
        status, again = self.call("POST", "/v1/requests", {"prompt": "weekly sync notes", "ref": "slack-123"})
        self.assertEqual((status, again["id"]), (200, first["id"]))

    def test_bad_input_is_rejected(self):
        cases = [({"prompt": ""}, 422, "invalid_prompt"), ({}, 422, "invalid_prompt"),
                 ({"prompt": 7}, 422, "invalid_prompt"),
                 ({"prompt": "x" * (self.mod.MAX_PROMPT + 1)}, 422, "prompt_too_long"),
                 ({"prompt": "ok", "ref": "r" * 200}, 422, "invalid_ref")]
        for body, want, code in cases:
            status, out = self.call("POST", "/v1/requests", body)
            self.assertEqual((status, out["error"]["code"]), (want, code))
        self.assertEqual(self.call("POST", "/v1/requests", b"not json")[1]["error"]["code"], "invalid_json")
        self.assertEqual(self.call("POST", "/v1/requests", b"x" * (self.mod.MAX_BODY + 1))[0], 413)
        rid = self.make()["id"]
        self.assertEqual(self.call("PATCH", "/v1/requests/" + rid, {"status": "done"})[0], 422)
        self.assertEqual(self.call("PATCH", "/v1/requests/" + rid, {"result": "forged"})[0], 422)
        self.assertEqual(self.call("GET", "/v1/requests?status=nope")[0], 422)
        self.assertEqual(self.call("GET", "/v1/other")[0], 404)
        self.assertEqual(self.call("PUT", "/v1/requests/" + rid, {"prompt": "x"})[0], 405)

    def test_worker_runs_a_request_and_records_the_result(self):
        rid = self.make("Send report WORK-3 and PER-12 follow-up")["id"]
        while self.mod.work_once():
            pass
        body = self.call("GET", "/v1/requests/" + rid)[1]
        self.assertEqual(body["status"], "done")
        self.assertEqual(body["result"], "echo: Send report WORK-3 and PER-12 follow-up")
        self.assertEqual(body["commitments"], ["WORK-3", "PER-12"])
        self.assertTrue(body["started_at"] and body["finished_at"])
        self.assertEqual(self.call("PATCH", "/v1/requests/" + rid, {"prompt": "late"})[0], 409)
        self.assertEqual(self.call("DELETE", "/v1/requests/" + rid)[0], 204)

    def test_running_request_cannot_be_deleted(self):
        rid = self.make()["id"]
        self.mod.query("UPDATE requests SET status = 'running' WHERE id = ?", (rid,), write=True)
        status, body = self.call("DELETE", "/v1/requests/" + rid)
        self.assertEqual((status, body["error"]["code"]), (409, "running"))
        self.mod.query("UPDATE requests SET status = 'done' WHERE id = ?", (rid,), write=True)

    def test_queue_limit(self):
        key = self.mod.key_add("delta")
        for i in range(self.mod.MAX_QUEUED):
            self.assertEqual(self.call("POST", "/v1/requests", {"prompt": "item %d" % i}, key=key)[0], 201)
        status, body = self.call("POST", "/v1/requests", {"prompt": "one too many"}, key=key)
        self.assertEqual((status, body["error"]["code"]), (429, "queue_full"))

    def test_key_limited_to_zones(self):
        self.mod.key_add("zoned", "work, career")
        self.assertEqual(self.mod.zones_for("zoned"), ["career", "work"])
        self.assertIsNone(self.mod.zones_for("alpha"))
        row = {"id": "x", "client": "zoned", "prompt": "What is on my list?", "item": None}
        # no fast path configured: a limited key never reaches the assistant
        ok, text, route = self.mod.handle(row)
        self.assertEqual((ok, route), (False, "capture"))
        self.assertIn("career, work", text)
        seen = {}
        real_cfg, real_capture = self.mod.run_config, self.mod.capture.capture
        self.mod.run_config = lambda: {"capture_model": "m", "commit": "c"}
        try:
            self.mod.capture.capture = lambda prompt, client, cfg, zones=None: seen.update(zones=zones) or "WORK-1 · x"
            self.assertEqual(self.mod.handle(row), (True, "WORK-1 · x", "capture"))
            self.assertEqual(seen["zones"], ["career", "work"])

            def decline(*a, **k):
                raise self.mod.capture.Unfit("not a plain commitment")
            self.mod.capture.capture = decline
            self.assertEqual(self.mod.handle(row)[0], False)
            # a key without zones falls back to the assistant (echo runner here)
            self.assertEqual(self.mod.handle(dict(row, client="alpha")), (True, "echo: What is on my list?", "assistant"))
        finally:
            self.mod.run_config, self.mod.capture.capture = real_cfg, real_capture
        self.mod.key_zones("zoned", "all")
        self.assertIsNone(self.mod.zones_for("zoned"))

    def fake_commit(self):
        """A stand-in for atrium-commit that records its arguments."""
        path = os.path.join(self.tmp.name, "fake-commit")
        with open(path, "w") as fh:
            fh.write('#!/bin/bash\nif [ "$1" = export ]; then echo \'{"items": []}\'; exit 0; fi\n'
                     'printf "%s\\n" "$@" > "$0.args"\n'
                     'echo "WORK-9 · thing · due Thu 26 Nov 18:00"\n')
        os.chmod(path, 0o755)
        return path

    def test_structured_item(self):
        bad = [{"title": "x"}, {"title": "ok title", "zone": "moon"}, {"title": "ok title", "priority": 9},
               {"title": "ok title", "nature": "Not A Slug"}, {"title": "ok title", "extra": 1},
               {"title": "ok title", "alert": "yes"}, "text"]
        for item in bad:
            status, body = self.call("POST", "/v1/requests", {"prompt": "p", "item": item})
            self.assertEqual((status, body["error"]["code"]), (422, "invalid_item"), item)
        self.mod.key_add("workonly", "work")
        with self.assertRaises(self.mod.items.Bad):
            self.mod.items.clean_item({"title": "ok title", "zone": "personal"}, ["work"])
        item = {"title": "Send SOX evidence", "due": "2026-11-26T18:00:00-03:00", "priority": 1,
                "tier": 2, "nature": "sox-control", "requester": "Audit team"}
        real_cfg = self.mod.run_config
        self.mod.run_config = lambda: {"commit": self.fake_commit()}
        try:
            row = {"id": "y", "client": "alpha", "prompt": "gist", "item": json.dumps(self.mod.items.clean_item(item))}
            ok, text, route = self.mod.handle(row)
            self.assertEqual((ok, route), (True, "direct"))
            self.assertIn("WORK-9", text)
            with open(self.fake_commit() + ".args") as fh:
                args = fh.read().split("\n")
            for want in ("add", "Send SOX evidence", "work", "api-alpha", "2026-11-26T18:00:00-03:00",
                         "--priority", "1", "nature:sox-control", "tier:2", "Audit team"):
                self.assertIn(want, args)
            # escalate, then resolve, the commitment of a finished request
            status, body = self.call("POST", "/v1/requests", {"prompt": "gist", "item": item})
            self.assertEqual(status, 201)
            self.assertEqual(body["item"]["nature"], "sox-control")
            rid = body["id"]
            self.mod.query("UPDATE requests SET status = 'done', result = 'WORK-9 · thing', "
                           "commitments = '[\"WORK-9\"]' WHERE id = ?", (rid,), write=True)
            self.assertEqual(self.call("PATCH", "/v1/requests/" + rid, {"nonsense": 1})[0], 422)
            self.assertEqual(self.call("PATCH", "/v1/requests/" + rid, {"alert": True})[0], 422)
            status, body = self.call("PATCH", "/v1/requests/" + rid, {"priority": 1, "due": "hoje 18:00"})
            self.assertEqual(status, 200)
            with open(self.fake_commit() + ".args") as fh:
                self.assertEqual(fh.read().split("\n")[:6], ["change", "WORK-9", "--due", "hoje 18:00", "--priority", "1"])
            self.assertEqual(self.call("PATCH", "/v1/requests/" + rid, {"resolved": True})[0], 200)
            with open(self.fake_commit() + ".args") as fh:
                self.assertEqual(fh.read().split("\n")[:2], ["done", "WORK-9"])
        finally:
            self.mod.run_config = real_cfg

    def test_waiting_on_item(self):
        it = self.mod.items
        with self.assertRaises(it.Bad):
            it.clean_item({"title": "ok title", "waiting_on": True, "alert_only": True})
        with self.assertRaises(it.Bad):
            it.clean_item({"title": "ok title", "waiting_on": "yes"})
        item = it.clean_item({"title": "Receive the vendor quote", "waiting_on": True, "requester": "key peer"})
        ok, text = it.add(item, "gist", "alpha", {"commit": self.fake_commit()})
        self.assertTrue(ok)
        with open(self.fake_commit() + ".args") as fh:
            args = fh.read().split("\n")
        self.assertEqual(args[args.index("waiting") - 1], "--label")

    def test_events_window(self):
        def ev(ref, start, end, **more):
            return dict({"ref": ref, "title": "Sync " + ref, "start": start, "end": end}, **more)
        window = {"from": "2026-11-23T00:00:00-03:00", "to": "2026-11-30T00:00:00-03:00"}
        a = ev("a", "2026-11-24T10:00:00-03:00", "2026-11-24T11:00:00-03:00")
        b = ev("b", "2026-11-25T14:00:00-03:00", "2026-11-25T14:30:00-03:00")
        c = ev("c", "2026-11-26", "2026-11-27", all_day=True)
        status, body = self.call("PUT", "/v1/events", dict(window, events=[a, b, c]))
        self.assertEqual((status, body), (200, {"events": 3, "removed": 0}))
        # the same window again without b, and a with its real times: b is gone, a is updated
        a2 = dict(a, started="2026-11-24T10:03:00-03:00", ended="2026-11-24T10:52:00-03:00")
        status, body = self.call("PUT", "/v1/events", dict(window, events=[a2, c]))
        self.assertEqual((status, body), (200, {"events": 2, "removed": 1}))
        query = "?from=2026-11-01T00:00:00-03:00&to=2026-12-31T00:00:00-03:00".replace(":", "%3A")
        status, body = self.call("GET", "/v1/events" + query)
        self.assertEqual([e["ref"] for e in body["events"]], ["a", "c"])
        self.assertEqual(body["events"][0]["started"], "2026-11-24T10:03:00-03:00")
        self.assertTrue(body["events"][1]["all_day"])
        # an event outside the window sent is untouched by a sync of another window
        later = {"from": "2026-12-01T00:00:00-03:00", "to": "2026-12-02T00:00:00-03:00", "events": []}
        self.assertEqual(self.call("PUT", "/v1/events", later)[1], {"events": 0, "removed": 0})
        # another client sees nothing of it, and no key sees nothing at all
        self.assertEqual(self.call("GET", "/v1/events" + query, key=self.other)[1], {"events": []})
        self.assertEqual(self.call("GET", "/v1/events" + query, key=None)[0], 401)
        self.assertEqual(self.call("DELETE", "/v1/events")[0], 405)

    def test_events_are_checked(self):
        window = {"from": "2026-11-23T00:00:00-03:00", "to": "2026-11-30T00:00:00-03:00"}
        ok = {"ref": "a", "title": "Sync", "start": "2026-11-24T10:00:00-03:00", "end": "2026-11-24T11:00:00-03:00"}
        bad = [
            dict(window, events=[dict(ok, title="x" * 81)]),                    # an agenda, not a title
            dict(window, events=[dict(ok, start="2026-11-24T10:00:00")]),       # no offset
            dict(window, events=[dict(ok, end="2026-11-24T09:00:00-03:00")]),   # ends before it starts
            dict(window, events=[dict(ok, notes="private")]),                   # unknown field
            dict(window, events=[ok, ok]),                                      # same ref twice
            dict(window, events=[dict(ok, start="2026-12-24T10:00:00-03:00", end="2026-12-24T11:00:00-03:00")]),
            dict(window, events=[dict(ok, started="2026-11-24T11:00:00-03:00", ended="2026-11-24T10:00:00-03:00")]),
            dict(window, to="2027-11-30T00:00:00-03:00", events=[]),            # window too long
            dict(window, zone="moon", events=[]),
            {"events": []},
        ]
        for body in bad:
            status, out = self.call("PUT", "/v1/events", body)
            self.assertEqual((status, out["error"]["code"]), (422, "invalid_events"), body)
        self.mod.key_add("workcal", "work")
        with self.assertRaises(self.mod.events.Bad):
            self.mod.events.clean_sync(dict(window, zone="personal", events=[]), ["work"])
        self.assertEqual(self.mod.events.clean_sync(dict(window, events=[]), ["work"])["zone"], "work")

    def test_alert_needs_a_group_and_is_capped(self):
        it = self.mod.items
        only = it.clean_item({"title": "Provider incident on the card network", "alert_only": True})
        ok, text = it.add(only, "gist", "alpha", {})        # no board command is configured or needed
        self.assertEqual((ok, text), (False, "ALERT not sent: no alert group is configured"))
        self.assertIn("no alert group", it.alert("x", {}))
        it._alerts[:] = [__import__("time").time()] * it.ALERTS_PER_HOUR
        self.assertIn("already went out", it.alert("x", {"alert_group": "g"}))
        it._alerts[:] = []


if __name__ == "__main__":
    unittest.main()
