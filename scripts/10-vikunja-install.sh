#!/bin/bash
# Install (or upgrade) Vikunja as a local-only service on this Mac.
# Safe to re-run: it keeps the database and the existing config.
source "$(dirname "$0")/lib.sh"

need curl; need unzip; need shasum; need openssl

mkdir -p "${VIKUNJA_HOME}"/{bin,data,files,logs,backups,downloads}
chmod 700 "${ATRIUM_HOME}" "${VIKUNJA_HOME}"

# 1. Download the pinned release (skipped when already present).
zip="${VIKUNJA_HOME}/downloads/${VIKUNJA_ASSET}"
if [[ ! -f "${zip}" ]]; then
  say "Downloading ${VIKUNJA_URL}"
  curl -fL --proto '=https' -o "${zip}.part" "${VIKUNJA_URL}"
  mv "${zip}.part" "${zip}"
fi

# 2. Verify the checksum when one is pinned.
seen="$(shasum -a 256 "${zip}" | awk '{print $1}')"
if [[ -n "${VIKUNJA_SHA256}" ]]; then
  [[ "${seen}" == "${VIKUNJA_SHA256}" ]] || die "checksum mismatch: got ${seen}"
  say "Checksum matches the pinned value"
else
  warn "No checksum pinned. Set VIKUNJA_SHA256=\"${seen}\" in config/versions.env"
fi

# 3. Unpack into its own empty folder and install the binary.
stage="$(mktemp -d "${VIKUNJA_HOME}/downloads/unpack.XXXXXX")"
unzip -q -o "${zip}" -d "${stage}"
bin="$(find "${stage}" -type f -name 'vikunja*' ! -name '*.sig' ! -name '*.sha256' | head -1)"
[[ -n "${bin}" ]] || die "no vikunja binary found in the archive"
install -m 755 "${bin}" "${VIKUNJA_BIN}"
rm -rf "${stage}"
say "Installed $("${VIKUNJA_BIN}" version 2>/dev/null | head -1 || echo "${VIKUNJA_VERSION}")"

# 4. Config (written once; holds a generated secret, never committed).
if [[ ! -f "${VIKUNJA_CONFIG}" ]]; then
  say "Writing ${VIKUNJA_CONFIG}"
  umask 077
  cat > "${VIKUNJA_CONFIG}" <<EOF
service:
  interface: "${VIKUNJA_BIND}"
  publicurl: "${VIKUNJA_PUBLIC_URL}"
  JWTSecret: "$(openssl rand -hex 32)"
  timezone: "${VIKUNJA_TIMEZONE}"
  # Open only until the first account exists; then run 13-vikunja-lock-registration.sh
  enableregistration: true
  enableemailreminders: false
database:
  type: "sqlite"
  path: "${VIKUNJA_DB}"
files:
  basepath: "${VIKUNJA_HOME}/files"
log:
  path: "${VIKUNJA_HOME}/logs"
mailer:
  enabled: false
# The commitment gateway runs on this machine, so webhooks must reach 127.0.0.1.
outgoingrequests:
  allownonroutableips: true
EOF
else
  say "Keeping existing config"
fi

# 5. LaunchAgent, so it starts at login and restarts if it exits.
sed -e "s|@LABEL@|${VIKUNJA_LABEL}|g" \
    -e "s|@BIN@|${VIKUNJA_BIN}|g" \
    -e "s|@HOME_DIR@|${VIKUNJA_HOME}|g" \
    "${REPO_ROOT}/launchd/vikunja.plist.template" > "${VIKUNJA_PLIST}"
launchctl bootout "$(launchd_target)" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "${VIKUNJA_PLIST}"

# 6. Wait for it to answer.
for _ in $(seq 1 30); do
  if vikunja_healthy; then say "Vikunja is up at ${VIKUNJA_PUBLIC_URL}"; exit 0; fi
  sleep 1
done
die "Vikunja did not answer; see ${VIKUNJA_HOME}/logs"
