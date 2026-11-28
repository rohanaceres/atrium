#!/bin/bash
# Turn off open registration once the accounts exist, then restart.
source "$(dirname "$0")/lib.sh"

[[ -f "${VIKUNJA_CONFIG}" ]] || die "no config at ${VIKUNJA_CONFIG}"
sed -i '' 's/^\(  enableregistration:\).*/\1 false/' "${VIKUNJA_CONFIG}"
grep -n 'enableregistration' "${VIKUNJA_CONFIG}"
launchctl kickstart -k "$(launchd_target)"
say "Registration disabled and service restarted"
