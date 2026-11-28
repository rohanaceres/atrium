#!/usr/bin/env python3
"""Calendar page: one read-only view of several calendars and the board.

Sources, merged per request:
  feeds   iCalendar addresses, one per file in ~/.atrium/agenda/feeds/<name>.url
          (for Google: "Secret address in iCal format"). Fetched every 5 minutes.
  work    events a client pushed to the intake API (PUT /v1/events), read from
          the intake database, read-only.
  board   open commitments with a due date, except those marked P3 or P4.

  GET /calendar/               the page
  GET /calendar/events.json    ?from=YYYY-MM-DD&days=14
  GET /health

No login of its own: it listens on 127.0.0.1 and must only be published behind
Cloudflare Access. It never writes to a calendar or to the board.

Feeds need the `icalendar` and `recurring-ical-events` packages (repeating
events are not something to re-implement); without them the page still shows
work events and the board, and says the feeds could not be read.
"""
import datetime as dt
import glob
import http.server
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "identity"))
import atrium_identity as ident  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "gateway"))
import vk  # noqa: E402

HOME = os.path.expanduser(os.environ.get("ATRIUM_AGENDA_HOME", "~/.atrium/agenda"))
SITE = os.environ.get("ATRIUM_AGENDA_SITE", os.path.join(HERE, "..", "web", "agenda"))
INTAKE_DB = os.path.expanduser(os.environ.get("ATRIUM_INTAKE_DB", "~/.atrium/intake/intake.db"))
LISTEN = ("127.0.0.1", int(os.environ.get("ATRIUM_AGENDA_PORT", "3464")))

REFRESH = 300              # seconds between fetches of a feed
STALE = 3600               # a feed not read for this long is reported
MAX_FEED = 8 * 1024 * 1024
MAX_DAYS = 62
MAX_TITLE = 140
BOARD_CACHE = 60
HIDE_PRIORITY = (1, 2)     # the board's values for P4 and P3: explicitly not urgent
P_LABEL = {4: 1, 3: 2}
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,29}$")
STATIC = {"/calendar/": ("index.html", "text/html; charset=utf-8"),
          "/calendar/app.js": ("app.js", "text/javascript; charset=utf-8")}


def local(value):
    """A datetime in the server's time zone; a time without a zone is taken as local."""
    return value.astimezone() if value.tzinfo else value.replace(tzinfo=None).astimezone()


def iso(value):
    return value.isoformat(timespec="seconds")


def log(msg):
    """Operational log. Never write addresses of feeds or titles here."""
    os.makedirs(HOME, mode=0o700, exist_ok=True)
    with open(os.path.join(HOME, "agenda.log"), "a") as fh:
        fh.write("%s %s\n" % (iso(dt.datetime.now().astimezone()), msg))


# ---------- feeds ----------

