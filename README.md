# Atrium

[![tests](https://github.com/rohanaceres/atrium/actions/workflows/test.yml/badge.svg)](https://github.com/rohanaceres/atrium/actions/workflows/test.yml)

**A local-first backbone for self-hosted AI agents. LLMs fill forms; code makes the decisions.**

Atrium is the plumbing around a personal AI assistant that runs on your own machine. It gives
your agents one deterministic way to change a task board, a keyed API for agents running
elsewhere, reminders that go out without a model in the loop, a calendar page, and a news
watcher that scores stories in code before a local model ever reads them. It is plain,
standard-library Python with tests, installed as background services on macOS.

> Status: early (v0.1). Extracted from a setup that has run daily since 2026. Interfaces may change.

## Why

Agents are good at reading messy input and bad at being the system of record. Atrium keeps
the record in a real task board ([Vikunja](https://vikunja.io)) and puts small, tested
programs between the model and anything that matters:

- **Agents never write to the board directly.** They call one command (`atrium-commit`)
  that validates every field, works out dates in code, and prints the line to send back.
  A model that gets a weekday wrong cannot file it on the wrong day.
- **Models fill forms, they don't decide.** Where a model is used (capturing a message,
  judging a news story), it fills a fixed JSON schema and code checks the answer.
- **Text from outside is data.** News, emails and forwarded messages never reach a model
  that has tools.
- **Everything stays local.** One local model through [Ollama](https://ollama.com), SQLite
  files, no cloud services required. Publishing pages to your phone is optional and goes
  through Cloudflare Tunnel and Access.

## What's in it

```mermaid
flowchart LR
    you([You, on your phone]) -- chat --> agent[Your assistant agent]
    agent -- atrium-commit --> board[(Task board<br/>Vikunja)]
    remote[Agents on other machines] -- keyed HTTPS --> intake[Intake API]
    intake -- items --> board
    board -- reminder webhooks --> gateway[Reminder listener] -- Signal / WhatsApp --> you
    feeds[Public news feeds] --> watchdog[Watchdog] -- scored stories --> pages[Watchdog pages]
    board --> calendar[Calendar page]
    ical[Your calendars, iCal] --> calendar
    access{{Cloudflare Access<br/>identity}} -. guards .-> pages & calendar & intake
```

| Service | Folder | What it does |
|---|---|---|
| Commitments | `gateway/` | `atrium-commit add / list / done / change / cancel`: the only way agents change the board. Parses due dates in English and Portuguese, sets reminders, records history. A small listener turns the board's reminder and overdue events into chat messages. |
| Intake API | `intake/` | A keyed HTTP API for agents elsewhere (a work laptop, a phone shortcut). Accepts structured items or free text, limits each key to zones, pushes calendar events, and offers a change feed. Only key hashes are stored. |
| Watchdog | `watchdog/` | A high-signal news watcher. Reads public feeds, merges duplicates across outlets and languages, scores in code, asks a local model for one line only on promising stories, caps alerts per day, and sends a daily digest. Two pages: findings (newest first) and how it decided. |
| Calendar | `agenda/` | A read-only page that merges iCal feeds, events pushed through the API, and items due on the board. |
| Identity | `identity/` | Verifies Cloudflare Access tokens (RS256, standard library) and maps the visitor's email to a person in a local registry. |
| Client | `client/` | A small Python client for the intake API. |
| Agents | `agents/` | Three OpenClaw agents (a guide, a researcher, an executive assistant): their rules and the permissions they need. See [agents/README.md](agents/README.md). |

## Screenshots

Watchdog's two pages, on made-up data (`python3 scripts/demo_watchdog.py` serves them locally):

<p>
  <img src="docs/images/watchdog-findings.jpg" alt="Watchdog findings: one line per story, newest first, with every source linked and a would-be alert marked" width="340">
  &nbsp;
  <img src="docs/images/watchdog-status.jpg" alt="How Watchdog works: each story's score spelled out and the verdict in words" width="340">
</p>

On the left, what Watchdog kept, newest first; the dot marks a story that would have been an
alert (two independent outlets, high severity). On the right, why: every score is spelled out.

## Quickstart (macOS)

Requirements: macOS, Python 3.9+, [Ollama](https://ollama.com) with one model, and optionally
an [OpenClaw](https://openclaw.ai) agent as the assistant.

```bash
git clone https://github.com/rohanaceres/atrium && cd atrium
scripts/10-vikunja-install.sh          # the task board, on 127.0.0.1:3456
scripts/14-vikunja-create-user.sh owner owner@example.com
scripts/20-vikunja-model.sh            # zones, columns, the assistant's account and tokens
scripts/30-gateway-install.sh          # atrium-commit and the reminder listener
scripts/40-intake-install.sh           # the intake API
scripts/90-watchdog-install.sh         # the news watcher, in shadow mode
scripts/91-watchdog-web-install.sh     # its pages
```

Then point your assistant at the board command:

```bash
~/.atrium/bin/atrium-commit add --title "Send the proposal" --zone work --due "friday 18:00"
~/.atrium/bin/atrium-commit list --today
```

Every script is safe to re-run and keeps existing data. Data, secrets and keys live in
`~/.atrium`, never in this repository.

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests use throwaway folders and a fake model, so they never touch your board or call a
real model.

## Limitations

- macOS only for now (the services are LaunchAgents).
- One owner per board, with optional extra people in their own projects.
- The watcher's sources and watchlist are examples; tune them for what you follow.
- English and Portuguese date phrases; other languages need additions to the parser.

## Security

See [SECURITY.md](SECURITY.md) for the threat model and how to report a vulnerability.

## License

[Apache-2.0](LICENSE)
