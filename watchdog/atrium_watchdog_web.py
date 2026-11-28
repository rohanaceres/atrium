#!/usr/bin/python3
"""Two pages about Watchdog, the news watcher. Service on 127.0.0.1:3466, published as the
path /watchdog of the index page's address, so it sits behind Cloudflare Access.

  GET  /watchdog/                 findings, newest first (the page opened every day)
  GET  /watchdog/findings.json    ?before=<id>&limit=50&category=hack
  GET  /watchdog/status/          how Watchdog works: why stories were kept or dropped, source health
  GET  /watchdog/state.json
  GET  /watchdog/dropped.json     ?reason=<code>&before=<id>
  POST /watchdog/send             {"id": 13}   adds "Read <link>" to the board (the assistant's list)
  GET  /watchdog/presence         the small file the agent office may read
  GET  /health

It reads Watchdog's database read-only and never changes it. The only thing it can change
is the board, through the board command, one item per finding. News text is always
sent as JSON strings and put on the page as text.
Standard library only (Python 3.9+).
"""
import datetime as dt
import http.server
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import atrium_watchdog as watchdog  # noqa: E402  (constants and pure helpers only; never watchdog.db())
sys.path.insert(0, os.path.join(HERE, "..", "identity"))
import atrium_identity as ident  # noqa: E402

HOME = watchdog.HOME
SITE = os.path.abspath(os.environ.get("ATRIUM_WATCHDOG_SITE", os.path.join(HERE, "..", "web", "watchdog")))
LISTEN = ("127.0.0.1", int(os.environ.get("ATRIUM_WATCHDOG_WEB_PORT", "3466")))
SENT_FILE = os.path.join(HOME, "sent-to-board.json")
SENDS_PER_HOUR = 20
KEPT = "judged = 1 AND relevant = 1 AND what != '' AND state != 'merged' AND " \
       "(state IN ('digest', 'held', 'alert') OR alerted_at IS NOT NULL)"
STATIC = {
    "/watchdog/": ("index.html", "text/html; charset=utf-8"),
    "/watchdog/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/watchdog/status/": ("status.html", "text/html; charset=utf-8"),
    "/watchdog/status/status.js": ("status.js", "text/javascript; charset=utf-8"),
    "/watchdog/watchdog.css": ("watchdog.css", "text/css; charset=utf-8"),
}
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
REASONS = ["no_category", "below_floor", "not_relevant", "low_after_model", "small_loss", "muted", "no_text"]
_lock = threading.Lock()
_sends = []


def log(text):
    try:
        with open(os.path.join(HOME, "web.log"), "a") as fh:
            fh.write("%s %s\n" % (dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), text))
    except OSError:
        pass


def read_db():
    """A read-only connection for one request. Raises sqlite3.Error when the file is missing or busy."""
    path = os.path.join(HOME, "watchdog.db")
    conn = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(path), uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    return conn


def host_of(link):
    host = urllib.parse.urlsplit(link or "").netloc.lower()
    return host[4:] if host.startswith("www.") else host


def event_json(row):
    at = row["event_at"]
    if not at:
        return None
    return {"at": at, "precision": "time" if len(at) > 10 else "day", "basis": row["event_basis"] or "published"}


def source_links(conn, row):
    """One entry per source of a story, the story's own link first. A source whose items were
    purged keeps its name without a link."""
    out, seen = [], set()
    first = watchdog.safe_link(row["link"])
    names = json.loads(row["sources"] or "[]")
    found = {}
    for item in conn.execute("SELECT source, link FROM items WHERE story = ? ORDER BY seen", (row["id"],)):
        link = watchdog.safe_link(item["link"])
        if link and item["source"] not in found:
            found[item["source"]] = link
    for name in names:
        link = found.get(name)
        if name == (names[0] if names else None) and first:
            link = first if not link or host_of(link) == host_of(first) or name not in found else link
        if name in seen:
            continue
        seen.add(name)
        out.append({"name": name, "host": host_of(link) if link else "", "link": link or ""})
    if first and not any(s["link"] == first for s in out):
        out.insert(0, {"name": names[0] if names else host_of(first), "host": host_of(first), "link": first})
    return out


