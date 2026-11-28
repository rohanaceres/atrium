#!/bin/bash
# Install Watchdog's two pages: the findings list and "how Watchdog works"
# (LaunchAgent io.atrium.watchdogweb, 127.0.0.1:3466). Safe to re-run.
# Publishing is a path rule on the index hostname in the tunnel config:
#     path: ^/watchdog   ->   http://127.0.0.1:3466
# so the pages sit behind Cloudflare Access, like the calendar.
source "$(dirname "$0")/lib.sh"

WATCHDOG_HOME="${ATRIUM_HOME}/watchdog"
LABEL="io.atrium.watchdogweb"
PLIST="${HOME}/Library/LaunchAgents/${LABEL}.plist"
[[ -d "${WATCHDOG_HOME}" ]] || die "Watchdog is not installed; run 90-watchdog-install.sh first"

sed -e "s|@LABEL@|${LABEL}|g" \
    -e "s|@SCRIPT@|${REPO_ROOT}/watchdog/atrium_watchdog_web.py|g" \
    -e "s|@HOME_DIR@|${WATCHDOG_HOME}|g" \
    "${REPO_ROOT}/launchd/watchdogweb.plist.template" > "${PLIST}"
launchctl bootout "gui/$(id -u)/${LABEL}" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "${PLIST}"
for _ in $(seq 1 15); do
  if curl -fsS -m 3 http://127.0.0.1:3466/health >/dev/null 2>&1; then
    say "Watchdog's pages are up on 127.0.0.1:3466 (/watchdog/ and /watchdog/status/)"; exit 0
  fi
  sleep 1
done
die "Watchdog's pages did not answer; see ${WATCHDOG_HOME}/web.err.log"
