# Atrium intake API

Lets an agent on another machine hand the assistant a prompt and read back what happened.

- Base URL: `https://api.<your-domain>` (on the Mac mini itself: `http://127.0.0.1:3461`)
- Every `/v1` call needs the header `Authorization: Bearer <key>`.
- Bodies and replies are JSON.

## What a request is

One short prompt, written the way you would message the assistant:

```
Review documentation xyz until Thursday
```

Requests are queued and given to the assistant one at a time. Under the assistant's current
rules, a prompt that names something to do is captured as a commitment on the
board, and the reply is the board line (`WORK-18 · Review documentation xyz · due Thu 26 Nov 18:00`).
Board ids found in the reply are returned in `commitments`.

Expect 20 seconds to a few minutes per request. Create it, then poll.

**Send gists, not content.** The prompt limit is 2000 characters. Do not send
document text, email bodies or attachments; send one line that names the item.

## How a request is handled

A request that is one plain new commitment ("Review documentation xyz by Thursday")
takes the fast path: a short form prompt to the local model picks the title, the zone
and the time, and code does the rest (the day comes from the words of the prompt, the
date from the commitment command). It is filed with the label `src:api-<client>` and
takes about 13 seconds. The assistant is not involved and the request cannot make anything
else happen.

Everything else goes to the assistant in a session of its own: questions, changes to existing
items, several tasks in one prompt, times like "in 14 minutes", and anything the form
cannot express. That takes 15 to 30 seconds, or a few minutes when the assistant starts cold.

The fast path is on when `~/.atrium/intake/config.json` has `capture_model` (the Ollama
model), `commit` (path of `atrium-commit`) and, for a model that another agent keeps
loaded, `capture_options` with that agent's `num_ctx` and `num_batch` so Ollama does
not reload it. Remove `capture_model` to send everything to the assistant.

## Structured items

A caller that has already done the reading and judging (the work-side intake agent)
sends the result as fields. No model runs; the item is filed as given in about a second.

```json
POST /v1/requests
{
  "prompt": "Audit asked for the Q3 access review evidence",
  "ref": "ask-2026-11-0042",
  "item": {
    "title": "Send Q3 access review evidence",
    "zone": "work",
    "due": "2026-11-23T18:00:00-03:00",
    "priority": 1,
    "tier": 2,
    "nature": "sox-control",
    "requester": "Internal audit",
    "alert": true
  }
}
```

| Field | Meaning |
|---|---|
| `title` | Required, 3 to 140 characters |
| `zone` | `work`, `career` or `personal`; must be one of the key's zones. Default: the key's first zone |
| `due` | ISO 8601 with offset, or a day and time (`"sexta 18:00"`, `"amanhã 09:00"`) |
| `priority` | 1 (most urgent) to 5; sets the board's priority (5 is stored as 4) |
| `tier` | 1 to 5, who is asking; becomes the label `tier:N` |
| `nature` | A short slug such as `sox-control` or `customer-ticket`; becomes the label `nature:...` |
| `requester` | Shown as the counterpart |
| `alert` | `true` also posts one message to the Signal alerts group. At most 6 an hour; the result says whether it went out |
| `alert_only` | `true` posts to the alerts group and creates nothing on the board (incidents, monitoring alerts). The request fails if the alert could not go out |
| `waiting_on` | `true` for something promised to the owner (the requester owes it). Filed like any item, with the label `waiting`; the calendar page shows it as "Waiting on". Cannot be combined with `alert_only` |

`prompt` stays required: it is the one-line gist stored as the original wording.

To change the commitment later, PATCH the finished request:

```json
PATCH /v1/requests/<id>   {"priority": 1, "due": "hoje 18:00", "alert": true}   escalate
PATCH /v1/requests/<id>   {"resolved": true}                                    mark done
```

A caller can only change commitments its own requests created.

## Calendar events

A client can push the events of a calendar the server cannot read itself (a work
calendar). They appear on the calendar page and nowhere else: nothing is created on
the board and no model is involved.

