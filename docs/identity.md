# Identity

Cloudflare Access is the only sign-in. Behind it, each Atrium service asks "who is this?"
by checking the signed token Access attaches to every request (`Cf-Access-Jwt-Assertion`)
and looking its email up in the people registry. Code: `identity/atrium_identity.py`.

## The people registry

`~/.atrium/people.json`, mode 600, never in a repository:

```json
{
  "team_domain": "<team>.cloudflareaccess.com",
  "mode": "observe",
  "audiences": {"home": ["<AUD tag>"], "calendar": ["<AUD tag>"], "watchdog": ["<AUD tag>"]},
  "people": [
    {"id": "alex", "name": "Alex", "role": "owner", "emails": ["..."],
     "board_user": "alex", "assistant": "assistant"}
  ]
}
```

- `mode`: `observe` lets everyone through and notes who could not be identified;
  `enforce` refuses anyone not in the registry (403).
- `audiences`: the AUD tag of the Access application in front of each service. While
  empty, any audience of the team is accepted. The tags seen are recorded in
  `~/.atrium/identity/seen.json` (mode 600), which also lists emails not yet in the registry.

## What is checked

The RS256 signature against the team's published keys
(`https://<team>/cdn-cgi/access/certs`, cached 6 hours, refetched for an unknown key id at
most once a minute), the issuer, `exp` and `nbf` (60 s leeway), and the audience once
configured. A token without an email (an Access service token) is not a person.
Logs carry the outcome only, never an email.

## Where it is used

| Service | Name in the registry | In observe mode |
|---|---|---|
| Calendar (port 3464) | `calendar` | checks and logs |
| Watchdog's pages (port 3466) | `watchdog` | checks and logs, also on "Add to my list" |

## Each person's own data

`identity.viewer()` gives the person whose data a page shows: the identified visitor; for a
request with no token at all (only possible from the Mac mini itself) the owner; nobody for
a visitor who could not be identified, who then gets no data.

Per person, in the registry:

| Key | Used by | Meaning |
|---|---|---|
| `board_token` | calendar | token file of that person's assistant on the board; it sees only that person's projects |
| `feeds_dir` | calendar | folder of that person's calendar addresses (`<name>.url`, mode 600) |
| `intake_clients` | calendar | intake API clients that push that person's events (their own devices) |
| `commit` | assistants | that person's board command |

Watchdog's pages are the owner's: anyone else gets 403. Anything else you publish that does
not check identity itself must be limited to the owner in Cloudflare Access.

## Cloudflare Access applications

Put every published hostname behind a Cloudflare Access application before the tunnel
serves it. One application for everything the people in the registry may open (the board,
the calendar, Watchdog's pages), and a second, owner-only application for anything more
sensitive. A path-specific application takes precedence over one for the whole hostname.

## The board's sign-in

Cloudflare Access is also the board's OpenID Connect provider: an Access SaaS application
"Atrium Board sign-in" (same people as the shared application), with the redirect
`https://board.<domain>/auth/openid/cloudflare`. Its client id and secret are in
`~/.atrium/vikunja/secrets/oidc-cloudflare.json` (mode 600) and in the `auth.openid`
section of `~/.atrium/vikunja/config.yml`. Password sign-in stays on, for the bots' tokens
and as a way back.

Each person links their existing board account once: sign in with the password, then
Settings → Linked accounts → Cloudflare, and confirm with the password. **Do not use
"Log in with Cloudflare" before linking:** Vikunja would create a separate, empty account,
and linking then fails for that Cloudflare account.

Still to do: `enforce` mode.
