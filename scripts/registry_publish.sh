#!/bin/bash
# Login, publish server.json for 0.3.10, then log out.
# The registry token lasts five minutes after issuance
# (registry docs/modelcontextprotocol-io/authentication.mdx).
# GitHub and PyPI wait ten minutes. npm waits fifteen. Those waits stay in publish_order.py.
# --check prints the plan and does not log in or publish.
set +x
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ "${1:-}" == "--check" ]]; then
  PY="$(command -v python3)"
  exec "$PY" "$ROOT/scripts/registry_publish.py" --check
fi

# shellcheck source=registry_pin.sh
source "$ROOT/scripts/registry_pin.sh"

if ! resolve_publisher; then
  printf 'FAILED publisher missing\n'
  exit 1
fi
if [[ ! -f "$MCP_PUBLISHER" || ! -x "$MCP_PUBLISHER" ]]; then
  printf 'FAILED publisher missing\n'
  exit 1
fi

unset GITHUB_TOKEN GH_TOKEN MCP_GITHUB_TOKEN NPM_TOKEN NODE_AUTH_TOKEN MCP_PRIVATE_KEY

if [[ -n "${REGISTRY_PYTHON:-}" ]]; then
  PY="$REGISTRY_PYTHON"
else
  PY="$(command -v python3)"
fi

export MCP_PUBLISHER
if ! "$MCP_PUBLISHER" login github; then
  printf 'FAILED login\n'
  exit 1
fi
exec "$PY" "$ROOT/scripts/registry_publish.py"
