"""Calendar events pushed by a client: a calendar the server cannot read itself.

The work-side agent sends the events of a time window as short titles and
times. One call replaces what that client holds for the window, so an event
that was cancelled or moved at the source simply disappears here.

Nothing is created on the board; the events only show on the calendar page.
"""
import datetime as dt

FIELDS = {"ref", "title", "start", "end", "all_day", "started", "ended"}
MAX_EVENTS = 300
MAX_WINDOW_DAYS = 62
MAX_TITLE = 80             # a short title, not an agenda
MAX_REF = 120

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  client TEXT NOT NULL, ref TEXT NOT NULL, zone TEXT NOT NULL, title TEXT NOT NULL,
  start TEXT NOT NULL, end TEXT NOT NULL, all_day INTEGER NOT NULL DEFAULT 0,
  started TEXT, ended TEXT, start_utc TEXT NOT NULL, end_utc TEXT NOT NULL,
  updated_at TEXT NOT NULL, PRIMARY KEY (client, ref));
CREATE INDEX IF NOT EXISTS events_span ON events(start_utc, end_utc);
"""


class Bad(Exception):
    """A field the caller must fix; the text is safe to return."""


def _utc(value):
    return value.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def moment(value, name):
    """An ISO 8601 time with its offset, e.g. 2026-11-25T10:00:00-03:00."""
    if not isinstance(value, str) or len(value) > 40:
        raise Bad("%s must be an ISO 8601 time with an offset" % name)
    try:
        out = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise Bad("%s must be an ISO 8601 time with an offset" % name)
    if out.tzinfo is None:
        raise Bad("%s needs a time zone offset, like -03:00" % name)
    return out


def day(value, name):
    if not isinstance(value, str):
        raise Bad("%s must be a date like 2026-11-25" % name)
    try:
        return dt.date.fromisoformat(value.strip())
    except ValueError:
        raise Bad("%s must be a date like 2026-11-25" % name)


def _local_midnight(date):
    return dt.datetime(date.year, date.month, date.day).astimezone()


def clean_event(item, index):
    where = "events[%d]" % index
    if not isinstance(item, dict) or set(item) - FIELDS:
        raise Bad("%s fields are: %s" % (where, ", ".join(sorted(FIELDS))))
    ref, title = item.get("ref"), item.get("title")
    if not isinstance(ref, str) or not 1 <= len(ref.strip()) <= MAX_REF:
        raise Bad("%s.ref must be a string of 1 to %d characters" % (where, MAX_REF))
    if not isinstance(title, str) or not 1 <= len(" ".join(title.split())) <= MAX_TITLE:
        raise Bad("%s.title must be a string of 1 to %d characters" % (where, MAX_TITLE))
    all_day = item.get("all_day", False)
    if not isinstance(all_day, bool):
        raise Bad("%s.all_day must be true or false" % where)
    out = {"ref": ref.strip(), "title": " ".join(title.split()), "all_day": all_day}
    if all_day:
        first, last = day(item.get("start"), where + ".start"), day(item.get("end"), where + ".end")
        if last <= first:
            raise Bad("%s.end is the day after the last day, so it must be after start" % where)
        out.update(start=first.isoformat(), end=last.isoformat(),
                   start_utc=_utc(_local_midnight(first)), end_utc=_utc(_local_midnight(last)))
    else:
        first, last = moment(item.get("start"), where + ".start"), moment(item.get("end"), where + ".end")
        if last < first:
            raise Bad("%s.end is before its start" % where)
        out.update(start=first.isoformat(timespec="seconds"), end=last.isoformat(timespec="seconds"),
                   start_utc=_utc(first), end_utc=_utc(last))
    real = {}                              # when the meeting really began and ended
    for name in ("started", "ended"):
        if item.get(name) is not None:
            real[name] = moment(item[name], "%s.%s" % (where, name))
            out[name] = real[name].isoformat(timespec="seconds")
    if len(real) == 2 and real["ended"] < real["started"]:
        raise Bad("%s.ended is before started" % where)
    return out


def clean_sync(body, zones=None, all_zones=("work", "career", "personal")):
    """Validated {"from", "to", "zone", "events"}. zones: what the key may write to."""
    if not isinstance(body, dict) or set(body) - {"from", "to", "zone", "events"}:
        raise Bad("send from, to, events and optionally zone")
    first, last = moment(body.get("from"), "from"), moment(body.get("to"), "to")
    if not dt.timedelta(0) < last - first <= dt.timedelta(days=MAX_WINDOW_DAYS):
        raise Bad("the window must be longer than zero and at most %d days" % MAX_WINDOW_DAYS)
    allowed = list(zones or all_zones)
    zone = body.get("zone", allowed[0] if zones else "work")
    if zone not in allowed:
        raise Bad("zone must be one of: " + ", ".join(allowed))
    raw = body.get("events")
    if not isinstance(raw, list) or len(raw) > MAX_EVENTS:
        raise Bad("events must be a list of at most %d events" % MAX_EVENTS)
    events, seen = [], set()
    low, high = _utc(first), _utc(last)
    for index, item in enumerate(raw):
        event = clean_event(item, index)
        if event["ref"] in seen:
            raise Bad("events[%d].ref is repeated" % index)
        seen.add(event["ref"])
        if not (event["start_utc"] < high and event["end_utc"] >= low):
            raise Bad("events[%d] is outside the window from..to" % index)
        events.append(event)
    return {"from": low, "to": high, "zone": zone, "events": events}


def sync(conn, client, data, stamp):
    """Replace the client's events in the window. Returns (kept or added, removed)."""
    refs = [e["ref"] for e in data["events"]]
    old = [r[0] for r in conn.execute(
        "SELECT ref FROM events WHERE client = ? AND start_utc < ? AND end_utc >= ?",
        (client, data["to"], data["from"]))]
    gone = [r for r in old if r not in set(refs)]
    conn.executemany("DELETE FROM events WHERE client = ? AND ref = ?", [(client, r) for r in gone])
    conn.executemany(
        "INSERT OR REPLACE INTO events (client, ref, zone, title, start, end, all_day, started, ended, "
        "start_utc, end_utc, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(client, e["ref"], data["zone"], e["title"], e["start"], e["end"], int(e["all_day"]),
          e.get("started"), e.get("ended"), e["start_utc"], e["end_utc"], stamp) for e in data["events"]])
    return len(refs), len(gone)


def public(row):
    return {"ref": row["ref"], "zone": row["zone"], "title": row["title"], "start": row["start"],
            "end": row["end"], "all_day": bool(row["all_day"]), "started": row["started"],
            "ended": row["ended"], "updated_at": row["updated_at"]}


def between(conn, low_utc, high_utc, client=None):
    """Events overlapping the window; one client's, or everyone's for the calendar page."""
    sql, args = "SELECT * FROM events WHERE start_utc < ? AND end_utc >= ?", [high_utc, low_utc]
    if client:
        sql, args = sql + " AND client = ?", args + [client]
    return conn.execute(sql + " ORDER BY start_utc, ref", args).fetchall()
