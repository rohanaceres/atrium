"""Who is visiting: the person behind a request that came through Cloudflare Access.

Cloudflare Access signs every request it lets through with a JSON Web Token in the
header Cf-Access-Jwt-Assertion. This module checks that token (RS256 signature against
the team's published keys, issuer, audience, expiry) and looks its email up in the
people registry, ~/.atrium/people.json (mode 600, never in a repository):

  {
    "team_domain": "<team>.cloudflareaccess.com",
    "mode": "observe",                       # observe: never refuse; enforce: refuse unknown visitors
    "audiences": {"home": ["<AUD tag>"]},    # per service; empty list = any audience (observe only)
    "people": [
      {"id": "alex", "name": "Alex", "role": "owner", "emails": ["..."],
       "board_user": "alex", "assistant": "assistant"}
    ]
  }

In observe mode a visitor who cannot be identified is let through and noted, so the
registry can be completed before anything is refused. Emails of visitors who are not
in the registry are kept in ~/.atrium/identity/seen.json (mode 600) for that purpose;
logs carry only a person id or "unknown".

Standard library only (Python 3.9+).
"""
import base64
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.request

ATRIUM_HOME = os.path.expanduser(os.environ.get("ATRIUM_HOME", "~/.atrium"))
REGISTRY = os.environ.get("ATRIUM_PEOPLE", os.path.join(ATRIUM_HOME, "people.json"))
STATE = os.path.join(ATRIUM_HOME, "identity")
HEADER = "Cf-Access-Jwt-Assertion"
LEEWAY = 60                      # seconds of clock difference tolerated
KEYS_TTL = 6 * 3600              # Cloudflare rotates keys every 6 weeks; old ones stay valid a week
_SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")
_lock = threading.Lock()
_keys = {"at": 0.0, "by_kid": {}, "missed": 0.0}
_registry = {"mtime": None, "data": {}}


class Visitor(dict):
    """{"person": {...} or None, "email", "status", "reason"}. status: known | unknown | anonymous | invalid"""

    @property
    def known(self):
        return self.get("status") == "known"


def _b64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def registry():
    try:
        mtime = os.stat(REGISTRY).st_mtime
    except OSError:
        return {}
    with _lock:
        if _registry["mtime"] != mtime:
            try:
                with open(REGISTRY) as fh:
                    _registry["data"] = json.load(fh)
            except (OSError, ValueError):
                _registry["data"] = {}
            _registry["mtime"] = mtime
        return _registry["data"]


def person_for(email):
    email = (email or "").strip().lower()
    for person in registry().get("people") or []:
        if email and email in [str(e).strip().lower() for e in person.get("emails") or []]:
            return person
    return None


def _fetch_keys(team):
    req = urllib.request.Request("https://%s/cdn-cgi/access/certs" % team,
                                 headers={"User-Agent": "atrium-identity/1.0"})
    with urllib.request.urlopen(req, timeout=10) as res:
        data = json.loads(res.read(256 * 1024))
    out = {}
    for key in data.get("keys") or []:
        if key.get("kty") == "RSA" and key.get("kid") and key.get("n") and key.get("e"):
            out[key["kid"]] = (int.from_bytes(_b64(key["n"]), "big"), int.from_bytes(_b64(key["e"]), "big"))
    return out


def key_for(team, kid, fetch=_fetch_keys):
    now = time.time()
    with _lock:
        fresh = now - _keys["at"] < KEYS_TTL
        if kid in _keys["by_kid"] and fresh:
            return _keys["by_kid"][kid]
        if fresh and now - _keys["missed"] < 60:     # an unknown kid: ask Cloudflare at most once a minute
            return None
    try:
        keys = fetch(team)
    except Exception:
        return _keys["by_kid"].get(kid)               # keep using what we had
    with _lock:
        _keys["by_kid"], _keys["at"] = keys, now
        if kid not in keys:
            _keys["missed"] = now
        return keys.get(kid)


def rsa_sha256_ok(n, e, message, signature):
    """RSASSA-PKCS1-v1_5 with SHA-256 (JWT "RS256")."""
    size = (n.bit_length() + 7) // 8
    if len(signature) != size or size < 256:
        return False
    decoded = pow(int.from_bytes(signature, "big"), e, n).to_bytes(size, "big")
    digest = hashlib.sha256(message).digest()
    pad = size - 3 - len(_SHA256_PREFIX) - len(digest)
    if pad < 8:
        return False
    expected = b"\x00\x01" + b"\xff" * pad + b"\x00" + _SHA256_PREFIX + digest
    return hmac.compare_digest(decoded, expected)


