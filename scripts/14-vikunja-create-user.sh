#!/bin/bash
# Create a Vikunja user with a generated initial password.
# The password is written to a private file, never printed.
# Usage: 14-vikunja-create-user.sh <username> <email>
source "$(dirname "$0")/lib.sh"
need openssl

user="${1:?username required}"
email="${2:?email required}"
secrets="${VIKUNJA_HOME}/secrets"
out="${secrets}/${user}.initial-password"

mkdir -p "${secrets}"; chmod 700 "${secrets}"
[[ -f "${out}" ]] && die "${out} already exists; user was probably created before"

umask 077
pass="$(openssl rand -base64 18 | tr -d '/+=')"
printf '%s\n' "${pass}" > "${out}"
if ! "${VIKUNJA_BIN}" user create --config "${VIKUNJA_CONFIG}" \
      -u "${user}" -e "${email}" -p "${pass}" >/dev/null 2>"${out}.err"; then
  rm -f "${out}"
  die "user creation failed; see ${out}.err"
fi
rm -f "${out}.err"
say "User '${user}' created. Initial password is in ${out}"
