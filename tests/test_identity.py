"""The identity check with tokens signed here by a throwaway RSA key (needs the openssl command)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolation  # noqa: E402,F401  (must come first)
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "identity"))
TMP = tempfile.mkdtemp(prefix="identity-test-")
os.environ["ATRIUM_HOME"] = TMP
os.environ["ATRIUM_PEOPLE"] = os.path.join(TMP, "people.json")
import atrium_identity as ident  # noqa: E402

TEAM = "example-team.cloudflareaccess.com"
OPENSSL = shutil.which("openssl")


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


@unittest.skipUnless(OPENSSL, "openssl is not installed")
class Tokens(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = os.path.join(TMP, "key.pem")
        subprocess.run([OPENSSL, "genrsa", "-out", cls.key, "2048"], check=True, capture_output=True)
        out = subprocess.run([OPENSSL, "rsa", "-in", cls.key, "-noout", "-modulus"], check=True,
                             capture_output=True, text=True).stdout
        cls.n = int(out.strip().split("=", 1)[1], 16)
        cls.other = os.path.join(TMP, "other.pem")
        subprocess.run([OPENSSL, "genrsa", "-out", cls.other, "2048"], check=True, capture_output=True)

    def setUp(self):
        # another test module may point the shared module at its own registry
        ident.REGISTRY = os.environ["ATRIUM_PEOPLE"] = os.path.join(TMP, "people.json")
        ident._registry["mtime"] = None
        ident.STATE = os.path.join(TMP, "identity")
        ident._keys.update(at=0.0, by_kid={}, missed=0.0)
        self.fetches = 0
        self.write({"team_domain": TEAM, "mode": "observe", "audiences": {},
                    "people": [{"id": "alex", "name": "Alex", "role": "owner", "emails": ["Alex@Example.com"]},
                               {"id": "sam", "name": "Sam", "role": "member", "emails": ["sam@example.com"]}]})
        seen = os.path.join(TMP, "identity", "seen.json")
        if os.path.exists(seen):
            os.remove(seen)

    def write(self, data):
        with open(os.environ["ATRIUM_PEOPLE"], "w") as fh:
            json.dump(data, fh)
        os.utime(os.environ["ATRIUM_PEOPLE"], (time.time() + 1, time.time() + 1 + len(json.dumps(data)) % 7))
        ident._registry["mtime"] = None

    def fetch(self, team):
        self.fetches += 1
        return {"k1": (self.n, 65537)}

    def token(self, key=None, alg="RS256", kid="k1", **claims):
        now = int(time.time())
        body = dict({"iss": "https://" + TEAM, "aud": ["aud-home"], "email": "alex@example.com",
                     "exp": now + 600, "nbf": now - 5, "iat": now - 5, "type": "app"}, **claims)
        head = b64(json.dumps({"alg": alg, "kid": kid}).encode())
        payload = b64(json.dumps(body).encode())
        signed = subprocess.run([OPENSSL, "dgst", "-sha256", "-sign", key or self.key],
                                input=(head + "." + payload).encode(), check=True, capture_output=True).stdout
        return head + "." + payload + "." + b64(signed)

    def visit(self, token, service="home"):
        return ident.identify({ident.HEADER: token} if token else {}, service, fetch=self.fetch)

    def test_a_valid_token_names_the_person(self):
        v = self.visit(self.token())
        self.assertEqual((v["status"], v["person"]["id"]), ("known", "alex"))
        self.assertEqual(ident.public(v), {"status": "known", "id": "alex", "name": "Alex", "role": "owner"})

    def test_bad_tokens_are_invalid(self):
        cases = {
            "signature": self.token(key=self.other),
            "issuer": self.token(iss="https://someone-else.cloudflareaccess.com"),
            "expired": self.token(exp=int(time.time()) - 3600),
            "not yet valid": self.token(nbf=int(time.time()) + 3600),
            "algorithm": self.token(alg="HS256"),
            "malformed": "not.a.token.at.all",
        }
        for reason, token in cases.items():
            v = self.visit(token)
            self.assertEqual((v["status"], v["reason"]), ("invalid", reason), reason)

    def test_a_tampered_payload_fails(self):
        head, body, sig = self.token().split(".")
        forged = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        forged["email"] = "sam@example.com"
        v = self.visit(".".join([head, b64(json.dumps(forged).encode()), sig]))
        self.assertEqual((v["status"], v["reason"]), ("invalid", "signature"))

    def test_audience_is_checked_once_configured(self):
        self.write({"team_domain": TEAM, "audiences": {"home": ["aud-home"]},
                    "people": [{"id": "alex", "emails": ["alex@example.com"]}]})
        self.assertEqual(self.visit(self.token())["status"], "known")
        self.assertEqual(self.visit(self.token(aud=["aud-board"]))["reason"], "audience")

    def test_unknown_email_is_remembered_privately(self):
        v = self.visit(self.token(email="stranger@example.com", aud="aud-x"))
        self.assertEqual(v["status"], "unknown")
        path = os.path.join(TMP, "identity", "seen.json")
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        self.assertEqual(json.load(open(path))["stranger@example.com"]["services"]["home"], ["aud-x"])

    def test_no_token_and_service_tokens(self):
        self.assertEqual(self.visit(None)["status"], "anonymous")
        v = self.visit(self.token(email=None, common_name="robot"))
        self.assertEqual((v["status"], v["person"]), ("unknown", None))

    def test_observe_lets_everyone_in_enforce_does_not(self):
        lines = []
        v, ok = ident.gate({}, "home", log=lines.append, fetch=self.fetch)
        self.assertTrue(ok)
        self.assertEqual(lines, ["identity home: anonymous (no token)"])
        self.write({"team_domain": TEAM, "mode": "enforce", "people": [{"id": "alex", "emails": ["alex@example.com"]}]})
        self.assertFalse(ident.gate({}, "home", fetch=self.fetch)[1])
        self.assertFalse(ident.gate({ident.HEADER: self.token(email="x@example.com")}, "home", fetch=self.fetch)[1])
        self.assertTrue(ident.gate({ident.HEADER: self.token()}, "home", fetch=self.fetch)[1])

    def test_keys_are_cached_and_an_unknown_kid_does_not_hammer(self):
        for _ in range(3):
            self.visit(self.token())
        self.assertEqual(self.fetches, 1)
        self.assertEqual(self.visit(self.token(kid="k9"))["reason"], "signature")
        self.visit(self.token(kid="k9"))
        self.assertEqual(self.fetches, 2)

    def test_whose_data_a_page_shows(self):
        self.assertEqual(ident.viewer(self.visit(self.token()))["id"], "alex")
        self.assertEqual(ident.viewer(self.visit(self.token(email="sam@example.com")))["id"], "sam")
        self.assertEqual(ident.viewer(self.visit(None))["id"], "alex")          # only from the Mac mini itself
        self.assertIsNone(ident.viewer(self.visit(self.token(email="stranger@example.com"))))
        self.assertIsNone(ident.viewer(self.visit(self.token(key=self.other))))

    def test_logs_never_carry_the_email(self):
        lines = []
        ident.gate({ident.HEADER: self.token(email="stranger@example.com")}, "home", log=lines.append, fetch=self.fetch)
        self.assertTrue(lines and all("@" not in line for line in lines))


if __name__ == "__main__":
    unittest.main()
