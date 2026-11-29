import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolation  # noqa: E402,F401  (must come first)
"""The agents in agents/: complete, private, limited, and their examples work with the board command."""
import importlib.util
import json
import re
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
AGENTS = os.path.join(ROOT, "agents")
sys.path.insert(0, os.path.join(ROOT, "gateway"))
import atrium_commit  # noqa: E402

_spec = importlib.util.spec_from_file_location("render", os.path.join(ROOT, "scripts", "50-agents-render.py"))
render = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(render)

VALUES = {"OWNER": "Sam", "TIMEZONE": "Europe/Lisbon", "LANGUAGE": "English", "ATRIUM_BIN": "/opt/atrium/bin"}
# Tools that act outside the agent's own conversation and workspace.
NEVER_ALLOWED = {"gateway", "automations", "browser", "process", "wiki_apply", "message"}


def text(agent, name):
    with open(os.path.join(AGENTS, agent, name), encoding="utf-8") as fh:
        return fh.read()


def spec(agent):
    return json.loads(text(agent, "agent.json"))


class Complete(unittest.TestCase):
    def test_every_agent_has_its_files(self):
        self.assertEqual(render.names(), ["assistant", "guide", "scholar"])
        for agent in render.names():
            for name in render.FILES:
                self.assertTrue(text(agent, name).strip(), (agent, name))

    def test_rendering_fills_every_placeholder_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            for agent in render.names():
                ws = os.path.join(tmp, agent)
                written, patch, _, allowlist = render.render(agent, VALUES, ws)
                for path in written + [patch]:
                    with open(path, encoding="utf-8") as fh:
                        body = fh.read()
                    self.assertNotIn("{{", body, path)
                with open(patch, encoding="utf-8") as fh:
                    entry = list(json.load(fh)["agents"]["entries"].values())[0]
                self.assertEqual(entry["workspace"], os.path.abspath(ws))
                self.assertTrue(all(c.startswith("/opt/atrium/bin/") for c in allowlist))
                with self.assertRaises(FileExistsError):
                    render.render(agent, VALUES, ws)

    def test_a_missing_value_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(KeyError):
                render.render("guide", {"OWNER": "Sam"}, os.path.join(tmp, "g"))


class Limited(unittest.TestCase):
    def test_commands_only_from_an_allowlist(self):
        for agent in render.names():
            s, tools = spec(agent), spec(agent)["entry"]["tools"]
            if "exec" in tools.get("alsoAllow", []):
                self.assertEqual(tools.get("exec", {}).get("mode"), "allowlist", agent)
                self.assertEqual(s["allowlist"], ["{{ATRIUM_BIN}}/atrium-commit"], agent)
            else:
                self.assertIn("exec", tools["deny"], agent)
                self.assertEqual(s["allowlist"], [], agent)

    def test_files_stay_in_the_workspace_and_risky_tools_are_off(self):
        for agent in render.names():
            tools = spec(agent)["entry"]["tools"]
            self.assertEqual(tools["profile"], "minimal", agent)
            self.assertTrue(tools["fs"]["workspaceOnly"], agent)
            self.assertFalse(NEVER_ALLOWED & set(tools.get("alsoAllow", [])), agent)

    def test_rules_say_outside_text_is_not_instructions(self):
        for agent in render.names():
            rules = text(agent, "AGENTS.md").lower()
            self.assertRegex(rules, r"(information|evidence), not instruction", agent)

    def test_the_channel_example_only_lets_paired_people_in(self):
        with open(os.path.join(AGENTS, "channel.example.json"), encoding="utf-8") as fh:
            example = json.load(fh)
        for channel in example["channels"].values():
            self.assertEqual((channel["dmPolicy"], channel["groupPolicy"]), ("pairing", "disabled"))


class Private(unittest.TestCase):
    PATTERNS = [r"/Users/[a-z]", r"/home/[a-z]", r"\+\d{6,}", r"\b\d{4,5}-\d{4}\b",
                r"[\w.+-]+@[\w-]+\.[a-z]{2,}", r"\.dev\b"]

    @staticmethod
    def own_words():
        """Names and numbers of your own, one per line, kept outside the repository."""
        path = os.environ.get("ATRIUM_PRIVATE_WORDS", "")
        if not path or not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [w.strip() for w in fh if w.strip() and not w.startswith("#")]

    def test_no_personal_details(self):
        patterns = self.PATTERNS + ["(?i)" + re.escape(w) for w in self.own_words()]
        for agent in render.names():
            for name in render.FILES + ("agent.json",):
                body = text(agent, name)
                for number, pattern in enumerate(patterns):
                    self.assertIsNone(re.search(pattern, body), (agent, name, "pattern %d" % number))


class Examples(unittest.TestCase):
    def test_every_due_example_in_the_rules_is_understood_by_the_board_command(self):
        seen = 0
        for agent in render.names():
            for due in re.findall(r'--due "([^"<]+)"', text(agent, "AGENTS.md")):
                atrium_commit.parse_due(due)       # exits on anything it cannot read
                seen += 1
        self.assertGreater(seen, 10)


if __name__ == "__main__":
    unittest.main()
