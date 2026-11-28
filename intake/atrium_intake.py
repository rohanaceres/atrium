#!/usr/bin/python3
"""Intake API: outside agents hand the assistant a prompt and read back what happened.

A request is one prompt ("review documentation xyz"). It is queued, given to
The assistant one at a time, and the assistant's reply is stored as the result.

  POST   /v1/requests          {"prompt": "...", "ref": "optional client id"}
  GET    /v1/requests          ?status=queued|running|done|failed|cancelled&limit=50
  GET    /v1/requests/<id>
  PATCH  /v1/requests/<id>     {"prompt": "..."} or {"status": "cancelled"}  (queued only)
  DELETE /v1/requests/<id>
  PUT    /v1/events            {"from": ..., "to": ..., "events": [...]}  (calendar page only)
  GET    /v1/events            ?from=...&to=...
  GET    /v1/items             ?since=<cursor>&limit=200   (what changed on the board; once a minute)
  GET    /health               (no key needed)

Every /v1 call needs "Authorization: Bearer <key>". A key belongs to one
client, and a client sees only its own requests.

Commands:
  atrium-intake serve
  atrium-intake key add NAME | key list | key revoke NAME
  atrium-intake list [--status S]

Standard library only (Python 3.9+).
"""
import argparse
import datetime as dt
import hashlib
import http.server
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import capture  # noqa: E402
import events  # noqa: E402
import feed  # noqa: E402
import items  # noqa: E402

HOME = os.path.expanduser(os.environ.get("ATRIUM_INTAKE_HOME", "~/.atrium/intake"))
DB_PATH = os.path.join(HOME, "intake.db")
LISTEN = ("127.0.0.1", int(os.environ.get("ATRIUM_INTAKE_PORT", "3461")))

MAX_PROMPT = 2000          # characters; intake carries gists, not documents
MAX_REF = 120
MAX_BODY = 16 * 1024       # bytes
MAX_EVENTS_BODY = 128 * 1024   # a window of calendar events is one call
MAX_QUEUED = 20            # waiting requests per client
RATE_PER_MINUTE = 120      # calls per client
AUTH_FAILS = 20            # bad keys per address per 5 minutes before 429
RUN_LIMIT = 1800           # seconds one request may take
STATUSES = ("queued", "running", "done", "failed", "cancelled")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
ID_RE = re.compile(r"\b[A-Z]{2,5}-\d+\b")

SCHEMA = """
CREATE TABLE IF NOT EXISTS keys (
  name TEXT PRIMARY KEY, hash TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL, last_used_at TEXT, revoked_at TEXT);
CREATE TABLE IF NOT EXISTS requests (
  id TEXT PRIMARY KEY, client TEXT NOT NULL, ref TEXT, prompt TEXT NOT NULL,
  status TEXT NOT NULL, result TEXT, error TEXT, commitments TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, started_at TEXT, finished_at TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS requests_ref ON requests(client, ref) WHERE ref IS NOT NULL;
CREATE INDEX IF NOT EXISTS requests_status ON requests(status, created_at);
"""

_DB_LOCK = threading.Lock()


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def db():
    os.makedirs(HOME, mode=0o700, exist_ok=True)
    new = not os.path.exists(DB_PATH)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    if new:
        os.chmod(DB_PATH, 0o600)
    conn.executescript(SCHEMA + events.SCHEMA + feed.SCHEMA)
    if "zones" not in [c[1] for c in conn.execute("PRAGMA table_info(keys)")]:
        conn.execute("ALTER TABLE keys ADD COLUMN zones TEXT")  # NULL: not limited
    if "item" not in [c[1] for c in conn.execute("PRAGMA table_info(requests)")]:
        conn.execute("ALTER TABLE requests ADD COLUMN item TEXT")  # structured fields, as JSON
    return conn


def query(sql, args=(), one=False, write=False):
    with _DB_LOCK:
        conn = db()
        try:
            cur = conn.execute(sql, args)
            if write:
                conn.commit()
                return cur.rowcount
            rows = cur.fetchall()
            return (rows[0] if rows else None) if one else rows
        finally:
            conn.close()


