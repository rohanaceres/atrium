#!/usr/bin/python3
"""Commitment gateway: the one deterministic door to the commitments board.

Command mode (used by the assistant and by hand):
  atrium-commit add --title T --zone work|career|personal [--due ISO] [--counterpart N]
                    [--source S] [--original TEXT] [--repeat daily|weekly|monthly]
  atrium-commit list [--zone Z] [--today]
  atrium-commit done ID        atrium-commit cancel ID
  atrium-commit change ID [--due ISO|none] [--title T] [--zone Z]
  atrium-commit show ID

Server mode (LaunchAgent): `atrium-commit serve` receives Vikunja webhooks and
sends reminders to Signal without involving a model.
"""
import argparse
import datetime as dt
import hashlib
import hmac
import http.server
import json
import os
import re
import subprocess
import sys
import threading
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import vk  # noqa: E402

# Due dates are read in ATRIUM_TZ (an IANA name such as "Europe/Lisbon"); without it, in the
# machine's own time zone.
try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo(os.environ["ATRIUM_TZ"]) if os.environ.get("ATRIUM_TZ") else None
except Exception:  # pragma: no cover
    TZ = None

NO_DATE = "0001-01-01T00:00:00Z"
REPEATS = {"daily": (86400, 0), "weekly": (7 * 86400, 0), "monthly": (0, 1)}
LISTEN = ("127.0.0.1", int(os.environ.get("ATRIUM_GATEWAY_PORT", "3460")))


# ---------- helpers ----------

def now():
    return dt.datetime.now(TZ) if TZ else dt.datetime.now().astimezone()


def parse_iso(text):
    if not text or text.startswith("0001-"):
        return None
    value = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=TZ)
    return value.astimezone(TZ)


DAYS = {}
for _i, _names in enumerate(["mon monday seg segunda", "tue tues tuesday ter terca",
                             "wed wednesday qua quarta", "thu thur thurs thursday qui quinta",
                             "fri friday sex sexta", "sat saturday sab sabado",
                             "sun sunday dom domingo"]):
    for _n in _names.split():
        DAYS[_n] = _i
RELATIVE = {"today": 0, "hoje": 0, "tomorrow": 1, "amanha": 1, "depoisdeamanha": 2}
DAY_TIME = re.compile(r"^([a-z]+)[ ,]+(?:at |as )?(\d{1,2})(?:[:h](\d{2}))?h?$")


def parse_due(text):
    """A due time: ISO 8601, or a day word plus a time ("terça 18:00", "friday 9:00").

    A weekday means its next occurrence; today counts only while the time is
    still ahead. The calendar arithmetic happens here, not in the model.
    """
    raw = text.strip()
    flat = unicodedata.normalize("NFKD", raw.lower()).encode("ascii", "ignore").decode()
    flat = flat.replace("-feira", "")
    flat = re.sub(r"^(depois de amanha|(the )?day after tomorrow)\b", "depoisdeamanha", flat)
    # "próxima terça", "sexta que vem", "next friday", "this friday": the next occurrence
    flat = re.sub(r"\b(proxim[ao]|next|this|est[ae]|ess[ae]|que vem)\b", " ", flat)
    flat = re.sub(r"\s+", " ", flat).strip()
    word = flat.split(" ")[0].rstrip(",")
    if word in DAYS or word in RELATIVE:
        m = DAY_TIME.match(flat)
        if not m:
            fail('--due "%s" needs a time, like "%s 18:00"' % (raw, word))
        hour, minute = int(m.group(2)), int(m.group(3) or 0)
        if hour > 23 or minute > 59:
            fail('--due "%s" has an impossible time' % raw)
        base = now().replace(hour=hour, minute=minute, second=0, microsecond=0)
        if word in RELATIVE:
            return base + dt.timedelta(days=RELATIVE[word])
        ahead = (DAYS[word] - base.weekday()) % 7
        if ahead == 0 and base <= now():
            ahead = 7
        return base + dt.timedelta(days=ahead)
    try:
        return parse_iso(raw)
    except ValueError:
        fail('--due "%s" is not a date; use ISO 8601 (2026-11-25T18:00:00-03:00) '
             'or a weekday and time ("terça 18:00")' % raw)


def iso(value):
    return value.isoformat(timespec="seconds")


