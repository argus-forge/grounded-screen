#!/bin/bash
# Step one. Print the GitHub device code on this terminal. Do not write a log.
set +x
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=registry_pin.sh
source "$ROOT/scripts/registry_pin.sh"

if ! resolve_publisher; then
  printf 'publisher missing\n' >&2
  exit 1
fi
if [[ ! -f "$MCP_PUBLISHER" || ! -x "$MCP_PUBLISHER" ]]; then
  printf 'publisher missing\n' >&2
  exit 1
fi

# A token in the environment would skip the device code. Drop those names only.
unset GITHUB_TOKEN GH_TOKEN MCP_GITHUB_TOKEN NPM_TOKEN NODE_AUTH_TOKEN MCP_PRIVATE_KEY
exec "$MCP_PUBLISHER" login github