class Feed:
    def __init__(self, name, path):
        self.name, self.path = name, path
        self.calendar, self.read_at, self.error = None, None, "not read yet"

    def refresh(self):
        try:
            import icalendar
        except ImportError:
            self.error = "the icalendar package is not installed"
            return
        try:
            with open(self.path) as fh:
                url = fh.read().strip()
            if not url.startswith("https://"):
                raise ValueError("the address must start with https://")
            req = urllib.request.Request(url, headers={"User-Agent": "calendar-reader"})
            with urllib.request.urlopen(req, timeout=30) as res:
                raw = res.read(MAX_FEED + 1)
            if len(raw) > MAX_FEED:
                raise ValueError("the feed is larger than %d MB" % (MAX_FEED // 2 ** 20))
            self.calendar = icalendar.Calendar.from_ical(raw)
            self.read_at, self.error = time.time(), None
        except Exception as err:      # keep the last good copy; say what kind of failure it was
            self.error = type(err).__name__ if not isinstance(err, ValueError) else str(err)[:120]
            log("feed %s not read: %s" % (self.name, type(err).__name__))

    def status(self):
        stale = self.read_at is not None and time.time() - self.read_at > STALE
        return {"name": self.name, "kind": "calendar", "ok": self.error is None and not stale,
                "read_at": iso(dt.datetime.fromtimestamp(self.read_at).astimezone()) if self.read_at else None,
                "problem": self.error or ("not refreshed for over an hour" if stale else None)}

    def events(self, low, high):
        if self.calendar is None:
            return []
        import recurring_ical_events
        out = []
        for item in recurring_ical_events.of(self.calendar).between(low, high):
            if str(item.get("STATUS", "")).upper() == "CANCELLED" or "DTSTART" not in item:
                continue
            start = item["DTSTART"].dt
            end = item["DTEND"].dt if "DTEND" in item else None
            title = " ".join(str(item.get("SUMMARY", "")).split())[:MAX_TITLE] or "(no title)"
            if isinstance(start, dt.datetime):
                start = local(start)
                end = local(end) if isinstance(end, dt.datetime) else start
                out.append({"source": self.name, "kind": "calendar", "title": title, "all_day": False,
                            "start": iso(start), "end": iso(max(end, start))})
            else:
                last = end if isinstance(end, dt.date) and end > start else start + dt.timedelta(days=1)
                out.append({"source": self.name, "kind": "calendar", "title": title, "all_day": True,
                            "start": start.isoformat(), "end": last.isoformat()})
        return out


FEEDS = {}
_FEEDS_LOCK = threading.Lock()


def feeds_dir(person):
    """Each person's calendar addresses: the owner's in feeds/, others' in feeds-<id>/."""
    own = ident.path_of(person, "feeds_dir")
    if own:
        return own
    if (person or {}).get("role") == "owner":
        return os.path.join(HOME, "feeds")
    return os.path.join(HOME, "feeds-%s" % (person or {}).get("id", "nobody"))


def scan_feeds():
    """One feed per <name>.url file in each person's folder; a file added later is picked up
    on the next round. FEEDS is keyed by the file's path."""
    found = {}
    folders = {feeds_dir(p) for p in ident.registry().get("people") or []} or {os.path.join(HOME, "feeds")}
    for folder in sorted(folders):
        for path in sorted(glob.glob(os.path.join(folder, "*.url"))):
            name = os.path.basename(path)[:-4]
            if NAME_RE.match(name):
                found[path] = name
    with _FEEDS_LOCK:
        for path in list(FEEDS):
            if path not in found:
                del FEEDS[path]
        for path, name in found.items():
            if path not in FEEDS:
                FEEDS[path] = Feed(name, path)
        return list(FEEDS.values())


def refresh_forever():
    while True:
        for feed in scan_feeds():
            feed.refresh()
        time.sleep(REFRESH)


# ---------- work events pushed through the intake API ----------

def pushed(low, high, clients):
    """Events pushed by the given intake clients (a person's own devices) only."""
    if not clients or not os.path.exists(INTAKE_DB):
        return []
    utc = lambda v: v.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    conn = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(INTAKE_DB), uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'events'").fetchone():
            return []      # an intake service from before events existed
        marks = ",".join("?" * len(clients))
        rows = conn.execute("SELECT * FROM events WHERE start_utc < ? AND end_utc >= ? AND client IN (%s) "
                            "ORDER BY start_utc" % marks, [utc(high), utc(low)] + list(clients)).fetchall()
    finally:
        conn.close()
    def when(text, all_day=False):      # timed values in the server's zone, like every other source
        return text if all_day or not text else iso(local(dt.datetime.fromisoformat(text)))
    return [{"source": r["zone"], "kind": "pushed", "title": r["title"], "all_day": bool(r["all_day"]),
             "start": when(r["start"], r["all_day"]), "end": when(r["end"], r["all_day"]),
             "started": when(r["started"]), "ended": when(r["ended"])} for r in rows]


# ---------- the board ----------

_board = {}
_BOARD_LOCK = threading.Lock()


def board_tasks(token_file):
    """Open commitments with a due date in the projects that token can see, cached a minute per token."""
    with _BOARD_LOCK:
        cached = _board.get(token_file)
        if cached and time.time() - cached["at"] < BOARD_CACHE:
            return cached["tasks"]
        with open(token_file) as fh:
            api = vk.Client(fh.read().strip())
        zones = {title: zone for zone, title in vk.ZONES.items()}
        tasks = []
        for proj in api.all_pages("/projects"):
            zone = zones.get(proj.get("title"))
            if not zone:
                continue
            for task in api.all_pages("/projects/%d/tasks" % proj["id"], filter="done = false"):
                due = task.get("due_date") or ""
                if not due or due.startswith("0001-") or task.get("priority") in HIDE_PRIORITY:
                    continue
                when = local(dt.datetime.fromisoformat(due.replace("Z", "+00:00")))
                labels = [str(lab.get("title", "")) for lab in task.get("labels") or []]
                tasks.append({"source": zone, "kind": "board", "title": str(task.get("title", ""))[:MAX_TITLE],
                              "all_day": False, "start": iso(when), "end": iso(when),
                              "id": task.get("identifier"), "task": task.get("id"),
                              "priority": P_LABEL.get(task.get("priority")),
                              "waiting": "waiting" in labels, "_when": when})
        _board[token_file] = {"at": time.time(), "tasks": tasks}
        return tasks


def board(low, high, now, token_file):
    """(due in the window, overdue). Overdue only when the window includes now."""
    due, late = [], []
    if not token_file:
        return due, late
    for task in board_tasks(token_file):
        item = {k: v for k, v in task.items() if k != "_when"}
        if task["_when"] < now and low <= now < high:
            late.append(item)
        elif low <= task["_when"] < high:
            due.append(item)
    return due, late


# ---------- merge ----------

def sort_key(event):
    if event["all_day"]:
        return (event["start"], 0, "")
    return (event["start"][:10], 1, iso(local(dt.datetime.fromisoformat(event["start"]))))


def merged(first_day, days, now=None, person=None):
    """One person's calendar: their feeds, the events their own devices pushed, their board."""
    now = now or dt.datetime.now().astimezone()
    folder = feeds_dir(person) + os.sep
    token = ident.path_of(person, "board_token") or (
        os.path.join(vk.SECRETS, "assistant.token") if (person or {}).get("role") == "owner" else None)
    clients = (person or {}).get("intake_clients") or []
    low = dt.datetime(first_day.year, first_day.month, first_day.day).astimezone()
    high = low + dt.timedelta(days=days)
    events, overdue, sources = [], [], []
    with _FEEDS_LOCK:
        feeds = [feed for path, feed in FEEDS.items() if path.startswith(folder)]
    for feed in feeds:
        status = feed.status()
        try:
            events += feed.events(low, high)
        except Exception as err:
            status.update(ok=False, problem="could not be read (%s)" % type(err).__name__)
            log("feed %s not expanded: %s" % (feed.name, type(err).__name__))
        sources.append(status)
    for name, kind, read in (("work calendar", "pushed", lambda: (pushed(low, high, clients), [])),
                             ("board", "board", lambda: board(low, high, now, token))):
        if kind == "pushed" and not clients:
            continue
        try:
            found, late = read()
            events += found
            overdue += late
            sources.append({"name": name, "kind": kind, "ok": True, "problem": None})
        except Exception as err:
            sources.append({"name": name, "kind": kind, "ok": False,
                            "problem": "could not be read (%s)" % type(err).__name__})
            log("%s not read: %s" % (name, type(err).__name__))
    return {"generated": iso(now), "from": low.date().isoformat(), "days": days, "sources": sources,
            "viewer": (person or {}).get("name"),
            "events": sorted(events, key=sort_key), "overdue": sorted(overdue, key=lambda e: e["start"])}


# ---------- http ----------

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "atrium-agenda"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30

    def send(self, status, data, kind, extra=()):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
                         "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def json(self, status, body):
        self.send(status, json.dumps(body, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        try:
            if url.path == "/health":
                return self.json(200, {"ok": True})
            visitor, allowed = ident.gate(self.headers, "calendar", log=log)
            if not allowed:
                return self.json(403, {"error": "not allowed"})
            person = ident.viewer(visitor)
            if url.path == "/calendar":
                return self.send(301, b"", "text/plain", [("Location", "/calendar/")])
            if url.path in STATIC:
                name, kind = STATIC[url.path]
                with open(os.path.join(SITE, name), "rb") as fh:
                    return self.send(200, fh.read(), kind)
            if url.path == "/calendar/events.json":
                params = urllib.parse.parse_qs(url.query)
                try:
                    first = dt.date.fromisoformat(params["from"][0]) if "from" in params else dt.date.today()
                    days = int(params.get("days", ["14"])[0])
                except ValueError:
                    return self.json(422, {"error": "from is a date like 2026-11-25; days is a number"})
                if not 1 <= days <= MAX_DAYS:
                    return self.json(422, {"error": "days must be from 1 to %d" % MAX_DAYS})
                if not person:
                    return self.json(403, {"error": "you are not in the Atrium's list of people yet"})
                return self.json(200, merged(first, days, person=person))
            self.json(404, {"error": "not found"})
        except Exception as err:
            log("handler error %s" % type(err).__name__)
            self.json(500, {"error": "the request could not be handled"})

    def log_message(self, *args):
        pass


def main():
    os.makedirs(os.path.join(HOME, "feeds"), mode=0o700, exist_ok=True)
    threading.Thread(target=refresh_forever, daemon=True).start()
    server = http.server.ThreadingHTTPServer(LISTEN, Handler)
    log("serving on %s:%d" % LISTEN)
    server.serve_forever()


if __name__ == "__main__":
    main()