# The lines this command prints are sent to the person as they are. An assistant that
# writes in Portuguese gets them in Portuguese (ATRIUM_LANG=pt), so it has no date to
# translate: a model translating "Thu 03 Dec" got the weekday wrong.
LANG = os.environ.get("ATRIUM_LANG", "en")
PT_DAYS = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
WORDS = {
    "en": {"due": "due", "nodue": "no due date", "done": "done", "cancelled": "cancelled",
           "next": "done; next due", "reminder": "Reminder: ", "soon": "soon",
           "overdue": "⚠️ Overdue: %s · %s · was due %s"},
    "pt": {"due": "para", "nodue": "sem data", "done": "feito", "cancelled": "cancelado",
           "next": "feito; próxima para", "reminder": "Lembrete: ", "soon": "em breve",
           "overdue": "⚠️ Atrasado: %s · %s · era para %s"},
}[LANG if LANG in ("en", "pt") else "en"]


def fmt_due(value):
    if not value:
        return None
    if LANG == "pt":
        return "%s %s" % (PT_DAYS[value.weekday()], value.strftime("%d/%m %H:%M"))
    return value.strftime("%a %d %b %H:%M")


def reminder_for(due):
    """1 hour before the deadline; halfway from now if it is under 2 hours away."""
    left = due - now()
    if left.total_seconds() <= 0:
        return None
    if left > dt.timedelta(hours=2):
        return due - dt.timedelta(hours=1)
    return now() + left / 2


def line(task):
    due = parse_iso(task.get("due_date"))
    tail = WORDS["due"] + " " + fmt_due(due) if due else WORDS["nodue"]
    rep = " (repeats)" if task.get("repeat_after") or task.get("repeat_mode") else ""
    return "%s · %s · %s%s" % (task.get("identifier"), task.get("title"), tail, rep)


def fail(msg):
    print("ERROR: " + msg)
    sys.exit(2)


def client():
    return vk.Client.from_secret("assistant.token")


def projects(api):
    by_title = {p["title"]: p for p in api.all_pages("/projects")}
    out = {}
    for zone, title in vk.ZONES.items():
        if title not in by_title:
            fail("project '%s' is missing; run the model setup" % title)
        out[zone] = by_title[title]
    return out


def open_tasks(api, projs):
    tasks = []
    for zone, proj in projs.items():
        for t in api.all_pages("/projects/%d/tasks" % proj["id"], filter="done = false"):
            t["_zone"] = zone
            tasks.append(t)
    return tasks


def find_task(api, projs, ident):
    ident = ident.strip().upper().lstrip("#")
    for zone, proj in projs.items():
        for t in api.all_pages("/projects/%d/tasks" % proj["id"]):
            if str(t.get("identifier", "")).upper().lstrip("#") == ident:
                t["_zone"] = zone
                return t
    fail("no commitment with id %s" % ident)


def closes_from_history():
    """ident -> "done" | "cancelled": how each item was last closed by this command."""
    out = {}
    try:
        with open(os.path.join(vk.GATEWAY_HOME, "history.jsonl")) as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("event") in ("done", "cancelled") and rec.get("id"):
                    out[str(rec["id"]).upper()] = rec["event"]
    except OSError:
        pass
    return out


def cmd_export(args):
    """Every item in every zone as JSON, for the intake API's change feed. Never prints
    descriptions, comments or reminders."""
    api = client()
    projs = projects(api)
    closes = closes_from_history()
    back = {v: k for k, v in PRIORITY.items()}
    items = []
    for zone, proj in projs.items():
        for t in api.all_pages("/projects/%d/tasks" % proj["id"]):
            labels = [lab.get("title", "") for lab in t.get("labels") or []]
            src = next((l[4:] for l in labels if l.startswith("src:")), "")
            ident = str(t.get("identifier") or "")
            due = parse_iso(t.get("due_date"))
            items.append({
                "task_id": t["id"], "ident": ident, "zone": zone, "title": t.get("title") or "",
                "done": bool(t.get("done")),
                "closed_as": (closes.get(ident.upper(), "done") if t.get("done") else None),
                "done_at": iso(parse_iso(t.get("done_at"))) if t.get("done") and parse_iso(t.get("done_at")) else None,
                "due": iso(due) if due else None,
                "priority": back.get(t.get("priority")),
                "waiting": "waiting" in labels,
                "nature": next((l.split(":", 1)[1] for l in labels if l.startswith("nature:")), None),
                "tier": next((int(l.split(":", 1)[1]) for l in labels
                              if l.startswith("tier:") and l.split(":", 1)[1].isdigit()), None),
                "source": src, "updated": t.get("updated")})
    print(json.dumps({"items": items}, ensure_ascii=False))


