#!/bin/bash
# Show whether Vikunja is installed, running and answering.
source "$(dirname "$0")/lib.sh"

[[ -x "${VIKUNJA_BIN}" ]] && say "Binary: ${VIKUNJA_BIN}" || warn "Binary not installed"
if launchctl print "$(launchd_target)" >/dev/null 2>&1; then
  say "LaunchAgent loaded: ${VIKUNJA_LABEL}"
else
  warn "LaunchAgent not loaded"
fi
if vikunja_healthy; then
  say "API answers at http://${VIKUNJA_BIND}"
  curl -fsS -m 5 "http://${VIKUNJA_BIND}/api/v1/info" | head -c 400; echo
else
  warn "API does not answer at http://${VIKUNJA_BIND}"
fi
say "Listening sockets:"
lsof -nP -iTCP:"${VIKUNJA_BIND##*:}" -sTCP:LISTEN 2>/dev/null || true
[[ -f "${VIKUNJA_DB}" ]] && say "Database: $(du -h "${VIKUNJA_DB}" | awk '{print $1}') at ${VIKUNJA_DB}"
