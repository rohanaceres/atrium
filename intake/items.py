"""Structured items: a caller that already knows the title, due date and priority.

An agent with a strong model of its own (the work-side intake agent) does the
reading and the judging; it sends the result as fields and no local model runs.
This module checks the fields, writes through atrium-commit, changes an item
later (escalate, resolve) and sends the rare alert to a Signal group.
"""
import json
import re
import subprocess
import time
import urllib.request

ZONES = ("work", "career", "personal")
FIELDS = {"title", "zone", "due", "priority", "tier", "nature", "requester", "alert", "alert_only",
          "waiting_on"}
CHANGES = {"due", "priority", "resolved", "alert", "by"}
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,29}$")
ALERTS_PER_HOUR = 6
_alerts = []


class Bad(Exception):
    """A field the caller must fix; the text is safe to return."""


def _text(value, name, low, high):
    if not isinstance(value, str) or not low <= len(" ".join(value.split())) <= high:
        raise Bad("%s must be a string of %d to %d characters" % (name, low, high))
    return " ".join(value.split())


def _level(value, name, high):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= high:
        raise Bad("%s must be a number from 1 to %d" % (name, high))
    return value


def clean_item(item, zones=None):
    """Validated copy of a new item. zones: what the key may write to (None: all)."""
    if not isinstance(item, dict):
        raise Bad("item must be an object")
    if set(item) - FIELDS:
        raise Bad("item fields are: " + ", ".join(sorted(FIELDS)))
    allowed = list(zones or ZONES)
    out = {"title": _text(item.get("title"), "item.title", 3, 140),
           "zone": item.get("zone", allowed[0] if zones else "work")}
    if out["zone"] not in allowed:
        raise Bad("item.zone must be one of: " + ", ".join(allowed))
    if item.get("due") is not None:
        out["due"] = _text(item["due"], "item.due", 4, 40)
    if item.get("priority") is not None:      # a client may use 5; the board's lowest is 4
        out["priority"] = min(4, _level(item["priority"], "item.priority", 5))
    if item.get("tier") is not None:
        out["tier"] = _level(item["tier"], "item.tier", 5)
    if item.get("nature") is not None:
        if not isinstance(item["nature"], str) or not SLUG_RE.match(item["nature"]):
            raise Bad("item.nature must be a short slug like sox-control")
        out["nature"] = item["nature"]
    if item.get("requester") is not None:
        out["requester"] = _text(item["requester"], "item.requester", 1, 60)
    for flag in ("alert", "alert_only", "waiting_on"):
        if item.get(flag) is not None:
            if not isinstance(item[flag], bool):
                raise Bad("item.%s must be true or false" % flag)
            out[flag] = item[flag]
    if out.get("waiting_on") and out.get("alert_only"):
        raise Bad("item.waiting_on and item.alert_only cannot both be true")
    return out


def clean_change(body):
    if not isinstance(body, dict) or not body or set(body) - CHANGES:
        raise Bad("for a finished request send any of: " + ", ".join(sorted(CHANGES)))
    out = {}
    if "due" in body:
        out["due"] = _text(body["due"], "due", 4, 40)
    if "priority" in body:
        out["priority"] = min(4, _level(body["priority"], "priority", 5))
    if "by" in body:
        if body["by"] != "owner":
            raise Bad('by can only be "owner": a change the owner made by hand')
        out["by"] = "owner"
    for flag in ("resolved", "alert"):
        if flag in body:
            if not isinstance(body[flag], bool):
                raise Bad("%s must be true or false" % flag)
            out[flag] = body[flag]
    if not (out.get("resolved") or "due" in out or "priority" in out):
        raise Bad("send due, priority or resolved: true")
    return out


def run_commit(cfg, args):
    """Returns (ok, first lines of the command's reply)."""
    try:
        res = subprocess.run([cfg["commit"]] + args, capture_output=True, text=True, timeout=60,
                             stdin=subprocess.DEVNULL)
    except (OSError, KeyError, subprocess.TimeoutExpired) as err:
        return False, "the commitment command did not run (%s)" % type(err).__name__
    out = res.stdout.strip()
    if res.returncode != 0 or not out:
        return False, out or "the commitment command failed"
    return True, out


def add(item, prompt, client, cfg):
    if item.get("alert_only"):      # a ping and nothing on the board: incidents, monitoring alerts
        line = alert(alert_text(item, item["title"]), cfg)
        return line == "ALERT sent", line
    args = ["add", "--title", item["title"], "--zone", item["zone"], "--original", prompt,
            "--source", "api-" + client]
    if item.get("due"):
        args += ["--due", item["due"]]
    if item.get("priority"):
        args += ["--priority", str(item["priority"])]
    if item.get("requester"):
        args += ["--counterpart", item["requester"]]
    if item.get("nature"):
        args += ["--label", "nature:" + item["nature"]]
    if item.get("tier"):
        args += ["--label", "tier:%d" % item["tier"]]
    if item.get("waiting_on"):      # something promised to the owner: the requester owes it
        args += ["--label", "waiting"]
    ok, text = run_commit(cfg, args)
    if ok and item.get("alert"):
        text += "\n" + alert(alert_text(item, text), cfg)
    return ok, text


def change(ident, fields, title, cfg):
    """Escalate (due, priority) or resolve an item this caller created."""
    lines = []
    if fields.get("resolved"):
        ok, text = run_commit(cfg, ["done", ident])
        return ok, text
    args = ["change", ident]
    if "due" in fields:
        args += ["--due", fields["due"]]
    if "priority" in fields:
        args += ["--priority", str(fields["priority"])]
    ok, text = run_commit(cfg, args)
    lines.append(text)
    if ok and fields.get("alert"):
        lines.append(alert("Escalated\n" + text, cfg))
    return ok, "\n".join(lines)


def alert_text(item, reply):
    head = [x for x in ("P%d" % item["priority"] if item.get("priority") else "",
                        (item.get("nature") or "").replace("-", " "),
                        "tier %d" % item["tier"] if item.get("tier") else "",
                        item.get("requester") or "") if x]
    return " · ".join(head) + "\n" + reply.splitlines()[0]


def alert(text, cfg):
    """One message to the Signal alerts group. Returns a line for the request's result."""
    group = cfg.get("alert_group")
    if not group:
        return "ALERT not sent: no alert group is configured"
    cutoff = time.time() - 3600
    _alerts[:] = [t for t in _alerts if t > cutoff]
    if len(_alerts) >= ALERTS_PER_HOUR:
        return "ALERT not sent: %d alerts already went out this hour" % ALERTS_PER_HOUR
    body = {"jsonrpc": "2.0", "id": 1, "method": "send", "params": {"groupId": group, "message": text}}
    req = urllib.request.Request(cfg.get("signal_rpc", "http://127.0.0.1:8080/api/v1/rpc"),
                                 data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            if "error" in json.loads(res.read()):
                return "ALERT not sent: Signal refused it"
    except Exception as err:
        return "ALERT not sent: %s" % type(err).__name__
    _alerts.append(time.time())
    return "ALERT sent"