def log(msg):
    """Operational log. Never write prompts or results here."""
    os.makedirs(HOME, mode=0o700, exist_ok=True)
    with open(os.path.join(HOME, "intake.log"), "a") as fh:
        fh.write("%s %s\n" % (now(), msg))


# ---------- keys ----------

def key_hash(key):
    return hashlib.sha256(key.encode()).hexdigest()


def clean_zones(text):
    """"work,career" -> "career,work". None or "all" -> None (not limited)."""
    if text is None or text.strip().lower() in ("", "all"):
        return None
    zones = sorted({z.strip().lower() for z in text.split(",") if z.strip()})
    bad = [z for z in zones if z not in capture.ZONES]
    if bad or not zones:
        sys.exit("ERROR: zones are: %s (or all)" % ", ".join(capture.ZONES))
    return ",".join(zones)


def key_zones(name, zones):
    done = query("UPDATE keys SET zones = ? WHERE name = ?", (clean_zones(zones), name), write=True)
    log("key zones set name=%s zones=%s found=%d" % (name, clean_zones(zones) or "all", done))
    return done


def zones_for(client):
    row = query("SELECT zones FROM keys WHERE name = ?", (client,), one=True)
    return row["zones"].split(",") if row and row["zones"] else None


def key_add(name, zones=None):
    zones = clean_zones(zones)
    if not NAME_RE.match(name):
        sys.exit("ERROR: name must be 2-40 characters: a-z, 0-9, hyphen")
    if query("SELECT 1 FROM keys WHERE name = ?", (name,), one=True):
        sys.exit("ERROR: a key named %s exists; revoke it first" % name)
    key = "atr_" + secrets.token_urlsafe(32)
    query("INSERT INTO keys (name, hash, created_at, zones) VALUES (?, ?, ?, ?)",
          (name, key_hash(key), now(), zones), write=True)
    log("key added name=%s zones=%s" % (name, zones or "all"))
    return key


def key_revoke(name):
    done = query("DELETE FROM keys WHERE name = ?", (name,), write=True)
    log("key revoked name=%s found=%d" % (name, done))
    return done


def client_for(key):
    row = query("SELECT name FROM keys WHERE hash = ?", (key_hash(key),), one=True)
    if not row:
        return None
    query("UPDATE keys SET last_used_at = ? WHERE name = ?", (now(), row["name"]), write=True)
    return row["name"]


# ---------- requests ----------

def public(row):
    out = {k: row[k] for k in ("id", "ref", "prompt", "status", "result", "error",
                                "created_at", "updated_at", "started_at", "finished_at")}
    out["commitments"] = json.loads(row["commitments"] or "[]")
    out["item"] = json.loads(row["item"]) if row["item"] else None
    return out


def get_request(client, rid):
    return query("SELECT * FROM requests WHERE id = ? AND client = ?", (rid, client), one=True)


class Problem(Exception):
    def __init__(self, status, code, message, extra=None, retry_after=None):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.extra, self.retry_after = extra, retry_after


# ---------- the change feed ----------

def refresh_feed(force=False):
    """Bring the board snapshot up to date (reused for FEED_FRESH seconds unless forced, and
    never after a write through this API). Raises RuntimeError when the board cannot be read."""
    with _FEED_LOCK:
        with _DB_LOCK:
            conn = db()
            try:
                row = conn.execute("SELECT value FROM feed_meta WHERE key = 'refreshed_at'").fetchone()
                current = feed.snapshot_current(conn)
                writes_before = feed.writes(conn)
            finally:
                conn.close()
        last = feed.parse(row[0]) if row else None
        if not force and current and last and (feed.now() - last).total_seconds() < FEED_FRESH:
            return 0
        exported = feed.export(run_config())
        with _DB_LOCK:
            conn = db()
            try:
                changed = feed.refresh(conn, exported)
                feed.mark_snapshot(conn, writes_before)
                return changed
            finally:
                conn.close()