def verify(token, team, audiences=None, now=None, fetch=_fetch_keys):
    """The token's claims, or raises ValueError with a short reason."""
    now = time.time() if now is None else now
    try:
        head64, body64, sig64 = token.split(".")
        head, body = json.loads(_b64(head64)), json.loads(_b64(body64))
        signature = _b64(sig64)
    except Exception:
        raise ValueError("malformed")
    if head.get("alg") != "RS256":
        raise ValueError("algorithm")
    key = key_for(team, head.get("kid"), fetch)
    if not key or not rsa_sha256_ok(key[0], key[1], (head64 + "." + body64).encode(), signature):
        raise ValueError("signature")
    if body.get("iss") != "https://" + team:
        raise ValueError("issuer")
    if not isinstance(body.get("exp"), (int, float)) or body["exp"] < now - LEEWAY:
        raise ValueError("expired")
    if isinstance(body.get("nbf"), (int, float)) and body["nbf"] > now + LEEWAY:
        raise ValueError("not yet valid")
    aud = body.get("aud")
    aud = aud if isinstance(aud, list) else [aud]
    if audiences and not set(aud) & set(audiences):
        raise ValueError("audience")
    return body


def _remember(email, service, aud):
    """Unknown or new: keep the email (private file) so the registry can be completed."""
    try:
        os.makedirs(STATE, mode=0o700, exist_ok=True)
        path = os.path.join(STATE, "seen.json")
        try:
            with open(path) as fh:
                seen = json.load(fh)
        except (OSError, ValueError):
            seen = {}
        entry = seen.setdefault(email, {"first": time.strftime("%Y-%m-%dT%H:%M:%S"), "services": {}})
        entry["last"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        entry["services"][service] = sorted(set(entry["services"].get(service, [])) | set(aud))
        tmp = path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(seen, fh, indent=1)
        os.replace(tmp, path)
    except OSError:
        pass


def identify(headers, service, fetch=_fetch_keys):
    """The visitor behind a request. Never raises."""
    reg = registry()
    team = reg.get("team_domain")
    token = headers.get(HEADER) if headers is not None else None
    if not token:
        return Visitor(person=None, email=None, status="anonymous", reason="no token")
    if not team:
        return Visitor(person=None, email=None, status="invalid", reason="no team domain in the registry")
    try:
        claims = verify(token, team, (reg.get("audiences") or {}).get(service), fetch=fetch)
    except ValueError as why:
        return Visitor(person=None, email=None, status="invalid", reason=str(why))
    email = str(claims.get("email") or "").strip().lower()
    if not email:                                   # a service token has no person behind it
        return Visitor(person=None, email=None, status="unknown", reason="no email (service token)")
    aud = claims.get("aud") if isinstance(claims.get("aud"), list) else [claims.get("aud")]
    person = person_for(email)
    if person and (reg.get("audiences") or {}).get(service):
        return Visitor(person=person, email=email, status="known", reason="")
    _remember(email, service, [a for a in aud if a])
    if person:
        return Visitor(person=person, email=email, status="known", reason="")
    return Visitor(person=None, email=email, status="unknown", reason="not in the registry")


def enforcing():
    return registry().get("mode") == "enforce"


def gate(headers, service, log=None, fetch=_fetch_keys):
    """(visitor, allowed). In observe mode everyone is allowed and noted; in enforce mode
    only people in the registry are. `log` gets one short line without any email."""
    visitor = identify(headers, service, fetch=fetch)
    allowed = visitor.known or not enforcing()
    if log and not visitor.known:
        log("identity %s: %s (%s)%s" % (service, visitor["status"], visitor["reason"], "" if allowed else ", refused"))
    return visitor, allowed


def owner():
    for person in registry().get("people") or []:
        if person.get("role") == "owner":
            return person
    return None


def viewer(visitor):
    """The person whose data a page shows: the identified visitor; for a request without any
    token (only possible from the Mac mini itself, since Access signs every request it lets
    through) the owner; nobody for a visitor who could not be identified."""
    if visitor.get("status") == "known":
        return visitor["person"]
    if visitor.get("status") == "anonymous":
        return owner()
    return None


def path_of(person, key):
    value = (person or {}).get(key)
    return os.path.expanduser(value) if isinstance(value, str) and value else None


def public(visitor):
    """What a page may show about the visitor."""
    person = visitor.get("person") or {}
    return {"status": visitor.get("status"), "id": person.get("id"), "name": person.get("name"),
            "role": person.get("role")}
