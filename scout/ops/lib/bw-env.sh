# shellcheck shell=bash
# Source this file to read the Scout secrets that scout/ops/local/bw-load.sh put in RAM.
# Example: source scout/ops/lib/bw-env.sh || exit 3
# The file never prints a value.

scout_secrets_file="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/scout-secrets.env"
if [[ -r $scout_secrets_file ]]; then
  # shellcheck source=/dev/null
  source "$scout_secrets_file"
  unset scout_secrets_file
else
  echo "No Scout secrets are in RAM. The owner must run scout/ops/local/bw-load.sh in a terminal." >&2
  unset scout_secrets_file
  return 3 2>/dev/null || exit 3
fi