```
PUT /v1/events
{"from": "2026-11-23T00:00:00-03:00", "to": "2026-12-07T00:00:00-03:00",
 "events": [
   {"ref": "evt-1", "title": "Staff meeting",
    "start": "2026-11-24T10:00:00-03:00", "end": "2026-11-24T11:00:00-03:00",
    "started": "2026-11-24T10:03:00-03:00", "ended": "2026-11-24T10:52:00-03:00"},
   {"ref": "evt-2", "title": "Offsite", "start": "2026-11-26", "end": "2026-11-28", "all_day": true}
 ]}
```

- One call replaces what this client holds for the window `from`..`to`: an event left
  out is removed, so a cancelled or moved meeting needs no separate call. Events
  outside the window are untouched.
- `title` is at most 80 characters: a short title, not an agenda. No other text field exists.
- Times need their offset. An all-day event uses dates, with `end` the day after its last day.
- `started` and `ended` are optional: when the meeting really began and ended.
- At most 300 events and 62 days per call; the body limit for this call is 128 KB.
- A key with zones files the events under its first zone; `zone` may name another allowed one.
- `GET /v1/events?from=...&to=...` returns this client's own events. Errors use the
  code `invalid_events` (422).

## The change feed

`GET /v1/items` tells a client what happened on the board: items closed, cancelled,
reopened, rescheduled, moved out of its zones or deleted, and new items made by the assistant
or by hand. It is how the corporate laptop learns that the owner finished something it
created (its side is specified in `the client's own documentation`).

```
GET /v1/items?since=<cursor>&limit=200

200 {"items": [{"ident": "WORK-22", "title": "...", "zone": "work",
                "status": "open | done | cancelled | moved_out | deleted",
                "due": "2026-12-01T18:00:00-03:00", "priority": 1, "waiting": false,
                "nature": "sox-control", "tier": 2,
                "origin": "work-laptop | assistant | board | <source>",
                "ref": "ask-...", "request_id": "...",          (only on the caller's own items)
                "last_change_by": "owner | <client>",
                "updated": "...", "version": 7}],
     "cursor": "s42", "complete": true}
```

- Without `since`: open items in the key's zones, and items closed in the last 30 days.
  With `since`: every item that changed after the cursor, in order. `complete: false`
  means there is more; call again with the new cursor.
- Only the key's zones. An item moved to another zone is reported once as `moved_out`,
  with its old identifier and title; its new place is not disclosed.
