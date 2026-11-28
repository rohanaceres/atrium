"""Capture fast path: a short prompt to a small local model, then code.

The model only fills a form (is this a commitment, title, zone, day, time).
Everything else is code: validation, the due date, and the write through
atrium-commit. Anything the form cannot express goes back to the caller,
which hands the prompt to the assistant instead.
"""
import datetime as dt
import json
import re
import subprocess
import unicodedata
import urllib.request

ZONES = ("work", "career", "personal")
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DAY_WORDS = dict(zip(DAYS, ("segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo")))
DAY_WORDS.update({"today": "hoje", "tomorrow": "amanha", "day_after_tomorrow": "depois de amanha"})
# What the owner may write for each day; the day sent to the command must be backed by one of these.
SPOKEN = {d: (d, DAY_WORDS[d]) for d in DAYS}
SPOKEN.update({"today": ("today", "tonight", "hoje"), "tomorrow": ("tomorrow", "amanha"),
               "day_after_tomorrow": ("day after tomorrow", "depois de amanha")})
OFFSET_RE = re.compile(r"\b(in|em|daqui a?)\s+(\d+|an?|uma?|meia)\s*(min|hour|hora|h\b)")
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
DEFAULT_TIME = "18:00"

SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["commitment", "other"]},
        "title": {"type": "string"},
        "zone": {"type": "string", "enum": list(ZONES)},
        "day": {"type": "string", "enum": ["none", "today", "tomorrow", "day_after_tomorrow",
                                           "month_day", "month_end"] + list(DAYS)},
        "month_day": {"type": "integer"},
        "month": {"type": "integer"},
        "time": {"type": "string"},
        "repeat": {"type": "string", "enum": ["none", "daily", "weekly", "monthly"]},
        "counterpart": {"type": "string"},
    },
    "required": ["kind", "title", "zone", "day", "month_day", "month", "time", "repeat", "counterpart"],
}

SYSTEM = """You file one message from the owner, or from an agent working for them, into their commitment list. Fill the form; do not answer the message. Copy what the message says; never work out dates.

kind: "commitment" for one new thing to do, deliver, attend or remember. "other" for a question, for anything about an existing item (mark as done, cancel, move, change, list), for more than one task, for a time like "in 14 minutes", or anything unclear.
title: the task, short, in the language of the message, without the deadline words.
zone: "work" for their job (team, projects, documents, meetings, reviews, vendors, hiring). "career" for their own growth (promotion, courses, mentoring, CV, networking). "personal" for health, home, family, money, errands.
day: only what the message says. A weekday name in the message -> that weekday, also for "next Friday", "sexta que vem", "toda sexta". hoje/today -> "today". amanhã/tomorrow -> "tomorrow". depois de amanhã -> "day_after_tomorrow". A numbered day (dia 30, 5 de dezembro, Dec 5) -> "month_day". fim do mês / end of the month -> "month_end". No day in the message -> "none".
month_day: the number when day is "month_day", else 0. month: 1-12 if a month is named, else 0.
time: 24-hour HH:MM. The time given, else: 18:00 for a deadline (by, until, até), 09:00 for morning/manhã, 14:00 for afternoon/tarde, 21:00 for night/noite, otherwise 09:00. "" when day is "none".
repeat: "daily" (every day, todo dia), "weekly" (every Friday, toda sexta), "monthly" (todo mês), else "none".
counterpart: the person the task is with or for, if named, else "".

Examples:
"Enviar proposta pro Lucas até terça" -> commitment, "Enviar proposta", work, tuesday, 18:00, counterpart Lucas
"Trocar filtro de água" -> commitment, personal, day none, time ""
"Pagar aluguel todo mês dia 10" -> commitment, personal, month_day 10, 18:00, monthly
"Mark the roadmap item as done" -> other
"Call the bank back in 14 minutes" -> other"""


def schema_for(zones):
    """The form, with the zone choice narrowed to what the key may write to."""
    if not zones:
        return SCHEMA
    props = dict(SCHEMA["properties"], zone={"type": "string", "enum": list(zones)})
    return dict(SCHEMA, properties=props)


class Unfit(Exception):
    """The message is not a plain capture, or the form came back unusable."""


def ask_model(prompt, model, url, options=None, zones=None, limit=300):
    body = {
        "model": model,
        "stream": False,
        "think": False,
        "format": schema_for(zones),
        "keep_alive": "24h",
        # A model already loaded for another agent must get that agent's num_ctx and
        # num_batch here, or Ollama reloads it on every switch.
        "options": dict({"num_ctx": 4096}, **(options or {}), temperature=0, num_predict=300),
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": prompt},
        ],
    }
    req = urllib.request.Request(url.rstrip("/") + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=limit) as res:
            data = json.loads(res.read())
        return json.loads(data["message"]["content"])
    except Exception as err:  # network, model missing, unreadable JSON: all mean "not this way"
        raise Unfit("capture model gave no usable form: %s" % type(err).__name__)