def ensure_label(api, title):
    for lab in api.all_pages("/labels", s=title):
        if lab["title"] == title:
            return lab
    return api.call("PUT", "/labels", {"title": title})


def log_event(kind, task, extra=None):
    os.makedirs(vk.GATEWAY_HOME, mode=0o700, exist_ok=True)
    rec = {"at": iso(now()), "event": kind, "id": task.get("identifier"),
           "title": task.get("title"), "due": task.get("due_date")}
    rec.update(extra or {})
    with open(os.path.join(vk.GATEWAY_HOME, "history.jsonl"), "a") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def save(api, task):
    body = {k: v for k, v in task.items() if not k.startswith("_")}
    return api.call("POST", "/tasks/%d" % task["id"], body)


def set_due(task, due):
    task["due_date"] = iso(due) if due else NO_DATE
    rem = reminder_for(due) if due else None
    task["reminders"] = [{"reminder": iso(rem)}] if rem else []


# ---------- commands ----------

FULL_DAYS = {n: i for n, i in DAYS.items() if len(n) > 4}


def weekday_note(original, due):
    """A line for the reply when the owner's words name one weekday and the date is another."""
    if not original or not due:
        return None
    flat = unicodedata.normalize("NFKD", original.lower()).encode("ascii", "ignore").decode()
    named = {}
    for word in re.findall(r"[a-z]+", flat):
        if word in FULL_DAYS:
            named[FULL_DAYS[word]] = word
    if len(named) != 1:
        return None
    day, word = next(iter(named.items()))
    if day == due.weekday():
        return None
    return 'NOTE: you wrote "%s" but this is due %s' % (word, due.strftime("%a %d %b"))


def first_due(args):
    due = parse_due(args.due) if args.due else None
    if due and args.repeat == "daily" and due <= now():
        due += dt.timedelta(days=1)  # "every day at 8" said after 8 starts tomorrow
    return due


# P1..P4 as the board's priority field (4 urgent, 3 high, 2 medium, 1 low)
PRIORITY = {1: 4, 2: 3, 3: 2, 4: 1}


def test_mode():
    """True while ~/.atrium/gateway/test-mode holds a future epoch time.

    Used for phrasing tests: `add` records what it was asked and writes nothing.
    """
    try:
        with open(os.path.join(vk.GATEWAY_HOME, "test-mode")) as fh:
            return now().timestamp() < float(fh.read().strip())
    except (OSError, ValueError):
        return False


def add_dry(args):
    due = first_due(args)
    path = os.path.join(vk.GATEWAY_HOME, "test-captures.jsonl")
    rec = {"at": iso(now()), "title": args.title, "zone": args.zone, "due_arg": args.due,
           "due": iso(due) if due else None, "repeat": args.repeat,
           "counterpart": args.counterpart, "original": args.original,
           "priority": args.priority, "labels": args.label, "source": args.source}
    with open(path, "a") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    with open(path) as fh:
        count = sum(1 for _ in fh)
    print("TEST-%d · %s · %s%s%s · test mode, not saved" % (
        count, args.title.strip(), WORDS["due"] + " " + fmt_due(due) if due else WORDS["nodue"],
        " (repeats)" if args.repeat else "", " · P%d" % args.priority if args.priority else ""))
    note = weekday_note(args.original, due)
    if note:
        print(note)


def cmd_add(args):
    if test_mode():
        return add_dry(args)
    api = client()
    projs = projects(api)
    proj = projs[args.zone]
    due = first_due(args)
    desc = []
    if args.counterpart:
        desc.append("Counterpart: " + args.counterpart)
    if args.original:
        desc.append('Original: "%s"' % args.original)
    body = {"title": args.title.strip(), "description": "\n\n".join(desc)}
    if args.priority:
        body["priority"] = PRIORITY[args.priority]
    if args.repeat:
        body["repeat_after"], body["repeat_mode"] = REPEATS[args.repeat]
        if not due:
            fail("a repeating commitment needs a first due date")
    task = api.call("PUT", "/projects/%d/tasks" % proj["id"], body)
    if due:
        set_due(task, due)
        task = save(api, task)
    owner = (proj.get("owner") or {}).get("id")
    if owner:
        try:
            api.call("PUT", "/tasks/%d/assignees" % task["id"], {"user_id": owner})
        except vk.ApiError:
            pass
    for title in ["src:" + args.source] + [x.strip() for x in args.label if x.strip()]:
        try:
            lab = ensure_label(api, title)
            api.call("PUT", "/tasks/%d/labels" % task["id"], {"label_id": lab["id"]})
        except vk.ApiError:
            pass
    log_event("added", task, {"zone": args.zone, "source": args.source})
    print(line(task) + (" · P%d" % args.priority if args.priority else ""))
    note = weekday_note(args.original, due)
    if note:
        print(note)
    crowd = [t for t in open_tasks(api, projs)
             if due and parse_iso(t.get("due_date")) and parse_iso(t["due_date"]).date() == due.date()]
    if due and len(crowd) >= CROWDED:
        print("WARNING: %d commitments are due on %s" % (len(crowd), due.strftime("%a %d %b")))


