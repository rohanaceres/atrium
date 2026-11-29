# Changelog

All notable changes to this project are listed here. Versions follow [SemVer](https://semver.org).

## [Unreleased]

### Added

- **Agents:** three OpenClaw agents in `agents/` (a guide, a researcher and an executive
  assistant), each with its rules and a permissions sample. Commands only from an
  allowlist, files only in the agent's workspace. `scripts/50-agents-render.py` fills
  them in for your setup without overwriting anything, and `tests/test_agents.py` checks them.

## [0.1.0] - 2026-11-29

First public version, extracted from a personal setup that has been running daily.

### Added

- **Commitments:** `atrium-commit`, the one command agents use to change the Vikunja board,
  with due dates parsed in code (English and Portuguese), reminders, recurring items and a
  history log; a listener that turns the board's reminder and overdue events into chat messages.
- **Intake API:** keyed HTTP API for agents on other machines: free-text and structured items,
  keys limited to zones, pushed calendar events, and a change feed. Only key hashes are stored.
- **Watchdog:** a high-signal news watcher. Public feeds, duplicates merged across outlets and
  languages, scores in code, a local model asked only for one line on promising stories,
  alert caps and quiet hours, a daily digest, shadow and live modes. Two pages: findings and
  "how Watchdog works", with "Add to my list".
- **Calendar page:** iCal feeds, pushed events and board items in one read-only list.
- **Identity:** Cloudflare Access token verification and a local people registry.
- macOS install scripts and LaunchAgent templates; 88 tests; CI on Linux and macOS.

[0.1.0]: https://github.com/rohanaceres/atrium/releases/tag/v0.1.0