- Never sent: descriptions (they hold the owner's own words), comments, reminders.
- `last_change_by` is the client when this API made the item's last change for it,
  otherwise `owner` (by hand on the board, or through the assistant).
- Once a minute per key (`429` with `Retry-After`). `422 invalid_cursor`: start again
  without `since`. `503 board_unavailable`: the board could not be read.

How it works: the API keeps a snapshot of every item by the board's task id and compares
it with `atrium-commit export` (all items, no descriptions), reused for 30 seconds, but never after a write through this API (the next read takes a fresh export).
Done versus cancelled comes from the board command's history.

### Changes and the owner's hand

`PATCH /v1/requests/<id>` on a finished request (escalate or resolve its item) now:

- **refuses an automatic change** with `409 owner_changed` when the owner changed the item
  on the board after the client's last change; the body carries the item as it is now
  (`{"error": ..., "item": {...}}`). Resolving an item the owner already closed is a quiet
  `200` with the item.
- **accepts `"by": "owner"`** for changes the owner made by hand on the client's side;
  those are never refused and count as the owner's in the feed.
- answers `409 item_closed` to a date or priority change on a closed item, and
  `409 item_gone` when the item was deleted.
- follows the item if it was renamed or moved.

Priority accepts 1 to 5; 5 is stored as 4, the board's lowest.

## Calls

| Call | What it does |
|---|---|
| `POST /v1/requests` | Create. Body: `{"prompt": "...", "ref": "optional"}`. Returns 201. |
| `GET /v1/requests` | List your requests, newest first. `?status=queued\|running\|done\|failed\|cancelled`, `?limit=1..100` (default 50). |
| `GET /v1/requests/<id>` | Read one. |
| `PATCH /v1/requests/<id>` | Change a **queued** request: `{"prompt": "..."}` and/or `{"status": "cancelled"}`. |
| `DELETE /v1/requests/<id>` | Remove the record. Returns 204. Not allowed while running. Does not undo what the assistant already did. |
| `GET /health` | `{"ok": true}`. No key needed. |

`ref` is your own identifier (a ticket or message id, up to 120 characters).
Sending the same `ref` again returns the existing request with status 200
instead of creating a duplicate, so retries are safe.

## A request

```json
{
  "id": "94008304b8524beb",
  "ref": "doc-xyz",
  "prompt": "Review documentation xyz until Thursday",
  "status": "done",
  "result": "WORK-18 · Review documentation xyz · due Thu 26 Nov 18:00\n\nReply 'change' to adjust.",
  "error": null,
  "commitments": ["WORK-18"],
  "created_at": "2026-11-22T00:27:20-03:00",
  "updated_at": "2026-11-22T00:29:57-03:00",
  "started_at": "2026-11-22T00:27:20-03:00",
  "finished_at": "2026-11-22T00:29:57-03:00"
}
```

Status moves `queued → running → done | failed`, or `queued → cancelled`.

## Errors

```json
{"error": {"code": "prompt_too_long", "message": "..."}}
```

| Status | Codes |
|---|---|
| 400 | `invalid_json` |
| 401 | `unauthorized` |
| 404 | `not_found` (also for another client's request) |
| 405 | `method_not_allowed` |
| 409 | `not_queued`, `running` |
| 413 | `body_too_large` (16 KB) |
| 422 | `invalid_prompt`, `prompt_too_long`, `invalid_ref`, `invalid_status`, `invalid_fields`, `invalid_limit` |
| 429 | `rate_limited` (120 calls a minute), `queue_full` (20 waiting), `too_many_bad_keys` |

## Examples

```bash
export ATRIUM_API_URL="https://api.<your-domain>"
export ATRIUM_API_KEY="atr_..."

curl -s -X POST "$ATRIUM_API_URL/v1/requests" \
  -H "Authorization: Bearer $ATRIUM_API_KEY" -H "Content-Type: application/json" \
  -d '{"prompt": "Review documentation xyz until Thursday", "ref": "doc-xyz"}'

curl -s "$ATRIUM_API_URL/v1/requests/<id>" -H "Authorization: Bearer $ATRIUM_API_KEY"
```

Or copy `client/atrium_client.py` (one file, standard library only):

```bash
python3 atrium_client.py send "Review documentation xyz until Thursday" --ref doc-xyz --wait
python3 atrium_client.py list --status done
```

## Keys

One key per client. A client sees only its own requests. Keys are created and
revoked on the Mac mini and stored only as hashes:

```bash
~/.atrium/bin/atrium-intake key add work-laptop    # prints the key once
~/.atrium/bin/atrium-intake key list
~/.atrium/bin/atrium-intake key revoke work-laptop
```

A key can be limited to zones:

```bash
~/.atrium/bin/atrium-intake key add work-laptop --zones work     # or work,career
~/.atrium/bin/atrium-intake key zones work-laptop work,career     # change later; "all" removes the limit
```

A limited key can do one thing: add one new commitment per request, in one of its
zones. Questions, changes to existing items and anything else end as `failed` with
an explanation; such a key never reaches the assistant and cannot read the list.

**A key without zones is powerful.** Whoever holds one can give the assistant instructions,
The assistant can run commands on the Mac mini, and a question returns the whole list,
personal items included. Keep keys in the environment or a secrets store, never in a
repository, and revoke a key the moment it may have leaked.