def read_feed(client, params):
    """GET /v1/items: the board's items in the client's zones, from a cursor."""
    last = FEED_CALLS.get(client, 0)
    wait = FEED_EVERY - (time.time() - last)
    if wait > 0:
        raise Problem(429, "too_often", "the feed can be read once a minute", retry_after=int(wait) + 1)
    try:
        limit = int((params.get("limit") or ["200"])[0])
    except ValueError:
        raise Problem(422, "invalid_limit", "limit must be a number")
    since = (params.get("since") or [None])[0]
    try:
        refresh_feed()
    except RuntimeError as err:
        log("feed refresh failed: %s" % err)
        raise Problem(503, "board_unavailable", "the board could not be read; try again later")
    zones = list(zones_for(client) or items.ZONES)
    with _DB_LOCK:
        conn = db()
        try:
            out = feed.read(conn, client, zones, since, limit)
        except feed.Bad as err:
            raise Problem(422, "invalid_cursor" if "cursor" in str(err) else "invalid_limit", str(err))
        finally:
            conn.close()
    FEED_CALLS[client] = time.time()
    log("feed read client=%s items=%d" % (client, len(out["items"])))
    return 200, out


def clean_prompt(value):
    if not isinstance(value, str) or not value.strip():
        raise Problem(422, "invalid_prompt", "prompt must be a non-empty string")
    value = value.strip()
    if len(value) > MAX_PROMPT:
        raise Problem(422, "prompt_too_long",
                      "prompt is %d characters; the limit is %d. Send a short gist, "
                      "not the document." % (len(value), MAX_PROMPT))
    return value


def create_request(client, body):
    prompt = clean_prompt(body.get("prompt"))
    ref = body.get("ref")
    if ref is not None:
        if not isinstance(ref, str) or not ref.strip() or len(ref) > MAX_REF:
            raise Problem(422, "invalid_ref", "ref must be a string of at most %d characters" % MAX_REF)
        ref = ref.strip()
        seen = query("SELECT * FROM requests WHERE client = ? AND ref = ?", (client, ref), one=True)
        if seen:  # same ref again: return what already exists instead of a duplicate
            return 200, public(seen)
    item = None
    if body.get("item") is not None:
        try:
            item = json.dumps(items.clean_item(body["item"], zones_for(client)), ensure_ascii=False)
        except items.Bad as err:
            raise Problem(422, "invalid_item", str(err))
    waiting = query("SELECT COUNT(*) AS n FROM requests WHERE client = ? AND status = 'queued'",
                    (client,), one=True)["n"]
    if waiting >= MAX_QUEUED:
        raise Problem(429, "queue_full", "%d requests are already waiting" % waiting)
    rid, stamp = uuid.uuid4().hex[:16], now()
    query("INSERT INTO requests (id, client, ref, prompt, status, created_at, updated_at, item) "
          "VALUES (?, ?, ?, ?, 'queued', ?, ?, ?)", (rid, client, ref, prompt, stamp, stamp, item), write=True)
    log("request created id=%s client=%s" % (rid, client))
    WAKE.set()
    return 201, public(get_request(client, rid))


def list_requests(client, params):
    status = params.get("status", [None])[0]
    if status and status not in STATUSES:
        raise Problem(422, "invalid_status", "status must be one of: " + ", ".join(STATUSES))
    try:
        limit = max(1, min(100, int(params.get("limit", ["50"])[0])))
    except ValueError:
        raise Problem(422, "invalid_limit", "limit must be a number")
    sql, args = "SELECT * FROM requests WHERE client = ?", [client]
    if status:
        sql, args = sql + " AND status = ?", args + [status]
    rows = query(sql + " ORDER BY created_at DESC, rowid DESC LIMIT ?", args + [limit])
    return 200, {"requests": [public(r) for r in rows]}


