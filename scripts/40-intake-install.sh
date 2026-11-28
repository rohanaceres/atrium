#!/bin/bash
# Install the intake API: the `atrium-intake` command and its service
# (LaunchAgent io.atrium.intake, 127.0.0.1:3461). Safe to re-run.
# Keys are created separately: ~/.atrium/bin/atrium-intake key add <client>
source "$(dirname "$0")/lib.sh"

INTAKE_HOME="${ATRIUM_HOME}/intake"
INTAKE_LABEL="io.atrium.intake"
INTAKE_PLIST="${HOME}/Library/LaunchAgents/${INTAKE_LABEL}.plist"
OPENCLAW_BIN="$(command -v openclaw || true)"
[[ -n "${OPENCLAW_BIN}" ]] || die "openclaw not found on PATH"

mkdir -p "${INTAKE_HOME}" "${ATRIUM_HOME}/bin"; chmod 700 "${INTAKE_HOME}"

cat > "${ATRIUM_HOME}/bin/atrium-intake" <<EOF
#!/bin/bash
exec /usr/bin/python3 "${REPO_ROOT}/intake/atrium_intake.py" "\$@"
EOF
chmod 755 "${ATRIUM_HOME}/bin/atrium-intake"

if [[ ! -f "${INTAKE_HOME}/config.json" ]]; then
  # The fast path is on only when "capture_model" is set; see docs/intake-api.md.
  printf '{\n  "openclaw": "%s",\n  "agent": "main",\n  "commit": "%s"\n}\n' \
    "${OPENCLAW_BIN}" "${ATRIUM_HOME}/bin/atrium-commit" > "${INTAKE_HOME}/config.json"
  chmod 600 "${INTAKE_HOME}/config.json"
  say "Wrote ${INTAKE_HOME}/config.json"
fi

sed -e "s|@LABEL@|${INTAKE_LABEL}|g" \
    -e "s|@SCRIPT@|${REPO_ROOT}/intake/atrium_intake.py|g" \
    -e "s|@HOME_DIR@|${INTAKE_HOME}|g" \
    -e "s|@PATH@|$(dirname "${OPENCLAW_BIN}"):/usr/bin:/bin:/usr/sbin:/sbin|g" \
    "${REPO_ROOT}/launchd/intake.plist.template" > "${INTAKE_PLIST}"
launchctl bootout "gui/$(id -u)/${INTAKE_LABEL}" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "${INTAKE_PLIST}"

for _ in $(seq 1 15); do
  if curl -fsS -m 3 http://127.0.0.1:3461/health >/dev/null 2>&1; then
    say "Intake API is up on 127.0.0.1:3461"; exit 0
  fi
  sleep 1
done
die "intake did not answer; see ${INTAKE_HOME}/intake.err.log"
