#!/usr/bin/env python3
"""Client for the Atrium intake API. Standard library only; copy this one file.

Setup on the calling machine:
  export ATRIUM_API_URL="https://api.example.dev"
  export ATRIUM_API_KEY="atr_..."        # keep it out of files that get committed

Command line:
  atrium_client.py send "review documentation xyz" [--ref my-id] [--wait]
  atrium_client.py get ID        atrium_client.py list [--status done]
  atrium_client.py edit ID "new prompt"
  atrium_client.py cancel ID     atrium_client.py delete ID

As a module:
  from atrium_client import Atrium
  atrium = Atrium()
  req = atrium.send("review documentation xyz", ref="doc-xyz")
  done = atrium.wait(req["id"])
  print(done["status"], done["result"])

Send short gists only: the prompt limit is 2000 characters.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


class AtriumError(Exception):
    def __init__(self, status, code, message):
        super().__init__("%s (%s): %s" % (status, code, message))
        self.status, self.code, self.message = status, code, message


class Atrium:
    def __init__(self, url=None, key=None, timeout=30):
        self.url = (url or os.environ.get("ATRIUM_API_URL", "")).rstrip("/")
        self.key = key or os.environ.get("ATRIUM_API_KEY", "")
        self.timeout = timeout
        if not self.url or not self.key:
            raise SystemExit("Set ATRIUM_API_URL and ATRIUM_API_KEY")

    def call(self, method, path, body=None):
        req = urllib.request.Request(
            self.url + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": "Bearer " + self.key, "Content-Type": "application/json",
                     "User-Agent": "atrium-client/1"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as res:
                raw = res.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as err:
            with err:
                raw = err.read()
            try:
                problem = json.loads(raw)["error"]
                raise AtriumError(err.code, problem["code"], problem["message"])
            except (ValueError, KeyError, TypeError):
                raise AtriumError(err.code, "http_error", raw[:200].decode("utf-8", "replace"))

    def send(self, prompt, ref=None, item=None):
        """item: {"title", "zone", "due", "priority" 1-4, "tier" 1-5, "nature", "requester",
        "alert", "alert_only", "waiting_on"}. With an item the request is filed as given, with no model in between."""
        body = {"prompt": prompt}
        if ref:
            body["ref"] = ref
        if item:
            body["item"] = item
        return self.call("POST", "/v1/requests", body)

    def get(self, rid):
        return self.call("GET", "/v1/requests/" + rid)

    def list(self, status=None, limit=50):
        query = {"limit": limit}
        if status:
            query["status"] = status
        return self.call("GET", "/v1/requests?" + urllib.parse.urlencode(query))["requests"]

    def edit(self, rid, prompt):
        return self.call("PATCH", "/v1/requests/" + rid, {"prompt": prompt})

    def change(self, rid, due=None, priority=None, alert=False):
        """Escalate the commitment a finished request created."""
        body = {k: v for k, v in (("due", due), ("priority", priority)) if v is not None}
        if alert:
            body["alert"] = True
        return self.call("PATCH", "/v1/requests/" + rid, body)

    def resolve(self, rid):
        """Mark the commitment a finished request created as done."""
        return self.call("PATCH", "/v1/requests/" + rid, {"resolved": True})

    def sync_events(self, start, end, events, zone=None):
        """Replace this client's calendar events between start and end (ISO 8601 with offset).
        events: [{"ref", "title", "start", "end", "all_day", "started", "ended"}]. They only
        show on the calendar page; an event left out of a later call for the same window is removed."""
        body = {"from": start, "to": end, "events": events}
        if zone:
            body["zone"] = zone
        return self.call("PUT", "/v1/events", body)

    def cancel(self, rid):
        return self.call("PATCH", "/v1/requests/" + rid, {"status": "cancelled"})

    def delete(self, rid):
        return self.call("DELETE", "/v1/requests/" + rid)

    def wait(self, rid, every=10, limit=1800):
        """Poll until the request is done, failed or cancelled. The assistant can take minutes."""
        deadline = time.time() + limit
        while True:
            req = self.get(rid)
            if req["status"] in ("done", "failed", "cancelled") or time.time() > deadline:
                return req
            time.sleep(every)


def main():
    p = argparse.ArgumentParser(description="Atrium intake client")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("send")
    s.add_argument("prompt")
    s.add_argument("--ref")
    s.add_argument("--wait", action="store_true")
    s.add_argument("--item", help='JSON object, e.g. \'{"title": "...", "due": "...", "priority": 1}\'')
    for name in ("get", "cancel", "delete"):
        sub.add_parser(name).add_argument("id")
    e = sub.add_parser("edit")
    e.add_argument("id")
    e.add_argument("prompt")
    ls = sub.add_parser("list")
    ls.add_argument("--status")
    ls.add_argument("--limit", type=int, default=50)
    args = p.parse_args()
    atrium = Atrium()
    try:
        if args.cmd == "send":
            out = atrium.send(args.prompt, args.ref, json.loads(args.item) if args.item else None)
            if args.wait:
                out = atrium.wait(out["id"])
        elif args.cmd == "get":
            out = atrium.get(args.id)
        elif args.cmd == "list":
            out = atrium.list(args.status, args.limit)
        elif args.cmd == "edit":
            out = atrium.edit(args.id, args.prompt)
        elif args.cmd == "cancel":
            out = atrium.cancel(args.id)
        else:
            atrium.delete(args.id)
            out = {"deleted": args.id}
    except AtriumError as err:
        sys.exit("ERROR " + str(err))
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