def cmd_list(args):
    api = client()
    projs = projects(api)
    tasks = open_tasks(api, projs)
    if args.zone:
        tasks = [t for t in tasks if t["_zone"] == args.zone]
    if args.today:
        today = now().date()
        tasks = [t for t in tasks if parse_iso(t.get("due_date")) and parse_iso(t["due_date"]).date() <= today]
    far = dt.datetime.max.replace(tzinfo=dt.timezone.utc)
    tasks.sort(key=lambda t: (parse_iso(t.get("due_date")) or far, t["id"]))
    if not tasks:
        print("No open commitments.")
        return
    for t in tasks:
        due = parse_iso(t.get("due_date"))
        flag = " OVERDUE" if due and due < now() else ""
        print("[%s] %s%s" % (t["_zone"], line(t), flag))


def cmd_done(args, cancelled=False):
    api = client()
    task = find_task(api, projects(api), args.id)
    before = task.get("due_date")
    task["done"] = True
    after = save(api, task)
    log_event("cancelled" if cancelled else "done", task)
    if after.get("done"):
        print("%s · %s · %s" % (task["identifier"], task["title"], WORDS["cancelled"] if cancelled else WORDS["done"]))
    else:  # a repeating commitment rolls to its next date instead of closing
        nxt = parse_iso(after.get("due_date"))
        while after.get("repeat_mode") == 1 and nxt and nxt < now():
            after["done"] = True
            after = save(api, after)
            nxt = parse_iso(after.get("due_date"))
        if nxt:
            set_due(after, nxt)
            after = save(api, after)
        print("%s · %s · %s %s" % (task["identifier"], task["title"], WORDS["next"], fmt_due(nxt)))
    return before


def cmd_change(args):
    api = client()
    projs = projects(api)
    task = find_task(api, projs, args.id)
    if args.title:
        task["title"] = args.title.strip()
    if args.due:
        set_due(task, None if args.due.lower() == "none" else parse_due(args.due))
    if args.zone and args.zone != task["_zone"]:
        task["project_id"] = projs[args.zone]["id"]
    if args.priority:
        task["priority"] = PRIORITY[args.priority]
    save(api, task)
    after = api.get("/tasks/%d" % task["id"])  # the id changes when the zone does
    log_event("changed", after)
    print(line(after))


def cmd_show(args):
    api = client()
    task = find_task(api, projects(api), args.id)
    print("[%s] %s" % (task["_zone"], line(task)))
    if task.get("description"):
        print(task["description"])
    for r in task.get("reminders") or []:
        print(WORDS["reminder"] + fmt_due(parse_iso(r["reminder"])))


# ---------- server ----------

def gateway_config():
    with open(os.path.join(vk.GATEWAY_HOME, "config.json")) as fh:
        return json.load(fh)


def send_signal(text):
    """Send a reminder line. The config names the chat: Signal by default, or another
    channel of another OpenClaw profile ({"profile": "second", "channel": "whatsapp",
    "target": "+15551234567"}). No model is involved: the line is sent as it is."""
    cfg = gateway_config()
    channel = cfg.get("channel", "signal")
    target = cfg.get("target") or cfg["signal_target"]
    cmd = [cfg.get("openclaw", "openclaw")]
    if cfg.get("profile"):
        cmd += ["--profile", cfg["profile"]]
    cmd += ["message", "send", "--channel", channel, "--target", target, "--message", text]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd="/tmp")
    return res.returncode == 0, (res.stderr or res.stdout)[-300:]


_SENT_LOCK = threading.Lock()


def seen_before(key):
    """Vikunja sends one event per user on a task, at the same instant."""
    with _SENT_LOCK:
        return _seen_before(key)