def sent_ids():
    return set(watchdog.load_json(SENT_FILE, {}).keys())


def parts_of(row, watch, mute):
    try:
        parts = json.loads(row["parts"]) if row["parts"] else None
    except ValueError:
        parts = None
    fresh = parts is None
    if fresh:                                    # stored before parts were kept: computed now
        parts = watchdog.score_parts(row, watch, mute)
    return parts, fresh


def reason_of(row, parts):
    if row["reason"]:
        return row["reason"]
    if row["alerted_at"] or row["state"] == "alert":
        return "alert"
    if row["state"] == "held":
        return "over_cap"
    if row["state"] == "digest":
        return "no_gate" if row["score"] >= watchdog.ALERT_AT else "digest"
    if row["state"] == "new":
        return "waiting_model"
    if parts.get("mute_term"):
        return "muted"
    if not parts.get("base"):
        return "no_category"
    if row["judged"] and not row["relevant"]:
        return "not_relevant"
    return "low_after_model" if row["judged"] else "below_floor"


def finding(conn, row, sent):
    return {"id": row["id"], "ref": "W-%04d" % row["id"], "what": row["what"] or row["title"],
            "category": row["category"] or "news", "severity": row["severity"], "score": row["score"],
            "alert": bool(row["alerted_at"]) or row["state"] == "alert", "sent": bool(row["sent"]),
            "seen": row["first_seen"], "event": event_json(row), "sources": source_links(conn, row),
            "on_board": str(row["id"]) in sent}


def findings(params):
    try:
        limit = max(1, min(200, int((params.get("limit") or ["50"])[0])))
        before = int((params.get("before") or ["0"])[0])
    except ValueError:
        raise Bad("before and limit must be numbers")
    category = (params.get("category") or [""])[0]
    if category and category not in watchdog.CATEGORIES:
        raise Bad("unknown category")
    sql, args = "SELECT * FROM stories WHERE " + KEPT, []
    if before > 0:
        sql, args = sql + " AND id < ?", args + [before]
    if category:
        sql, args = sql + " AND category = ?", args + [category]
    conn = read_db()
    try:
        rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", args + [limit + 1]).fetchall()
        sent = sent_ids()
        page = [finding(conn, row, sent) for row in rows[:limit]]
        kinds = [r[0] for r in conn.execute("SELECT DISTINCT category FROM stories WHERE " + KEPT) if r[0]]
    finally:
        conn.close()
    cfg = watchdog.config()
    return {"generated": watchdog.now().isoformat(timespec="seconds"), "mode": cfg["mode"], "findings": page,
            "categories": sorted(kinds), "next_before": page[-1]["id"] if len(rows) > limit and page else None}


def story_card(conn, row, watch, mute, sent):
    parts, fresh = parts_of(row, watch, mute)
    card = finding(conn, row, sent)
    card.update({"title": row["title"], "why": row["why"] or "", "state": row["state"],
                 "reason": reason_of(row, parts), "confidence": row["confidence"], "recomputed": fresh,
                 "parts": {k: parts.get(k) for k in ("base", "primary", "sources", "size", "watch", "severity",
                                                     "cap", "total", "gate", "n_sources", "watch_term")}})
    return card


