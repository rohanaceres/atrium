# Calendar page

One read-only list of the next 14 days, at `/calendar/` on the index page's address.

## Sources

| Source | Where it comes from | Shown as |
|---|---|---|
| Calendars | iCalendar addresses, fetched every 5 minutes | One legend entry per file name |
| Work calendar | Events a client pushed with `PUT /v1/events` (see `intake-api.md`) | Short title, times, and "ran 10:03–10:52" when real times were sent |
| Board | Open commitments with a due date, except P3 and P4 | "due 18:00", with a link to the item; overdue ones first; label `waiting` shows as "Waiting on" |

Nothing is ever written to a calendar or to the board from this page.

## Adding a calendar

Save the calendar's iCal address in a file named after the calendar:

```bash
install -m 600 /dev/null ~/.atrium/agenda/feeds/personal.url && open -e ~/.atrium/agenda/feeds/personal.url
```

Paste the address as the only line and save. For Google Calendar it is under
Settings, the calendar's name, "Integrate calendar", "Secret address in iCal format".
The address is a password to the whole calendar: it stays in that file and is never
logged. The page picks the file up within 5 minutes; removing the file removes the
calendar. The file name (lowercase letters, digits, hyphens) is the name on the page.

## When something fails

Each source is read on its own. A calendar that cannot be fetched keeps its last good
copy and the page names it at the top; after an hour without a refresh it is marked
as stale. The log, `~/.atrium/agenda/agenda.log`, records the kind of failure, never
an address or a title.

## Limits

- Read-only by design. Edit events in the calendar they belong to, items on the board.
- Events declined in the source calendar still appear: an iCal feed does not say reliably who declined.
- How quickly Google's secret address reflects a change is Google's choice, on top of the 5 minutes here.
- The page has no login of its own. It listens on 127.0.0.1 and is published only behind Cloudflare Access.