def _seen_before(key):
    path = os.path.join(vk.GATEWAY_HOME, "sent.json")
    try:
        with open(path) as fh:
            sent = json.load(fh)
    except (OSError, ValueError):
        sent = {}
    if key in sent:
        return True
    sent[key] = iso(now())
    cutoff = iso(now() - dt.timedelta(days=30))
    sent = {k: v for k, v in sent.items() if v >= cutoff}
    with open(path, "w") as fh:
        json.dump(sent, fh)
    return False


def handle_event(event):
    name = event.get("event_name")
    task = (event.get("data") or {}).get("task") or {}
    if not task or task.get("done"):
        return "ignored"
    due = parse_iso(task.get("due_date"))
    ident = task.get("identifier")
    if name == "task.reminder.fired":
        key = "rem:%s:%s" % (task.get("id"), task.get("due_date"))
        text = "⏰ %s · %s · %s %s" % (ident, task.get("title"), WORDS["due"], fmt_due(due) or WORDS["soon"])
    elif name == "task.overdue":
        key = "over:%s:%s" % (task.get("id"), task.get("due_date"))
        text = WORDS["overdue"] % (ident, task.get("title"), fmt_due(due))
    else:
        return "ignored"
    if seen_before(key):
        return "duplicate"
    ok, detail = send_signal(text)
    log_event("reminder_sent" if ok else "reminder_failed", task, {"detail": "" if ok else detail})
    return "sent" if ok else "send failed"


class Handler(http.server.BaseHTTPRequestHandler):
    def _reply(self, code, text):
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._reply(200 if self.path == "/health" else 404, "ok" if self.path == "/health" else "not found")

    def do_POST(self):
        if self.path != "/hooks/vikunja":
            return self._reply(404, "not found")
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        want = hmac.new(vk.read_secret("webhook.secret").encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want, self.headers.get("X-Vikunja-Signature", "")):
            return self._reply(401, "bad signature")
        try:
            result = handle_event(json.loads(body))
        except Exception as err:  # keep serving; the failure is logged
            result = "error: %s" % err
        sys.stderr.write("%s %s\n" % (iso(now()), result))
        self._reply(200, result)

    def log_message(self, *args):
        pass


def cmd_serve(args):
    srv = http.server.ThreadingHTTPServer(LISTEN, Handler)
    sys.stderr.write("%s gateway listening on %s:%d\n" % (iso(now()), LISTEN[0], LISTEN[1]))
    srv.serve_forever()


# ---------- entry ----------

CROWDED = int(os.environ.get("ATRIUM_CROWDED_DAY", "5"))


def main():
    ap = argparse.ArgumentParser(prog="atrium-commit")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add")
    a.add_argument("--title", required=True)
    a.add_argument("--zone", required=True, choices=list(vk.ZONES))
    a.add_argument("--due")
    a.add_argument("--counterpart")
    a.add_argument("--source", default="signal")
    a.add_argument("--original")
    a.add_argument("--repeat", choices=list(REPEATS))
    a.add_argument("--priority", type=int, choices=sorted(PRIORITY), help="1 is the most urgent")
    a.add_argument("--label", action="append", default=[], help='extra label, e.g. "nature:sox-control"')
    a.set_defaults(fn=cmd_add)
    l = sub.add_parser("list")
    l.add_argument("--zone", choices=list(vk.ZONES))
    l.add_argument("--today", action="store_true")
    l.set_defaults(fn=cmd_list)
    for name, fn in (("done", cmd_done), ("cancel", lambda x: cmd_done(x, cancelled=True)), ("show", cmd_show)):
        p = sub.add_parser(name)
        p.add_argument("id")
        p.set_defaults(fn=fn)
    c = sub.add_parser("change")
    c.add_argument("id")
    c.add_argument("--due")
    c.add_argument("--title")
    c.add_argument("--zone", choices=list(vk.ZONES))
    c.add_argument("--priority", type=int, choices=sorted(PRIORITY))
    c.set_defaults(fn=cmd_change)
    sub.add_parser("export").set_defaults(fn=cmd_export)
    s = sub.add_parser("serve")
    s.set_defaults(fn=cmd_serve)
    args = ap.parse_args()
    try:
        args.fn(args)
    except vk.ApiError as err:
        fail(str(err))
    except ValueError as err:
        fail("bad value: %s" % err)


if __name__ == "__main__":
    main()