def state():
    cfg, stamp = watchdog.config(), watchdog.now()
    watch, mute = watchdog.watchlist()
    day_start = stamp.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    day_ago = (stamp - dt.timedelta(days=1)).isoformat()
    hour_ago = (stamp - dt.timedelta(hours=1)).isoformat()
    recent = (stamp - dt.timedelta(hours=72)).isoformat()
    week = (stamp - dt.timedelta(days=7)).isoformat()
    problems = []
    conn = read_db()
    try:
        last = conn.execute("SELECT * FROM cycles ORDER BY at DESC LIMIT 1").fetchone()
        today = conn.execute("SELECT COUNT(*), COALESCE(SUM(new_items), 0), COALESCE(SUM(model_calls), 0) "
                             "FROM cycles WHERE at >= ?", (day_start,)).fetchone()
        sent = sent_ids()
        rows = conn.execute("SELECT * FROM stories WHERE first_seen > ? AND state != 'merged' ORDER BY score DESC, id DESC",
                            (recent,)).fetchall()
        alerts = [story_card(conn, r, watch, mute, sent) for r in rows if r["alerted_at"] or r["state"] == "alert"]
        digest = [story_card(conn, r, watch, mute, sent) for r in rows
                  if r["state"] in ("digest", "held") and not r["alerted_at"]]
        waiting = [story_card(conn, r, watch, mute, sent) for r in rows if r["state"] == "new"]
        groups = {}
        for r in conn.execute("SELECT * FROM stories WHERE state = 'dropped' AND first_seen > ?", (week,)):
            reason = reason_of(r, parts_of(r, watch, mute)[0])
            groups[reason] = groups.get(reason, 0) + 1
        feeds = {r["name"]: r for r in conn.execute("SELECT * FROM feeds")}
        per_source = {}
        for r in conn.execute("SELECT source, COUNT(*) FROM items WHERE seen > ? GROUP BY source", (day_ago,)):
            per_source[r[0]] = r[1]
        started, kept = {}, {}
        for r in conn.execute("SELECT sources, state, alerted_at, judged, relevant FROM stories WHERE first_seen > ?",
                              (day_ago,)):
            for name in json.loads(r["sources"] or "[]"):
                started[name] = started.get(name, 0) + 1
                if r["state"] in ("digest", "held", "alert") or r["alerted_at"]:
                    kept[name] = kept.get(name, 0) + 1
        src_rows = []
        for src in watchdog.sources():
            feed = feeds.get(src["name"])
            src_rows.append({"name": src["name"], "primary": bool(src.get("strong")),
                             "last_ok": feed["last_ok"] if feed else None,
                             "error": feed["error"] if feed else None,
                             "last_error": feed["last_error"] if feed else None,
                             "error_at": feed["error_at"] if feed else None,
                             "fails": (feed["fails"] or 0) if feed else 0,
                             "items_24h": per_source.get(src["name"], 0),
                             "stories_24h": started.get(src["name"], 0), "kept_24h": kept.get(src["name"], 0)})
            if feed and feed["error"]:
                problems.append("Source %s is failing (%s)." % (src["name"], feed["error"]))
        src_rows.sort(key=lambda s: (not s["error"], s["name"]))
        hits = {}
        for r in conn.execute("SELECT title, summary FROM stories WHERE first_seen > ?", (week,)):
            text = watchdog.fold(r["title"] + " " + (r["summary"] or ""))
            for term in watch:
                if watchdog.has_term(text, term):
                    hits[term] = hits.get(term, 0) + 1
        per_day = conn.execute("SELECT COUNT(*) FROM stories WHERE alerted_at > ?", (day_ago,)).fetchone()[0]
        per_hour = conn.execute("SELECT COUNT(*) FROM stories WHERE alerted_at > ?", (hour_ago,)).fetchone()[0]
        digest_day = conn.execute("SELECT value FROM kv WHERE key = 'digest_day'").fetchone()
    finally:
        conn.close()
    last_at = last["at"] if last else None
    late = True
    if last_at:
        late = (stamp - dt.datetime.fromisoformat(last_at)).total_seconds() > 20 * 60
    if late:
        problems.insert(0, "Watchdog has not finished a cycle in the last 20 minutes.")
    raw = watchdog.load_json(os.path.join(HOME, "watchlist.json"), {})
    return {
        "generated": stamp.isoformat(timespec="seconds"), "problems": problems,
        "status": {"mode": cfg["mode"], "last_cycle": last_at, "late": late, "every_minutes": 15,
                   "today": {"cycles": today[0], "new_items": today[1], "model_calls": today[2]},
                   "caps": {"alerts_day": [per_day, cfg["alerts_per_day"]],
                            "alerts_hour": [per_hour, cfg["alerts_per_hour"]],
                            "quiet": {"from": cfg["quiet_from"], "to": cfg["quiet_to"], "now": watchdog.quiet(stamp, cfg)}},
                   "digest": {"hour": cfg["digest_hour"],
                              "sent_today": bool(digest_day and digest_day[0] == stamp.strftime("%Y-%m-%d"))},
                   "thresholds": {"model": watchdog.MODEL_FLOOR, "digest": watchdog.DIGEST_AT, "alert": watchdog.ALERT_AT}},
        "alerts": alerts, "digest": digest, "waiting": waiting,
        "dropped": {"total": sum(groups.values()),
                    "groups": [{"reason": k, "count": groups[k]} for k in REASONS if groups.get(k)]},
        "sources": src_rows,
        "watchlist": {"watch": {k: [str(x) for x in v] for k, v in (raw.get("watch") or {}).items()},
                      "mute": [str(x) for x in raw.get("mute") or []], "hits_7d": hits},
    }


