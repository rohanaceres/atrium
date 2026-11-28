"""The change feed: what happened on the board, for a client that created items there.

The board does not report its own changes, so the API keeps a snapshot of every item
(by the board's task id) and compares it with a fresh export from the board command.
Each item that changed gets a new version and a place in one global sequence; a
client reads the sequence from a cursor and sees only its own zones.

Never sent: descriptions (they hold the owner's own words), comments, reminders.

Who changed an item (`last_change_by`): the client, if this API wrote the item's last
change on its behalf; otherwise the owner (by hand on the board, or through the assistant,
which acts on the owner's words). `system` when an item first appears with no writer.
"""
import datetime as dt
import hashlib
import json
import subprocess

SCHEMA = """
CREATE TABLE IF NOT EXISTS board_items (
  task_id INTEGER PRIMARY KEY, first_ident TEXT NOT NULL, ident TEXT NOT NULL, zone TEXT NOT NULL,
  status TEXT NOT NULL, payload TEXT NOT NULL, prev TEXT, hash TEXT NOT NULL, version INTEGER NOT NULL,
  seq INTEGER NOT NULL, origin TEXT NOT NULL, last_change_by TEXT NOT NULL, updated TEXT,
  closed_at TEXT, seen_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS board_items_seq ON board_items(seq);
CREATE INDEX IF NOT EXISTS board_items_first ON board_items(first_ident);
CREATE TABLE IF NOT EXISTS item_writes (
  first_ident TEXT NOT NULL, client TEXT NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL, by TEXT);
CREATE INDEX IF NOT EXISTS item_writes_ident ON item_writes(first_ident, at);
CREATE TABLE IF NOT EXISTS feed_meta (key TEXT PRIMARY KEY, value TEXT);
"""
FIELDS = ("ident", "title", "zone", "status", "due", "priority", "waiting", "nature", "tier")
FIRST_CALL_CLOSED_DAYS = 30
PAGE_MAX = 500
WRITE_SLACK = 15                    # seconds between our write and the board's `updated`


class Bad(Exception):
    """A cursor or limit the caller must fix."""


def now():
    return dt.datetime.now().astimezone()


def stamp(value=None):
    return (value or now()).isoformat(timespec="seconds")


def parse(text):
    if not text or str(text).startswith("0001-"):
        return None
    try:
        value = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo else value.astimezone()


def export(cfg):
    """Every item on the board, from the board command. Raises RuntimeError if it fails."""
    try:
        res = subprocess.run([cfg["commit"], "export"], capture_output=True, text=True, timeout=120,
                             stdin=subprocess.DEVNULL)
    except (OSError, KeyError, subprocess.TimeoutExpired) as err:
        raise RuntimeError("the board command did not run (%s)" % type(err).__name__)
    if res.returncode != 0:
        raise RuntimeError("the board command failed")
    try:
        return json.loads(res.stdout)["items"]
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("the board command gave no readable export")


def origin_of(source):
    if source.startswith("api-"):
        return source[4:]
    if source in ("", "signal"):
        return "assistant" if source == "signal" else "board"
    return source


def payload_of(item):
    status = "open"
    if item.get("done"):
        status = "cancelled" if item.get("closed_as") == "cancelled" else "done"
    return {"ident": item["ident"], "title": item.get("title") or "", "zone": item["zone"], "status": status,
            "due": item.get("due"), "priority": item.get("priority"), "waiting": bool(item.get("waiting")),
            "nature": item.get("nature"), "tier": item.get("tier")}


def digest(payload):
    return hashlib.sha256(json.dumps([payload[k] for k in FIELDS], sort_keys=True).encode()).hexdigest()


def next_seq(conn):
    row = conn.execute("SELECT value FROM feed_meta WHERE key = 'seq'").fetchone()
    value = int(row[0]) + 1 if row else 1
    conn.execute("INSERT OR REPLACE INTO feed_meta (key, value) VALUES ('seq', ?)", (str(value),))
    return value


def last_seq(conn):
    row = conn.execute("SELECT value FROM feed_meta WHERE key = 'seq'").fetchone()
    return int(row[0]) if row else 0


