#!/bin/bash
# Stop Vikunja and remove its LaunchAgent and binary.
# The database, config, files and backups are left in place.
source "$(dirname "$0")/lib.sh"

launchctl bootout "$(launchd_target)" 2>/dev/null || true
rm -f "${VIKUNJA_PLIST}" "${VIKUNJA_BIN}"
say "Service removed. Data kept in ${VIKUNJA_HOME}"