def dropped(params):
    reason = (params.get("reason") or [""])[0]
    if reason not in REASONS:
        raise Bad("unknown reason")
    try:
        before = int((params.get("before") or ["0"])[0])
    except ValueError:
        raise Bad("before must be a number")
    watch, mute = watchdog.watchlist()
    week = (watchdog.now() - dt.timedelta(days=7)).isoformat()
    sql, args = "SELECT * FROM stories WHERE state = 'dropped' AND first_seen > ?", [week]
    if before > 0:
        sql, args = sql + " AND id < ?", args + [before]
    out = []
    conn = read_db()
    try:
        for r in conn.execute(sql + " ORDER BY id DESC", args):
            if reason_of(r, parts_of(r, watch, mute)[0]) != reason:
                continue
            out.append({"id": r["id"], "ref": "W-%04d" % r["id"], "title": r["title"], "score": r["score"],
                        "link": watchdog.safe_link(r["link"]), "sources": json.loads(r["sources"] or "[]"),
                        "seen": r["first_seen"], "what": r["what"] or ""})
            if len(out) == 21:
                break
    finally:
        conn.close()
    return {"reason": reason, "stories": out[:20], "next_before": out[19]["id"] if len(out) > 20 else None}


class Bad(Exception):
    pass


def send_to_board(story_id):
    """Add `Read <link>` to the board for one kept story. Returns (http status, body)."""
    with _lock:
        cutoff = time.time() - 3600
        _sends[:] = [t for t in _sends if t > cutoff]
        if len(_sends) >= SENDS_PER_HOUR:
            return 429, {"error": "too_many", "message": "Too many in the last hour. Try again later."}
        already = watchdog.load_json(SENT_FILE, {})
        if str(story_id) in already:
            return 200, {"ok": True, "already": True, "line": already[str(story_id)].get("line", "")}
        conn = read_db()
        try:
            row = conn.execute("SELECT * FROM stories WHERE id = ? AND " + KEPT, (story_id,)).fetchone()
        finally:
            conn.close()
        if not row or not watchdog.safe_link(row["link"]):
            return 404, {"error": "not_found", "message": "That finding is not on the list."}
        cfg = watchdog.config()
        if not cfg.get("commit"):
            return 503, {"error": "no_board", "message": "The board command is not configured."}
        cmd = [cfg["commit"], "add", "--title", "Read " + row["link"], "--zone", cfg["board_zone"],
               "--priority", "4", "--source", "watchdog-page", "--label", "nature:read",
               "--original", "W-%04d %s" % (row["id"], row["what"])]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as err:
            log("board command failed: %s" % type(err).__name__)
            return 502, {"error": "board_failed", "message": "The board did not answer."}
        line = (res.stdout.strip().splitlines() or [""])[0]
        if res.returncode != 0 or not line or line.startswith("ERROR"):
            log("board command refused W-%04d" % row["id"])
            return 502, {"error": "board_failed", "message": "The board refused the item."}
        _sends.append(time.time())
        already[str(story_id)] = {"at": watchdog.now().isoformat(timespec="seconds"), "line": line[:200]}
        tmp = SENT_FILE + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(already, fh)
        os.replace(tmp, SENT_FILE)
        log("sent W-%04d to the board" % row["id"])
        return 200, {"ok": True, "already": False, "line": line[:200]}


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "atrium-watchdog-web"

    def reply(self, code, body, kind="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        for name, value in dict(HEADERS, **(extra or {})).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def data(self, build):
        try:
            self.reply(200, build())
        except Bad as why:
            self.reply(422, {"error": "invalid", "message": str(why)})
        except sqlite3.Error as err:
            log("database not readable: %s" % type(err).__name__)
            self.reply(503, {"error": "busy", "message": "Watchdog's data could not be read just now."})

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        params = urllib.parse.parse_qs(url.query)
        try:
            if url.path == "/health":
                return self.reply(200, {"status": "ok"})
            visitor, allowed = ident.gate(self.headers, "watchdog", log=log)
            if not allowed or (ident.viewer(visitor) or {}).get("role") != "owner":
                return self.reply(403, {"error": "forbidden", "message": "Watchdog's pages are for the owner only."})
            if url.path in ("/watchdog", "/watchdog/status"):
                return self.reply(301, b"", "text/plain", {"Location": url.path + "/"})
            if url.path in STATIC:
                name, kind = STATIC[url.path]
                with open(os.path.join(SITE, name), "rb") as fh:
                    return self.reply(200, fh.read(), kind)
            if url.path == "/watchdog/findings.json":
                return self.data(lambda: findings(params))
            if url.path == "/watchdog/state.json":
                return self.data(state)
            if url.path == "/watchdog/dropped.json":
                return self.data(lambda: dropped(params))
            if url.path == "/watchdog/presence":
                path = watchdog.config().get("presence_file")
                with open(path, "rb") as fh:
                    return self.reply(200, fh.read())
            self.reply(404, {"error": "not_found"})
        except OSError:
            self.reply(404, {"error": "not_found"})
        except Exception as err:
            log("error %s on %s" % (type(err).__name__, url.path))
            self.reply(500, {"error": "internal"})

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path != "/watchdog/send":
            return self.reply(404, {"error": "not_found"})
        visitor, allowed = ident.gate(self.headers, "watchdog", log=log)
        if not allowed or (ident.viewer(visitor) or {}).get("role") != "owner":
            return self.reply(403, {"error": "forbidden", "message": "Watchdog's pages are for the owner only."})
        # only this page's own script can send: JSON with a custom header, from the same origin
        origin = self.headers.get("Origin") or ""
        same = bool(origin) and urllib.parse.urlsplit(origin).netloc == (self.headers.get("Host") or "")
        if not same or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin" \
                or self.headers.get("X-Atrium") != "watchdog" \
                or not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self.reply(403, {"error": "forbidden", "message": "Open the page and use its button."})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= 1024:
                raise ValueError
            body = json.loads(self.rfile.read(length))
            story_id = body.get("id") if isinstance(body, dict) else None
            if not isinstance(story_id, int) or isinstance(story_id, bool) or story_id < 1:
                raise ValueError
        except ValueError:
            return self.reply(422, {"error": "invalid", "message": "Send {\"id\": <number>}."})
        try:
            code, out = send_to_board(story_id)
            self.reply(code, out)
        except sqlite3.Error:
            self.reply(503, {"error": "busy", "message": "Watchdog's data could not be read just now."})
        except Exception as err:
            log("error %s on send" % type(err).__name__)
            self.reply(500, {"error": "internal"})

    def do_PUT(self):
        self.reply(405, {"error": "method_not_allowed"})

    do_DELETE = do_PATCH = do_PUT

    def log_message(self, *args):
        pass


def main():
    os.makedirs(HOME, mode=0o700, exist_ok=True)
    server = http.server.ThreadingHTTPServer(LISTEN, Handler)
    log("serving on %s:%d" % LISTEN)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