def writer_of(conn, first_ident, updated):
    """Who made the item's latest change: the client whose write through this API matches
    the board's `updated`, else the owner."""
    row = conn.execute("SELECT client, at, by FROM item_writes WHERE first_ident = ? ORDER BY at DESC LIMIT 1",
                       (first_ident,)).fetchone()
    board = parse(updated)
    if row and board and parse(row["at"]) and parse(row["at"]) >= board - dt.timedelta(seconds=WRITE_SLACK):
        return "owner" if row["by"] == "owner" else row["client"]
    return "owner"


def refresh(conn, items, when=None):
    """Compare a board export with the snapshot. Returns how many items changed."""
    when = when or now()
    seen, changed = set(), 0
    known = {r["task_id"]: r for r in conn.execute("SELECT * FROM board_items")}
    for item in items:
        tid = int(item["task_id"])
        seen.add(tid)
        payload = payload_of(item)
        hashed = digest(payload)
        old = known.get(tid)
        closed_at = item.get("done_at") or (stamp(when) if payload["status"] != "open" else None)
        if old is None:
            origin = origin_of(item.get("source") or "")
            by = origin if origin not in ("assistant", "board") else "owner"
            if conn.execute("SELECT 1 FROM item_writes WHERE first_ident = ?", (payload["ident"],)).fetchone():
                by = writer_of(conn, payload["ident"], item.get("updated"))
            conn.execute(
                "INSERT INTO board_items (task_id, first_ident, ident, zone, status, payload, prev, hash, version, "
                "seq, origin, last_change_by, updated, closed_at, seen_at) "
                "VALUES (?, ?, ?, ?, ?, ?, NULL, ?, 1, ?, ?, ?, ?, ?, ?)",
                (tid, payload["ident"], payload["ident"], payload["zone"], payload["status"], json.dumps(payload),
                 hashed, next_seq(conn), origin, by, item.get("updated"), closed_at, stamp(when)))
            changed += 1
        elif old["hash"] != hashed or old["status"] == "deleted":
            conn.execute(
                "UPDATE board_items SET ident = ?, zone = ?, status = ?, payload = ?, prev = ?, hash = ?, "
                "version = version + 1, seq = ?, last_change_by = ?, updated = ?, closed_at = ?, seen_at = ? "
                "WHERE task_id = ?",
                (payload["ident"], payload["zone"], payload["status"], json.dumps(payload), old["payload"], hashed,
                 next_seq(conn), writer_of(conn, old["first_ident"], item.get("updated")), item.get("updated"),
                 closed_at if payload["status"] != "open" else None, stamp(when), tid))
            changed += 1
        else:
            conn.execute("UPDATE board_items SET seen_at = ? WHERE task_id = ?", (stamp(when), tid))
    for tid, old in known.items():
        if tid not in seen and old["status"] != "deleted":
            payload = dict(json.loads(old["payload"]), status="deleted")
            conn.execute(
                "UPDATE board_items SET status = 'deleted', payload = ?, prev = ?, hash = ?, version = version + 1, "
                "seq = ?, last_change_by = 'owner', closed_at = ?, seen_at = ? WHERE task_id = ?",
                (json.dumps(payload), old["payload"], digest(payload), next_seq(conn), stamp(when), stamp(when), tid))
            changed += 1
    conn.execute("INSERT OR REPLACE INTO feed_meta (key, value) VALUES ('refreshed_at', ?)", (stamp(when),))
    conn.commit()
    return changed


def links_for(conn, client):
    """first ident of an item -> (request id, ref), for items this client created."""
    out = {}
    for r in conn.execute("SELECT id, ref, commitments FROM requests WHERE client = ? AND status = 'done'", (client,)):
        for ident in json.loads(r["commitments"] or "[]"):
            out[ident] = (r["id"], r["ref"])
    return out


