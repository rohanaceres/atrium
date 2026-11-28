#!/bin/bash
# Shared helpers. Source this from the other scripts.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck disable=SC1091
source "${REPO_ROOT}/config/versions.env"

VIKUNJA_BIN="${VIKUNJA_HOME}/bin/vikunja"
VIKUNJA_CONFIG="${VIKUNJA_HOME}/config.yml"
VIKUNJA_DB="${VIKUNJA_HOME}/data/vikunja.db"
VIKUNJA_PLIST="${HOME}/Library/LaunchAgents/${VIKUNJA_LABEL}.plist"

say()  { printf '==> %s\n' "$*"; }
warn() { printf 'WARN: %s\n' "$*" >&2; }
die()  { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

need() { command -v "$1" >/dev/null 2>&1 || die "missing required tool: $1"; }

vikunja_healthy() {
  curl -fsS -m 5 "http://${VIKUNJA_BIND}/api/v1/info" >/dev/null 2>&1
}

launchd_target() { echo "gui/$(id -u)/${VIKUNJA_LABEL}"; }
