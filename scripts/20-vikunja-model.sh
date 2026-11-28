#!/bin/bash
# Create the commitments model: zones, columns, the assistant's account, tokens, webhooks.
# Safe to re-run.
source "$(dirname "$0")/lib.sh"
vikunja_healthy || die "Vikunja is not running; run 10-vikunja-install.sh first"
[[ -f "${VIKUNJA_HOME}/secrets/assistant.initial-password" ]] || \
  "${REPO_ROOT}/scripts/14-vikunja-create-user.sh" assistant assistant@atrium.local
/usr/bin/python3 "${REPO_ROOT}/gateway/setup_model.py"