def view(row, zones, links):
    """What one client sees of one item, or None if it is outside its zones."""
    payload = json.loads(row["payload"])
    prev = json.loads(row["prev"]) if row["prev"] else None
    if payload["zone"] in zones:
        shown = dict(payload)
    elif prev and prev["zone"] in zones:
        shown = dict(prev, status="moved_out")        # left the client's zones: no new place, no new title
    else:
        return None
    link = links.get(row["first_ident"])
    shown.update({
        "origin": row["origin"], "ref": link[1] if link else None, "request_id": link[0] if link else None,
        "last_change_by": row["last_change_by"], "updated": row["updated"], "version": row["version"]})
    return shown


def read(conn, client, zones, since=None, limit=200):
    """One page of the feed for a client."""
    if not isinstance(limit, int) or not 1 <= limit <= PAGE_MAX:
        raise Bad("limit must be a number from 1 to %d" % PAGE_MAX)
    links = links_for(conn, client)
    if since:
        if not (isinstance(since, str) and since.startswith("s") and since[1:].isdigit()):
            raise Bad("invalid cursor; start again without since")
        start = int(since[1:])
        if start > last_seq(conn):
            raise Bad("invalid cursor; start again without since")
        rows = conn.execute("SELECT * FROM board_items WHERE seq > ? ORDER BY seq", (start,)).fetchall()
        first = False
    else:
        rows = conn.execute("SELECT * FROM board_items ORDER BY seq").fetchall()
        first = True
    cutoff = stamp(now() - dt.timedelta(days=FIRST_CALL_CLOSED_DAYS))
    out, cursor = [], since or "s0"
    for index, row in enumerate(rows):
        shown = view(row, zones, links)
        if shown is not None and first:
            if shown["status"] in ("deleted", "moved_out"):
                shown = None
            elif shown["status"] != "open" and (row["closed_at"] or "") < cutoff:
                shown = None
        if shown is not None:
            if len(out) == limit:
                return {"items": out, "cursor": cursor, "complete": False}
            out.append(shown)
        cursor = "s%d" % row["seq"]
    if not rows:
        cursor = since or "s%d" % last_seq(conn)
    return {"items": out, "cursor": cursor, "complete": True}


def record_write(conn, first_ident, client, kind, by=None, when=None):
    """Remember a write through this API. It also counts the write, so a snapshot exported
    before it is no longer reused (see `snapshot_current`)."""
    conn.execute("INSERT INTO item_writes (first_ident, client, at, kind, by) VALUES (?, ?, ?, ?, ?)",
                 (first_ident, client, stamp(when), kind, by))
    conn.execute("INSERT OR REPLACE INTO feed_meta (key, value) VALUES ('writes', ?)", (str(writes(conn) + 1),))
    conn.commit()


def writes(conn):
    row = conn.execute("SELECT value FROM feed_meta WHERE key = 'writes'").fetchone()
    return int(row[0]) if row else 0


def mark_snapshot(conn, writes_before):
    """After a refresh: the snapshot holds every write counted before its export began."""
    conn.execute("INSERT OR REPLACE INTO feed_meta (key, value) VALUES ('snapshot_writes', ?)", (str(writes_before),))
    conn.commit()


def snapshot_current(conn):
    """False when this API wrote to the board after the snapshot's export began."""
    row = conn.execute("SELECT value FROM feed_meta WHERE key = 'snapshot_writes'").fetchone()
    return row is not None and int(row[0]) == writes(conn)


def item_for(conn, first_ident):
    return conn.execute("SELECT * FROM board_items WHERE first_ident = ?", (first_ident,)).fetchone()


def owner_since_last_write(conn, row, client, fallback_at):
    """True when the owner changed the item after this client's last write (or after the
    item was created, when the client never changed it)."""
    if row["last_change_by"] != "owner":
        return False
    last = conn.execute("SELECT at FROM item_writes WHERE first_ident = ? AND client = ? ORDER BY at DESC LIMIT 1",
                        (row["first_ident"], client)).fetchone()
    ours = parse(last["at"]) if last else parse(fallback_at)
    board = parse(row["updated"])
    return bool(board and (ours is None or board > ours + dt.timedelta(seconds=WRITE_SLACK)))
