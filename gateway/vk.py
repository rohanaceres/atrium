"""Minimal Vikunja API client and shared paths. Standard library only (Python 3.9+)."""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

ATRIUM_HOME = os.path.expanduser(os.environ.get("ATRIUM_HOME", "~/.atrium"))
VIKUNJA_HOME = os.path.join(ATRIUM_HOME, "vikunja")
SECRETS = os.path.join(VIKUNJA_HOME, "secrets")
GATEWAY_HOME = os.path.join(ATRIUM_HOME, "gateway")
BASE = os.environ.get("VIKUNJA_API", "http://127.0.0.1:3456/api/v1")

ZONES = {"work": "Work", "career": "Career", "personal": "Personal"}
# Identifiers are unique across one board, so a second person's projects carry a prefix
# (ATRIUM_ID_PREFIX=L gives LWORK, LCAR, LPER).
_PREFIX = os.environ.get("ATRIUM_ID_PREFIX", "")
IDENTIFIERS = {"work": _PREFIX + "WORK", "career": _PREFIX + "CAR", "personal": _PREFIX + "PER"}
BUCKETS = ["Inbox", "To do", "Doing", "Waiting", "Done"]
DEFAULT_BUCKET = "To do"
DONE_BUCKET = "Done"


class ApiError(Exception):
    def __init__(self, code, body):
        super().__init__("Vikunja API %s: %s" % (code, body[:300]))
        self.code = code
        self.body = body


def read_secret(name):
    with open(os.path.join(SECRETS, name)) as fh:
        return fh.read().strip()


def write_secret(name, value):
    os.makedirs(SECRETS, mode=0o700, exist_ok=True)
    path = os.path.join(SECRETS, name)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(value + "\n")
    return path


def has_secret(name):
    return os.path.exists(os.path.join(SECRETS, name))


class Client:
    def __init__(self, token=None):
        self.token = token

    def call(self, method, path, body=None, query=None):
        url = BASE + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        data = json.dumps(body).encode() if body is not None else None
        # Vikunja on SQLite answers 500 ("database is locked") when a write lands
        # while it is still finishing the previous one. Those writes did not
        # happen, so retrying is safe.
        for attempt in range(5):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                raw = urllib.request.urlopen(req, timeout=15).read()
                return json.loads(raw) if raw else None
            except urllib.error.HTTPError as err:
                text = err.read().decode("utf-8", "replace")
                if err.code != 500 or attempt == 4:
                    raise ApiError(err.code, text)
                time.sleep(0.4 * (attempt + 1))

    def get(self, path, **query):
        return self.call("GET", path, query=query or None)

    def all_pages(self, path, **query):
        out, page = [], 1
        while True:
            chunk = self.call("GET", path, query=dict(query, page=page, per_page=50)) or []
            out.extend(chunk)
            if len(chunk) < 50:
                return out
            page += 1

    @classmethod
    def login(cls, username, password):
        token = cls().call("POST", "/login", {"username": username, "password": password})["token"]
        return cls(token)

    @classmethod
    def from_secret(cls, name):
        return cls(read_secret(name))
