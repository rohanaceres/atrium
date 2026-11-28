# Watchdog

A watcher for high-signal news: hacks, exploited vulnerabilities, big outages,
regulatory moves, breakthroughs. Watchdog reports events; he never gives advice.

Watchdog is a script (`watchdog/atrium_watchdog.py`, LaunchAgent `io.atrium.watchdog`, one cycle every
15 minutes), not an OpenClaw agent. He has no tools: text from the web only fills
short fields of a message that the code builds.

## How a story becomes an alert

1. **Sources** (`watchdog/sources.json`; a copy in `~/.atrium/watchdog/sources.json` wins): public
   feeds, no accounts. A source marked `strong` is a primary one (CISA's exploited list,
   DefiLlama's hack list, status pages, regulators).
2. **One story, many sources.** Items with the same CVE, similar titles, or two rare names in
   common ("Q-Dir" and "DesktopOK") are one story. After the model has described two stories, they
   are merged when the descriptions match; this also joins the same news told in two languages.
3. **Score in code:** kind of event, primary source, number of independent sources,
   size (loss, ransomware use, Hacker News points) and the watchlist.
4. **The local model** sees only stories above a floor and fills a form: relevant or not,
   one line of what, one line of why, severity 1 to 5. Links and advice wording in its
   answer are discarded.
5. **Gate:** an alert needs a primary source or two independent ones.

## Limits

- 3 alerts a day, 1 an hour, none between 22:00 and 07:00 (held until morning).
- A daily digest at 18:00 with what did not make the cut (up to 8 lines).
- At most 8 model calls per cycle, with the same model and options as the intake API,
  so Ollama does not reload.

## Modes

| Mode | Alerts | Board | Digest |
|---|---|---|---|
| `shadow` (default) | logged only | nothing | sent, would-be alerts marked `!` |
| `live` | sent to Signal | `Read <link>` added (Personal, P4, label `nature:read`, source `watchdog`) | sent |

The board item is filed by `atrium-commit` directly: no model and no agent reads the
news text.

## Files in `~/.atrium/watchdog/`

| File | What |
|---|---|
| `config.json` | mode, language (`en` or `pt`), caps, quiet hours, Signal group or recipient |
| `watchlist.json` | `watch`: names that raise a story's score; `mute`: terms that silence it |
| `watchdog.db`, `watchdog.log` | history and the log of every cycle and alert |

Alerts go to `signal_group` when set, otherwise to the owner's own chat.

## Commands

```bash
~/.atrium/bin/atrium-watchdog status
~/.atrium/bin/atrium-watchdog mode live      # or: mode shadow
~/.atrium/bin/atrium-watchdog digest         # send the digest now
```

## The pages

`watchdog/atrium_watchdog_web.py` (LaunchAgent `io.atrium.watchdogweb`, `127.0.0.1:3466`, installed by
`scripts/91-watchdog-web-install.sh`) serves two pages under `/watchdog` of the index page's address,
behind Cloudflare Access (tunnel rule `path: ^/watchdog`):

- `/watchdog/` **Findings**: what Watchdog kept (digest level and above), newest first by the time he
  first saw it. One sentence, a link for every source, the time seen and the event time.
  The event time says what it is: `published` (the article), `listed` (CISA's day),
  `happened` (DefiLlama's day), `posted on HN`. A day-only value is shown as a day.
- `/watchdog/status/` **How Watchdog works**: mode and last cycle, would-be alerts and digest
  candidates with the parts of their score, what was dropped and why, source health, the watchlist.

The pages read `watchdog.db` read-only. The one thing they can change is the board: **Send to
The assistant** on a finding adds `Read <link>` (Personal, P4, label `nature:read`, source
`watchdog-page`) through `atrium-commit`, once per finding (`sent-to-board.json`), at most 20 an
hour. The request must come from the page itself (same origin, JSON, a custom header).
The news text never goes through the assistant's conversation.

`atrium-watchdog backfill` reads every source once more to fill the publication times of items
stored before they were kept.

## Not built yet

- Learning the watchlist from an X data archive.
- Thumbs up/down on the pages, and editing the watchlist there.
- Reading 👍/👎 reactions as feedback.
- X as a source.
