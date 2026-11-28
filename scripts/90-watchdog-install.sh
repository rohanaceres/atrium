#!/bin/bash
# Install Watchdog, the high-signal news watcher (LaunchAgent io.atrium.watchdog, one cycle
# every 15 minutes). Safe to re-run: it keeps the config, the watchlist and the history.
# Watchdog starts in shadow mode: nothing is sent as an alert until
#   ~/.atrium/bin/atrium-watchdog mode live
source "$(dirname "$0")/lib.sh"

WATCHDOG_HOME="${ATRIUM_HOME}/watchdog"
WATCHDOG_LABEL="io.atrium.watchdog"
WATCHDOG_PLIST="${HOME}/Library/LaunchAgents/${WATCHDOG_LABEL}.plist"
mkdir -p "${WATCHDOG_HOME}" "${ATRIUM_HOME}/bin"; chmod 700 "${WATCHDOG_HOME}"

cat > "${ATRIUM_HOME}/bin/atrium-watchdog" <<EOF
#!/bin/bash
exec /usr/bin/python3 "${REPO_ROOT}/watchdog/atrium_watchdog.py" "\$@"
EOF
chmod 755 "${ATRIUM_HOME}/bin/atrium-watchdog"

[[ -f "${WATCHDOG_HOME}/watchlist.json" ]] || install -m 600 "${REPO_ROOT}/watchdog/watchlist.example.json" "${WATCHDOG_HOME}/watchlist.json"

if [[ ! -f "${WATCHDOG_HOME}/config.json" ]]; then
  # The model and its options are the ones the intake API already uses, so Ollama
  # does not reload. The Signal recipient is the owner's own chat until a group is set.
  /usr/bin/python3 - "${ATRIUM_HOME}" "${WATCHDOG_HOME}/config.json" <<'PY'
import json, os, sys
home, out = sys.argv[1], sys.argv[2]
def load(path):
    try:
        return json.load(open(path))
    except (OSError, ValueError):
        return {}
intake, gateway = load(home + "/intake/config.json"), load(home + "/gateway/config.json")
cfg = {"mode": "shadow", "language": "en", "send_digest": True,
       "model": intake.get("capture_model", ""), "model_options": intake.get("capture_options", {}),
       "ollama": intake.get("ollama", "http://127.0.0.1:11434"),
       "signal_group": "", "signal_recipient": (gateway.get("signal_target") or "").replace("uuid:", ""),
       "commit": home + "/bin/atrium-commit", "board_zone": "personal",
       "presence_file": ""}
fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as fh:
    json.dump(cfg, fh, indent=2)
PY
  say "Wrote ${WATCHDOG_HOME}/config.json (shadow mode)"
fi

sed -e "s|@LABEL@|${WATCHDOG_LABEL}|g" \
    -e "s|@SCRIPT@|${REPO_ROOT}/watchdog/atrium_watchdog.py|g" \
    -e "s|@HOME_DIR@|${WATCHDOG_HOME}|g" \
    "${REPO_ROOT}/launchd/watchdog.plist.template" > "${WATCHDOG_PLIST}"
launchctl bootout "gui/$(id -u)/${WATCHDOG_LABEL}" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "${WATCHDOG_PLIST}"
say "Watchdog is installed: one cycle every 15 minutes. Status: ${ATRIUM_HOME}/bin/atrium-watchdog status"
