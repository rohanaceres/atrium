#!/usr/bin/python3
"""Fill in one of the agents in agents/ for your own OpenClaw setup.

  scripts/50-agents-render.py guide --owner Sam --timezone Europe/Lisbon \\
      --workspace ~/.openclaw/workspace

Writes the agent's instruction files into the workspace (never over existing files) and a
settings patch next to it (<workspace>.patch.json). Nothing in your OpenClaw setup changes
until you apply them yourself:

  openclaw config patch --file <workspace>.patch.json --dry-run      # check, then without --dry-run
  openclaw approvals allowlist add --agent <id> <command>             # once per allowed command

The rules are only half of an agent: what it may actually do is set by the patch (tools,
command allowlist, files limited to its workspace). Apply both.
Standard library only (Python 3.9+).
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
AGENTS = os.path.join(HERE, "..", "agents")
FILES = ("AGENTS.md", "SOUL.md", "IDENTITY.md", "USER.md")
PLACEHOLDER = re.compile(r"\{\{([A-Z_]+)\}\}")


def names():
    return sorted(d for d in os.listdir(AGENTS) if os.path.isfile(os.path.join(AGENTS, d, "agent.json")))


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def fill(text, values):
    def one(match):
        key = match.group(1)
        if key not in values:
            raise KeyError(key)
        return values[key]
    return PLACEHOLDER.sub(one, text)


def render(agent, values, workspace, patch_out=None):
    """Write the files and the patch; returns (written files, patch path, agent id, allowlist)."""
    src = os.path.join(AGENTS, agent)
    workspace = os.path.abspath(os.path.expanduser(workspace))
    values = dict(values, WORKSPACE=workspace)
    texts = {name: fill(read(os.path.join(src, name)), values) for name in FILES}
    spec = json.loads(fill(read(os.path.join(src, "agent.json")), values))
    clashes = [n for n in FILES if os.path.exists(os.path.join(workspace, n))]
    patch_out = patch_out or workspace.rstrip("/") + ".patch.json"
    if clashes or os.path.exists(patch_out):
        raise FileExistsError(", ".join(clashes + ([patch_out] if os.path.exists(patch_out) else [])))
    os.makedirs(workspace, exist_ok=True)
    written = []
    for name, text in texts.items():
        path = os.path.join(workspace, name)
        with open(path, "x", encoding="utf-8") as fh:
            fh.write(text)
        written.append(path)
    patch = {"agents": {"entries": {spec["id"]: spec["entry"]}}}
    with open(patch_out, "x", encoding="utf-8") as fh:
        json.dump(patch, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    return written, patch_out, spec["id"], spec["allowlist"]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("agent", choices=names())
    p.add_argument("--owner", required=True, help="the name the agent uses for you")
    p.add_argument("--timezone", required=True, help="e.g. Europe/Lisbon")
    p.add_argument("--language", default="English")
    p.add_argument("--workspace", required=True, help="the agent's OpenClaw workspace folder")
    p.add_argument("--atrium-bin", default="~/.atrium/bin", help="where atrium-commit is installed")
    p.add_argument("--patch-out")
    args = p.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z_]+(/[A-Za-z0-9_+-]+){0,2}|UTC", args.timezone):
        p.error("time zone looks wrong: use a name like Europe/Lisbon")
    values = {"OWNER": args.owner.strip(), "TIMEZONE": args.timezone, "LANGUAGE": args.language,
              "ATRIUM_BIN": os.path.abspath(os.path.expanduser(args.atrium_bin))}
    try:
        written, patch, agent_id, allowlist = render(args.agent, values, args.workspace, args.patch_out)
    except FileExistsError as err:
        sys.exit("refusing to overwrite: %s" % err)
    for path in written:
        print("wrote", path)
    print("wrote", patch)
    print("\nNext, check and apply the settings:")
    print("  openclaw config patch --file %s --dry-run" % patch)
    for command in allowlist:
        print("  openclaw approvals allowlist add --agent %s %s" % (agent_id, command))
    return 0


if __name__ == "__main__":
    sys.exit(main())
