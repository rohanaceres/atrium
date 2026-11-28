#!/usr/bin/python3
"""Create the commitments model in Vikunja. Safe to re-run.

- API tokens for `alex` (admin, used by setup) and `assistant` (tasks only)
- Projects Work / Career / Personal, shared with assistant (read and write)
- Kanban columns: Inbox, To do, Doing, Waiting, Done
- Project webhooks that send reminder and overdue events to the local gateway
"""
import os
import secrets as pysecrets
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import vk  # noqa: E402

# The board's owner (a person) and its bot (the assistant). Another stack names its own.
OWNER_USER = os.environ.get("ATRIUM_OWNER_USER", "alex")
BOT_USER = os.environ.get("ATRIUM_BOT_USER", "assistant")
HOOK_URL = os.environ.get("ATRIUM_HOOK_URL", "http://127.0.0.1:3460/hooks/vikunja")
HOOK_EVENTS = ["task.reminder.fired", "task.overdue"]
FAR_FUTURE = "2046-01-01T00:00:00Z"


def say(msg):
    print("==> " + msg)


def ensure_token(user, secret_name, title, pick):
    """Create a long-lived API token for `user` unless one is already saved."""
    if vk.has_secret(secret_name):
        return vk.Client.from_secret(secret_name)
    session = vk.Client.login(user, vk.read_secret(user + ".initial-password"))
    routes = session.get("/routes")
    perms = {}
    for group, actions in routes.items():
        chosen = [a for a in actions if pick(group, a, actions[a])]
        if chosen:
            perms[group] = chosen
    tok = session.call("PUT", "/tokens", {"title": title, "permissions": perms, "expires_at": FAR_FUTURE})
    vk.write_secret(secret_name, tok["token"])
    say("API token '%s' created for %s (%d permission groups)" % (title, user, len(perms)))
    return vk.Client(tok["token"])


def admin_pick(group, action, route):
    return True


def assistant_pick(group, action, route):
    path = route.get("path", "") if isinstance(route, dict) else ""
    if group in ("tasks", "tasks_assignees", "tasks_labels", "tasks_comments", "labels"):
        return "permanent" not in action and "deleted_delete" not in action
    if group in ("projects", "projects_views"):
        return action.startswith("read")
    if "buckets" in path or group == "projects_views_tasks":
        return route.get("method") in ("GET", "POST") if isinstance(route, dict) else False
    if group == "projects_users":
        return action.startswith("read")
    return False


def ensure_projects(admin):
    existing = {p["title"]: p for p in admin.all_pages("/projects")}
    out = {}
    for zone, title in vk.ZONES.items():
        proj = existing.get(title)
        if not proj:
            proj = admin.call("PUT", "/projects", {"title": title, "identifier": vk.IDENTIFIERS[zone]})
            say("Project created: %s (%s)" % (title, vk.IDENTIFIERS[zone]))
        out[zone] = proj
    return out


def ensure_share(admin, proj, username):
    users = admin.get("/projects/%d/users" % proj["id"]) or []
    if any(u.get("username") == username for u in users):
        return
    admin.call("PUT", "/projects/%d/users" % proj["id"], {"username": username, "permission": 1})
    say("Shared %s with %s (read and write)" % (proj["title"], username))


def ensure_buckets(admin, proj):
    pid = proj["id"]
    views = admin.get("/projects/%d/views" % pid)
    view = [v for v in views if v["view_kind"] == "kanban"][0]
    vid = view["id"]
    buckets = admin.get("/projects/%d/views/%d/buckets" % (pid, vid))
    by_title = {b["title"]: b for b in buckets}
    # Vikunja's default first column is "To-Do"; rename it rather than add a twin.
    if "To-Do" in by_title and "To do" not in by_title:
        b = by_title.pop("To-Do")
        b["title"] = "To do"
        admin.call("POST", "/projects/%d/views/%d/buckets/%d" % (pid, vid, b["id"]), b)
        by_title["To do"] = b
    for title in vk.BUCKETS:
        if title not in by_title:
            by_title[title] = admin.call("PUT", "/projects/%d/views/%d/buckets" % (pid, vid), {"title": title})
    for pos, title in enumerate(vk.BUCKETS, start=1):
        b = by_title[title]
        want = pos * 65536
        if b.get("position") != want:
            b["position"] = want
            admin.call("POST", "/projects/%d/views/%d/buckets/%d" % (pid, vid, b["id"]), b)
    want_default, want_done = by_title[vk.DEFAULT_BUCKET]["id"], by_title[vk.DONE_BUCKET]["id"]
    if view.get("default_bucket_id") != want_default or view.get("done_bucket_id") != want_done:
        view["default_bucket_id"], view["done_bucket_id"] = want_default, want_done
        admin.call("POST", "/projects/%d/views/%d" % (pid, vid), view)
    say("%s columns: %s" % (proj["title"], ", ".join(vk.BUCKETS)))


def ensure_webhook(admin, proj, secret):
    pid = proj["id"]
    hooks = admin.get("/projects/%d/webhooks" % pid) or []
    if any(h.get("target_url") == HOOK_URL for h in hooks):
        return
    admin.call("PUT", "/projects/%d/webhooks" % pid,
               {"target_url": HOOK_URL, "events": HOOK_EVENTS, "secret": secret})
    say("Webhook added on %s -> %s" % (proj["title"], HOOK_URL))


def main():
    admin = ensure_token(OWNER_USER, "owner-admin.token", "atrium-setup", admin_pick)
    ensure_token(BOT_USER, "assistant.token", "atrium-gateway", assistant_pick)
    if not vk.has_secret("webhook.secret"):
        vk.write_secret("webhook.secret", pysecrets.token_hex(32))
    secret = vk.read_secret("webhook.secret")
    for zone, proj in ensure_projects(admin).items():
        ensure_share(admin, proj, BOT_USER)
        ensure_buckets(admin, proj)
        ensure_webhook(admin, proj, secret)
    say("Model ready")


if __name__ == "__main__":
    main()
