# Agents

Three [OpenClaw](https://openclaw.ai) agents that work with the Atrium board. Each folder has
the agent's instructions and a sample of what it is allowed to do.

| Agent | Folder | What it does |
|---|---|---|
| Mercury ☿ | `guide/` | A generalist for one owner. Captures commitments on the board through `atrium-commit`, and asks Minerva when research is needed. |
| Minerva 🦉 | `scholar/` | Research only: web search, the shared wiki, and its own notes. It cannot run commands or send messages. |
| Andrea 🗂️ | `assistant/` | An executive assistant for one person. It keeps their commitments on the board and does nothing else. |

Each folder holds:

- `SOUL.md`: personality.
- `IDENTITY.md`: name and emoji.
- `USER.md`: who it works for.
- `AGENTS.md`: its operating rules.
- `agent.json`: its permissions, as an OpenClaw settings fragment, plus the commands it may run.

## The rules are not the safety

An agent's instructions tell it what to do. What it *can* do is set in its OpenClaw settings,
and that is what holds when a model misreads a message or a forwarded text tries to give it
orders. Apply `agent.json` along with the rules:

- **Commands come from an allowlist.** An agent that has `exec` may run only `atrium-commit`. Minerva has no `exec` at all.
- **Files stay in its own workspace** (`fs.workspaceOnly`).
- **Tools that act on the outside world are off:** the browser, process control, gateway and automation settings, and messages to other people.
- **Only people you pair with can talk to it, and groups are off.** See `channel.example.json`.

## Install one

```bash
scripts/50-agents-render.py guide --owner Sam --timezone Europe/Lisbon --workspace ~/.openclaw/workspace
```

This writes the four instruction files into the workspace and a settings patch next to it. It
never overwrites anything. Then check and apply the settings yourself:

```bash
openclaw config patch --file ~/.openclaw/workspace.patch.json --dry-run
openclaw config patch --file ~/.openclaw/workspace.patch.json
openclaw approvals allowlist add --agent main ~/.atrium/bin/atrium-commit
```

The guide and the assistant are each set up as the `main` agent of their own OpenClaw
profile. For a second person, run the assistant in a separate profile
(`openclaw --profile <name>`) with its own board account and `ATRIUM_ID_PREFIX`.

## Checks

`tests/test_agents.py` checks that:

- Every placeholder gets filled in.
- No personal details are in the files.
- Every agent that runs commands has an allowlist.
- Every agent's rules treat outside text as information.
- Every date example in the rules is one `atrium-commit` understands.

These are checks on the files, not on how a model behaves.

## Not here yet

- **Voice notes and pictures:** the local transcription and text-recognition helpers aren't published yet.
- **Hephaestus**, a read-only document reader for Google Drive.
- **An email reader** that turns forwarded emails into commitments.
