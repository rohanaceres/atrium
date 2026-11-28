# Security

## Reporting a vulnerability

Please report security issues privately through GitHub's
[private vulnerability reporting](https://github.com/rohanaceres/atrium/security/advisories/new),
not in public issues.

## Threat model in short

Atrium runs on a machine you own and holds your commitments, calendars and keys.

- **Every service listens on 127.0.0.1.** Nothing is reachable from the network unless you
  publish it through a tunnel.
- **Published pages need an identity provider in front.** The provided setup uses Cloudflare
  Access; the tunnel installer refuses to start if a published hostname answers without an
  Access login, unless it is the intake API, which checks keys itself.
- **Intake keys are stored as hashes** and can be limited to zones. A key without zones can
  hand prompts to your assistant agent, which may be able to run commands: treat it like a
  password and prefer limited keys.
- **Text from outside is data.** News, messages and documents are only ever placed into
  fixed fields; the model that reads them has no tools, and links in its answers are discarded.
- **State-changing page requests** (the "Add to my list" button) require same-origin JSON with
  a custom header, and are rate limited.
- **Secrets and data stay in `~/.atrium`** with owner-only permissions; `.gitignore` keeps
  tokens, keys and databases out of the repository.

## Known limits

- All services run as your macOS user; anything else running as that user can read their data.
- The reminder listener and the watcher send messages through a local Signal or WhatsApp
  connection; whoever controls that connection controls those messages.