def flat(text):
    out = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", out.replace("-feira", ""))


def days_named(prompt):
    """The days the owner's words name, in code: the model's pick has to agree with this."""
    text = flat(prompt)
    for longer in SPOKEN["day_after_tomorrow"]:
        if longer in text:
            text = text.replace(longer, " ")
            return ["day_after_tomorrow"] + days_named(text)
    return [day for day, words in SPOKEN.items()
            if any(re.search(r"\b%s(s|'s)?\b" % w, text) for w in words)]


def month_date(number, month, time, end=False):
    """Next time that day of the month comes round, as local ISO 8601."""
    now = dt.datetime.now().astimezone()
    hour, minute = int(time[:2]), int(time[3:])
    year, mon = now.year, month or now.month
    for _ in range(14):
        try:
            if end:
                first_next = dt.date(year + mon // 12, mon % 12 + 1, 1)
                number = (first_next - dt.timedelta(days=1)).day
            due = dt.datetime(year, mon, number, hour, minute).astimezone()
            if due > now:
                return due.isoformat(timespec="seconds")
        except ValueError:
            if month:
                raise Unfit("that day does not exist")
        if month:
            year += 1
        else:
            year, mon = year + mon // 12, mon % 12 + 1
    raise Unfit("numbered date not readable")


def to_args(form, prompt, zones=None):
    """Form -> atrium-commit arguments. Raises Unfit on anything not plainly valid."""
    if not isinstance(form, dict) or form.get("kind") != "commitment":
        raise Unfit("not a plain commitment")
    if OFFSET_RE.search(flat(prompt)):
        raise Unfit("clock offset")
    title = " ".join(str(form.get("title") or "").split())
    if not 3 <= len(title) <= 140:
        raise Unfit("title missing or too long")
    if form.get("zone") not in (zones or ZONES):
        raise Unfit("zone not allowed for this key")
    args = ["--title", title, "--zone", form["zone"], "--original", prompt]
    day, time = form.get("day") or "none", (form.get("time") or "").strip()
    repeat = form.get("repeat") or "none"
    if repeat not in ("none", "daily", "weekly", "monthly"):
        raise Unfit("repeat not readable")
    named = days_named(prompt)
    if day in SPOKEN or day == "none":
        # the owner's words decide the day; the model's pick only has to not contradict them
        if len(named) > 1 and day not in named:
            raise Unfit("more than one day named")
        if named and day not in named:
            day = named[0]
        elif not named:
            day = "today" if repeat == "daily" else "none"
    elif day in ("month_day", "month_end"):
        if named or (day == "month_day" and not re.search(r"\d", prompt)):
            raise Unfit("day not clear")
    else:
        raise Unfit("day not readable")
    if day != "none":
        if not TIME_RE.match(time):
            time = DEFAULT_TIME
        if len(time) == 4:
            time = "0" + time
        if day == "month_end":
            args += ["--due", month_date(0, 0, time, end=True)]
        elif day == "month_day":
            try:
                number, month = int(form.get("month_day") or 0), int(form.get("month") or 0)
            except (TypeError, ValueError):
                raise Unfit("numbered date not readable")
            if not 1 <= number <= 31 or not 0 <= month <= 12:
                raise Unfit("numbered date not readable")
            args += ["--due", month_date(number, month, time)]
        else:
            args += ["--due", "%s %s" % (DAY_WORDS[day], time)]
    if repeat != "none":
        if day == "none":
            raise Unfit("repeat without a first day")
        args += ["--repeat", repeat]
    who = " ".join(str(form.get("counterpart") or "").split())
    if who and len(who) <= 60 and who.lower() in prompt.lower():
        args += ["--counterpart", who]
    return args


def capture(prompt, client, cfg, zones=None):
    """Returns the command's reply text. Raises Unfit when the assistant should take it."""
    form = ask_model(prompt, cfg["capture_model"], cfg.get("ollama", "http://127.0.0.1:11434"),
                     cfg.get("capture_options"), zones)
    args = to_args(form, prompt, zones)
    cmd = [cfg["commit"], "add"] + args + ["--source", "api-" + client]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise Unfit("commit command did not run: %s" % type(err).__name__)
    out = res.stdout.strip()
    if res.returncode != 0 or not out or out.startswith("ERROR"):
        raise Unfit("commit command refused the form")
    return out