def update_request(client, rid, body):
    row = get_request(client, rid)
    if not row:
        raise Problem(404, "not_found", "no request with that id")
    if row["status"] == "done" and not set(body) & {"prompt", "status"}:
        return change_done(client, row, body)
    unknown = set(body) - {"prompt", "status"}
    if unknown or not body:
        raise Problem(422, "invalid_fields", "send prompt and/or status; nothing else")
    if "status" in body and body["status"] != "cancelled":
        raise Problem(422, "invalid_status", 'status can only be set to "cancelled"')
    prompt = clean_prompt(body["prompt"]) if "prompt" in body else row["prompt"]
    status = body.get("status", "queued")
    stamp = now()
    # The WHERE clause makes this safe against the worker picking the request up meanwhile.
    changed = query("UPDATE requests SET prompt = ?, status = ?, updated_at = ?, finished_at = ? "
                    "WHERE id = ? AND client = ? AND status = 'queued'",
                    (prompt, status, stamp, stamp if status == "cancelled" else None, rid, client),
                    write=True)
    if not changed:
        raise Problem(409, "not_queued", "only a queued request can be changed; this one is %s"
                      % get_request(client, rid)["status"])
    return 200, public(get_request(client, rid))


def change_done(client, row, body):
    """Escalate or resolve the commitment a finished request created."""
    try:
        fields = items.clean_change(body)
    except items.Bad as err:
        raise Problem(422, "invalid_fields", str(err))
    ids = json.loads(row["commitments"] or "[]")
    if len(ids) != 1:
        raise Problem(409, "no_single_commitment", "this request did not create exactly one commitment")
    by = fields.pop("by", None)
    ident = ids[0]
    try:
        refresh_feed(force=True)
    except RuntimeError as err:
        raise Problem(503, "board_unavailable", str(err))
    with _DB_LOCK:
        conn = db()
        try:
            board = feed.item_for(conn, ids[0])
            if board is not None:
                links = feed.links_for(conn, client)
                shown = feed.view(board, [board["zone"]], links)
                if board["status"] == "deleted":
                    raise Problem(409, "item_gone", "the item is no longer on the board")
                ident = board["ident"]
                closed = board["status"] != "open"
                if by != "owner" and feed.owner_since_last_write(conn, board, client, row["finished_at"]):
                    if fields.get("resolved") and closed:
                        return 200, dict(public(row), item=shown)          # already closed by the owner
                    raise Problem(409, "owner_changed", "the owner changed this item on the board after your "
                                  "last change", extra={"item": shown})
                if closed and fields.get("resolved"):
                    return 200, dict(public(row), item=shown)
                if closed:
                    raise Problem(409, "item_closed", "the item is closed on the board", extra={"item": shown})
        finally:
            conn.close()
    ok, text = items.change(ident, fields, row["prompt"], run_config())
    if not ok:
        raise Problem(409, "change_failed", text[:300])
    stamp = now()
    query("UPDATE requests SET result = ?, updated_at = ? WHERE id = ?",
          ((row["result"] or "") + "\n" + text, stamp, row["id"]), write=True)
    with _DB_LOCK:
        conn = db()
        try:
            feed.record_write(conn, ids[0], client, "resolve" if fields.get("resolved") else "change", by)
        finally:
            conn.close()
    log("request changed id=%s fields=%s" % (row["id"], ",".join(sorted(fields))))
    return 200, public(get_request(client, row["id"]))


def delete_request(client, rid):
    if not get_request(client, rid):
        raise Problem(404, "not_found", "no request with that id")
    gone = query("DELETE FROM requests WHERE id = ? AND client = ? AND status != 'running'",
                 (rid, client), write=True)
    if not gone:
        raise Problem(409, "running", "a running request cannot be deleted; try again when it ends")
    log("request deleted id=%s client=%s" % (rid, client))
    return 204, None


# ---------- calendar events pushed by a client ----------

