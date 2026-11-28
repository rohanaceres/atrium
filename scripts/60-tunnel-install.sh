#!/bin/bash
# Run the Cloudflare Tunnel as a LaunchAgent. Safe to re-run.
#
# Done once by hand before this script (needs the Cloudflare account):
#   brew install cloudflared
#   cloudflared tunnel login            # approve in the browser
#   cloudflared tunnel create atrium    # move the credentials file to
#                                       # ~/.atrium/cloudflared/atrium.json
#   write ~/.atrium/cloudflared/config.yml (tunnel id, credentials-file, ingress)
#   cloudflared tunnel route dns atrium board.<domain>
# Every published hostname must either have a Cloudflare Access application
# in front of it BEFORE this service is started, or be the intake API, which
# checks keys itself.
source "$(dirname "$0")/lib.sh"

TUNNEL_HOME="${ATRIUM_HOME}/cloudflared"
TUNNEL_LABEL="io.atrium.tunnel"
TUNNEL_PLIST="${HOME}/Library/LaunchAgents/${TUNNEL_LABEL}.plist"
CLOUDFLARED="$(command -v cloudflared || true)"
[[ -n "${CLOUDFLARED}" ]] || die "cloudflared not found; brew install cloudflared"
[[ -f "${TUNNEL_HOME}/config.yml" ]] || die "missing ${TUNNEL_HOME}/config.yml"

"${CLOUDFLARED}" tunnel --config "${TUNNEL_HOME}/config.yml" ingress validate >/dev/null \
  || die "tunnel config is invalid"

# Refuse to start if a published hostname answers without an Access login.
for host in $(awk '/hostname:/ {print $NF}' "${TUNNEL_HOME}/config.yml" | sort -u); do
  location="$(curl -s -o /dev/null -m 10 -w '%{redirect_url}' "https://${host}/" || true)"
  if [[ "${location}" == *cloudflareaccess.com/* ]]; then
    say "${host} is behind Cloudflare Access"; continue
  fi
  # The intake API protects itself with keys: it must refuse a call without one.
  port="$(awk -v h="${host}" '$NF == h {found=1; next} found && /service:/ {n=split($NF, a, ":"); print a[n]; exit}' "${TUNNEL_HOME}/config.yml")"
  code="$(curl -s -o /dev/null -m 5 -w '%{http_code}' "http://127.0.0.1:${port}/v1/requests" || true)"
  [[ "${code}" == "401" ]] \
    || die "${host} has neither a Cloudflare Access login nor key checks; not starting the tunnel"
  say "${host} refuses calls without a key"
done

# One run at a time: two sessions restarting the tunnel together lengthen the outage.
LOCK="${TUNNEL_HOME}/.install.lock"
if ! mkdir "${LOCK}" 2>/dev/null; then
  die "another tunnel install is running (remove ${LOCK} if it is stale)"
fi
trap 'rmdir "${LOCK}" 2>/dev/null' EXIT

# Every run restarts the tunnel: the published addresses are down for about 5 seconds.
say "Restarting the tunnel: every published address is unreachable for a few seconds"
new_plist="$(mktemp)"
sed -e "s|@LABEL@|${TUNNEL_LABEL}|g" \
    -e "s|@CLOUDFLARED@|${CLOUDFLARED}|g" \
    -e "s|@HOME_DIR@|${TUNNEL_HOME}|g" \
    "${REPO_ROOT}/launchd/tunnel.plist.template" > "${new_plist}"
# keep the previous run's log, so the reason it ended is not lost
[[ -s "${TUNNEL_HOME}/tunnel.err.log" ]] && mv "${TUNNEL_HOME}/tunnel.err.log" "${TUNNEL_HOME}/tunnel.err.log.prev"
if cmp -s "${new_plist}" "${TUNNEL_PLIST}" && launchctl print "gui/$(id -u)/${TUNNEL_LABEL}" >/dev/null 2>&1; then
  rm -f "${new_plist}"
  launchctl kickstart -k "gui/$(id -u)/${TUNNEL_LABEL}"     # same job, new process: only the config changed
else
  mv "${new_plist}" "${TUNNEL_PLIST}"
  launchctl bootout "gui/$(id -u)/${TUNNEL_LABEL}" 2>/dev/null || true
  # bootout returns before the old process is gone; bootstrap fails until it is.
  for _ in $(seq 1 20); do
    launchctl print "gui/$(id -u)/${TUNNEL_LABEL}" >/dev/null 2>&1 || break
    sleep 1
  done
  launchctl bootstrap "gui/$(id -u)" "${TUNNEL_PLIST}"
fi

for _ in $(seq 1 20); do
  if grep -q "Registered tunnel connection" "${TUNNEL_HOME}/tunnel.err.log" 2>/dev/null; then
    say "Tunnel is connected"; exit 0
  fi
  sleep 1
done
die "tunnel did not connect; see ${TUNNEL_HOME}/tunnel.err.log"
