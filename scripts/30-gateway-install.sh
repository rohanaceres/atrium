#!/bin/bash
# Install the commitment gateway: the `atrium-commit` command and the
# local listener that turns Vikunja reminder events into Signal messages.
# Safe to re-run.
source "$(dirname "$0")/lib.sh"

GATEWAY_HOME="${ATRIUM_HOME}/gateway"
GATEWAY_LABEL="io.atrium.gateway"
GATEWAY_PLIST="${HOME}/Library/LaunchAgents/${GATEWAY_LABEL}.plist"
OPENCLAW_BIN="$(command -v openclaw || true)"
[[ -n "${OPENCLAW_BIN}" ]] || die "openclaw not found on PATH"

mkdir -p "${GATEWAY_HOME}" "${ATRIUM_HOME}/bin"; chmod 700 "${GATEWAY_HOME}"

# 1. The command (a thin wrapper so callers need no paths).
cat > "${ATRIUM_HOME}/bin/atrium-commit" <<EOF
#!/bin/bash
exec /usr/bin/python3 "${REPO_ROOT}/gateway/atrium_commit.py" "\$@"
EOF
chmod 755 "${ATRIUM_HOME}/bin/atrium-commit"

# 2. Gateway config: where reminders are sent. The Signal recipient is read
#    from OpenClaw's owner setting and stays out of this repo.
if [[ ! -f "${GATEWAY_HOME}/config.json" ]]; then
  /usr/bin/python3 - "${GATEWAY_HOME}/config.json" "${OPENCLAW_BIN}" <<'PY'
import json, os, sys
cfg = json.load(open(os.path.expanduser("~/.openclaw/openclaw.json")))
owners = (cfg.get("commands") or {}).get("ownerAllowFrom") or []
target = next((o.split("signal:", 1)[1] for o in owners if o.startswith("signal:")), None)
if not target:
    sys.exit("no Signal owner found in OpenClaw config (commands.ownerAllowFrom)")
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as fh:
    json.dump({"signal_target": target, "openclaw": sys.argv[2]}, fh, indent=2)
PY
  say "Wrote ${GATEWAY_HOME}/config.json"
fi

# 3. LaunchAgent for the listener.
sed -e "s|@LABEL@|${GATEWAY_LABEL}|g" \
    -e "s|@SCRIPT@|${REPO_ROOT}/gateway/atrium_commit.py|g" \
    -e "s|@HOME_DIR@|${GATEWAY_HOME}|g" \
    -e "s|@PATH@|$(dirname "${OPENCLAW_BIN}"):/usr/bin:/bin:/usr/sbin:/sbin|g" \
    "${REPO_ROOT}/launchd/gateway.plist.template" > "${GATEWAY_PLIST}"
launchctl bootout "gui/$(id -u)/${GATEWAY_LABEL}" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "${GATEWAY_PLIST}"

for _ in $(seq 1 15); do
  if curl -fsS -m 3 http://127.0.0.1:3460/health >/dev/null 2>&1; then
    say "Gateway listener is up on 127.0.0.1:3460"; exit 0
  fi
  sleep 1
done
die "gateway did not answer; see ${GATEWAY_HOME}/gateway.err.log"