def sync_events(client, body):
    try:
        data = events.clean_sync(body, zones_for(client))
    except events.Bad as err:
        raise Problem(422, "invalid_events", str(err))
    with _DB_LOCK:
        conn = db()
        try:
            with conn:      # one transaction: the window is replaced or left as it was
                kept, removed = events.sync(conn, client, data, now())
        finally:
            conn.close()
    log("events synced client=%s kept=%d removed=%d" % (client, kept, removed))
    return 200, {"events": kept, "removed": removed}


def list_events(client, params):
    try:
        low = events.moment(params.get("from", [""])[0], "from")
        high = events.moment(params.get("to", [""])[0], "to")
    except events.Bad as err:
        raise Problem(422, "invalid_window", str(err))
    with _DB_LOCK:
        conn = db()
        try:
            rows = events.between(conn, events._utc(low), events._utc(high), client)
        finally:
            conn.close()
    return 200, {"events": [events.public(r) for r in rows]}


# ---------- worker: one request at a time, handed to the assistant ----------

WAKE = threading.Event()


def run_config():
    try:
        with open(os.path.join(HOME, "config.json")) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def ask_assistant(prompt):
    """Returns (ok, text). The prompt goes to the assistant in a session of its own, per day."""
    if os.environ.get("ATRIUM_INTAKE_RUNNER") == "echo":  # tests
        return True, "echo: " + prompt
    cfg = run_config()
    session = "atrium-intake-" + dt.date.today().strftime("%Y%m%d")
    cmd = [cfg.get("openclaw", "openclaw"), "agent", "--agent", cfg.get("agent", "main"),
           "--session-id", session, "--message", prompt, "--json"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=RUN_LIMIT, cwd="/tmp",
                             stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, "The assistant did not answer within %d minutes" % (RUN_LIMIT // 60)
    except OSError as err:
        return False, "could not start the assistant: %s" % err
    try:
        data = json.loads(res.stdout[res.stdout.index("{"):])
    except ValueError:
        return False, "The assistant returned no readable answer (exit %d)" % res.returncode
    texts = [p.get("text") for p in (data.get("result") or {}).get("payloads") or [] if p.get("text")]
    if data.get("status") != "ok" or not texts:
        return False, "The assistant ended with status %s and no reply" % data.get("status")
    return True, "\n".join(texts)


def handle(row):
    """Plain captures go through the small-model fast path when one is configured.
    A key limited to zones can do nothing else; a key without a limit falls back
    to the assistant for everything the fast path declines."""
    cfg = run_config()
    if row["item"]:  # the caller did the judging: no model, straight to the command
        ok, text = items.add(json.loads(row["item"]), row["prompt"], row["client"], cfg)
        return ok, text, "direct"
    zones = zones_for(row["client"])
    fast = bool(cfg.get("capture_model") and cfg.get("commit"))
    if os.environ.get("ATRIUM_INTAKE_RUNNER") == "echo" and not zones:
        fast = False
    if fast:
        try:
            return True, capture.capture(row["prompt"], row["client"], cfg, zones), "capture"
        except capture.Unfit as why:
            log("fast path declined id=%s: %s" % (row["id"], why))
    if zones:
        return False, ("this key can only add one new commitment per request, in: %s"
                       % ", ".join(zones)), "capture"
    ok, text = ask_assistant(row["prompt"])
    return ok, text, "assistant"


def work_once():
    row = query("SELECT * FROM requests WHERE status = 'queued' ORDER BY created_at, rowid LIMIT 1",
                one=True)
    if not row:
        return False
    stamp = now()
    claimed = query("UPDATE requests SET status = 'running', started_at = ?, updated_at = ? "
                    "WHERE id = ? AND status = 'queued'", (stamp, stamp, row["id"]), write=True)
    if not claimed:
        return True
    log("request started id=%s" % row["id"])
    ok, text, route = handle(row)
    stamp = now()
    if ok:
        ids = sorted(set(ID_RE.findall(text)), key=text.index)
        query("UPDATE requests SET status = 'done', result = ?, commitments = ?, updated_at = ?, "
              "finished_at = ? WHERE id = ?", (text, json.dumps(ids), stamp, stamp, row["id"]), write=True)
        if route == "direct" and len(ids) == 1:
            with _DB_LOCK:
                conn = db()
                try:
                    feed.record_write(conn, ids[0], row["client"], "create")
                finally:
                    conn.close()
    else:
        query("UPDATE requests SET status = 'failed', error = ?, updated_at = ?, finished_at = ? "
              "WHERE id = ?", (text, stamp, stamp, row["id"]), write=True)
    log("request finished id=%s status=%s route=%s" % (row["id"], "done" if ok else "failed", route))
    return True


def worker():
    # A request that was running when the service stopped may or may not have
    # reached the assistant. Running it again could capture it twice, so it fails instead.
    stamp = now()
    query("UPDATE requests SET status = 'failed', error = ?, updated_at = ?, finished_at = ? "
          "WHERE status = 'running'", ("interrupted by a service restart; send it again if needed",
                                       stamp, stamp), write=True)
    while True:
        try:
            if not work_once():
                WAKE.wait(15)
                WAKE.clear()
        except Exception as err:  # keep the worker alive
            log("worker error %s" % type(err).__name__)
            time.sleep(5)


# ---------- HTTP ----------

class Limiter:
    def __init__(self, limit, window):
        self.limit, self.window, self.hits, self.lock = limit, window, {}, threading.Lock()

    def over(self, key, count=True):
        cutoff = time.time() - self.window
        with self.lock:
            hits = [t for t in self.hits.get(key, []) if t > cutoff]
            if count:
                hits.append(time.time())
            self.hits[key] = hits
            return len(hits) > self.limit


CALLS = Limiter(RATE_PER_MINUTE, 60)
BAD_KEYS = Limiter(AUTH_FAILS, 300)
PATH_RE = re.compile(r"^/v1/requests(?:/([0-9a-f]{16}))?/?$")
FEED_EVERY = 60            # seconds between feed reads per client
FEED_FRESH = 30            # seconds a board export is reused
FEED_CALLS = {}
_FEED_LOCK = threading.Lock()


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "atrium-intake"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30  # drop idle or stalled connections

    def reply(self, status, body=None):
        data = b"" if body is None else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if getattr(self, "retry_after", None):
            self.send_header("Retry-After", str(self.retry_after))
            self.retry_after = None
        self.end_headers()
        self.wfile.write(data)

    def fail(self, status, code, message, extra=None):
        self.reply(status, dict({"error": {"code": code, "message": message}}, **(extra or {})))

    def caller(self):
        return self.headers.get("CF-Connecting-IP") or self.client_address[0]

    def client(self):
        if BAD_KEYS.over(self.caller(), count=False):
            raise Problem(429, "too_many_bad_keys", "too many failed attempts; wait five minutes")
        auth = self.headers.get("Authorization", "")
        name = client_for(auth[7:].strip()) if auth.startswith("Bearer ") else None
        if not name:
            BAD_KEYS.over(self.caller())
            raise Problem(401, "unauthorized", "send a valid key as: Authorization: Bearer <key>")
        if CALLS.over(name):
            raise Problem(429, "rate_limited", "more than %d calls a minute" % RATE_PER_MINUTE)
        return name

    def body(self, limit=MAX_BODY):
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = -1
        if size < 0 or size > limit:
            self.close_connection = True
            raise Problem(413, "body_too_large", "the body limit is %d bytes" % limit)
        try:
            data = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            raise Problem(400, "invalid_json", "the body must be JSON")
        if not isinstance(data, dict):
            raise Problem(400, "invalid_json", "the body must be a JSON object")
        return data

    def handle_api(self, method):
        url = urllib.parse.urlsplit(self.path)
        try:
            if url.path == "/health" and method == "GET":
                return self.reply(200, {"ok": True})
            if url.path.rstrip("/") == "/v1/events":
                client = self.client()
                if method == "PUT":
                    status, out = sync_events(client, self.body(MAX_EVENTS_BODY))
                elif method == "GET":
                    status, out = list_events(client, urllib.parse.parse_qs(url.query))
                else:
                    raise Problem(405, "method_not_allowed", "use PUT to send a window, GET to read one")
                return self.reply(status, out)
            if url.path.rstrip("/") == "/v1/items":
                client = self.client()
                if method != "GET":
                    raise Problem(405, "method_not_allowed", "use GET")
                return self.reply(*read_feed(client, urllib.parse.parse_qs(url.query)))
            match = PATH_RE.match(url.path)
            if not match:
                raise Problem(404, "not_found", "unknown path")
            client, rid = self.client(), match.group(1)
            if rid is None and method == "POST":
                status, out = create_request(client, self.body())
            elif rid is None and method == "GET":
                status, out = list_requests(client, urllib.parse.parse_qs(url.query))
            elif rid and method == "GET":
                row = get_request(client, rid)
                if not row:
                    raise Problem(404, "not_found", "no request with that id")
                status, out = 200, public(row)
            elif rid and method == "PATCH":
                status, out = update_request(client, rid, self.body())
            elif rid and method == "DELETE":
                status, out = delete_request(client, rid)
            else:
                raise Problem(405, "method_not_allowed", "that method is not supported here")
            self.reply(status, out)
        except Problem as err:
            if err.status == 429 and err.retry_after:
                self.retry_after = err.retry_after
            self.fail(err.status, err.code, err.message, err.extra)
        except Exception as err:
            log("handler error %s" % type(err).__name__)
            self.fail(500, "server_error", "the request could not be handled")

    def do_GET(self):
        self.handle_api("GET")

    def do_POST(self):
        self.handle_api("POST")

    def do_PATCH(self):
        self.handle_api("PATCH")

    def do_DELETE(self):
        self.handle_api("DELETE")

    def do_PUT(self):
        self.handle_api("PUT")

    def log_message(self, *args):
        pass


def serve():
    db().close()
    threading.Thread(target=worker, daemon=True).start()
    server = http.server.ThreadingHTTPServer(LISTEN, Handler)
    log("serving on %s:%d" % LISTEN)
    server.serve_forever()


def main():
    p = argparse.ArgumentParser(prog="atrium-intake", description="Intake API for the Atrium")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    k = sub.add_parser("key").add_subparsers(dest="key_cmd", required=True)
    ka = k.add_parser("add")
    ka.add_argument("name")
    ka.add_argument("--zones", help="limit the key to adding commitments in these zones, "
                                    "e.g. work or work,career (default: no limit)")
    kz = k.add_parser("zones")
    kz.add_argument("name")
    kz.add_argument("zones", help="work | work,career | ... | all")
    k.add_parser("list")
    k.add_parser("revoke").add_argument("name")
    ls = sub.add_parser("list")
    ls.add_argument("--status", choices=STATUSES)
    args = p.parse_args()
    if args.cmd == "serve":
        serve()
    elif args.cmd == "key" and args.key_cmd == "add":
        print("Key for %s (shown once; it is not stored):" % args.name)
        print(key_add(args.name, args.zones))
    elif args.cmd == "key" and args.key_cmd == "list":
        for r in query("SELECT name, zones, created_at, last_used_at FROM keys ORDER BY name"):
            print("%s · zones %s · created %s · last used %s"
                  % (r["name"], r["zones"] or "all (and the assistant)", r["created_at"], r["last_used_at"] or "never"))
    elif args.cmd == "key" and args.key_cmd == "zones":
        print("zones set" if key_zones(args.name, args.zones) else "no key named %s" % args.name)
    elif args.cmd == "key":
        print("revoked" if key_revoke(args.name) else "no key named %s" % args.name)
    else:
        sql, a = "SELECT * FROM requests", []
        if args.status:
            sql, a = sql + " WHERE status = ?", [args.status]
        for r in query(sql + " ORDER BY created_at DESC LIMIT 50", a):
            print("%s · %s · %s · %s · %s" % (r["id"], r["client"], r["status"], r["created_at"],
                                              r["prompt"][:60].replace("\n", " ")))


if __name__ == "__main__":
    main()
