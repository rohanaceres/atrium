#!/bin/bash
# Take a consistent copy of the Vikunja database and keep the newest 30.
source "$(dirname "$0")/lib.sh"
need sqlite3

[[ -f "${VIKUNJA_DB}" ]] || die "no database at ${VIKUNJA_DB}"
out="${VIKUNJA_HOME}/backups/vikunja-$(date +%Y%m%d-%H%M%S).db"
sqlite3 "${VIKUNJA_DB}" ".backup '${out}'"
chmod 600 "${out}"
say "Backup written: ${out}"

ls -1t "${VIKUNJA_HOME}"/backups/vikunja-*.db | tail -n +31 | while read -r old; do
  rm -f "${old}"
done
