#!/bin/bash
# Install the calendar page (LaunchAgent io.atrium.agenda, 127.0.0.1:3464). Safe to re-run.
# It has no login of its own: publish it only behind Cloudflare Access, as a
# path of the index page's hostname (/calendar); see docs/calendar.md.
#
# Calendars are added afterwards, one file per calendar, holding its iCal address:
#   ~/.atrium/agenda/feeds/personal.url      (mode 600)
source "$(dirname "$0")/lib.sh"

AGENDA_HOME="${ATRIUM_HOME}/agenda"
AGENDA_LABEL="io.atrium.agenda"
AGENDA_PLIST="${HOME}/Library/LaunchAgents/${AGENDA_LABEL}.plist"
VENV="${AGENDA_HOME}/venv"

mkdir -p "${AGENDA_HOME}/feeds"; chmod 700 "${AGENDA_HOME}" "${AGENDA_HOME}/feeds"
# Its own environment: the two iCalendar packages stay out of the system Python.
[[ -x "${VENV}/bin/python" ]] || /usr/bin/python3 -m venv "${VENV}"
"${VENV}/bin/python" -m pip install --quiet --disable-pip-version-check -r "${REPO_ROOT}/agenda/requirements.txt"

sed -e "s|@LABEL@|${AGENDA_LABEL}|g" \
    -e "s|@PYTHON@|${VENV}/bin/python|g" \
    -e "s|@SCRIPT@|${REPO_ROOT}/agenda/atrium_agenda.py|g" \
    -e "s|@HOME_DIR@|${AGENDA_HOME}|g" \
    "${REPO_ROOT}/launchd/agenda.plist.template" > "${AGENDA_PLIST}"
launchctl bootout "gui/$(id -u)/${AGENDA_LABEL}" 2>/dev/null || true
for _ in $(seq 1 20); do
  launchctl print "gui/$(id -u)/${AGENDA_LABEL}" >/dev/null 2>&1 || break
  sleep 1
done
launchctl bootstrap "gui/$(id -u)" "${AGENDA_PLIST}"

for _ in $(seq 1 15); do
  if curl -fsS -m 3 http://127.0.0.1:3464/health >/dev/null 2>&1; then
    say "Calendar page is up on 127.0.0.1:3464"; exit 0
  fi
  sleep 1
done
die "the calendar page did not answer; see ${AGENDA_HOME}/agenda.err.log"
