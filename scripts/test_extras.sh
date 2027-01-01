#!/bin/bash
# Install every optional extra into a test-only environment and run the suite.
# Exit immediately when the npm sibling or an extra is missing.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
npm="$(cd "$root/.." && pwd)/grounded-screen-npm"
if [[ ! -f "$npm/src/windows.js" ]]; then
  printf 'MISSING npm sibling %s\n' "$npm/src/windows.js" >&2
  exit 1
fi

if command -v python3.12 >/dev/null 2>&1; then
  py="python3.12"
else
  py="python3"
fi

venv="/tmp/grounded-screen-extras-venv"
live="${HOME}/.config/json-endpoint/venv"
if [[ "$(readlink -f "$venv" 2>/dev/null || true)" == "$(readlink -f "$live")" ]]; then
  printf 'REFUSED test environment is the live environment\n' >&2
  exit 1
fi

rm -rf "$venv"
"$py" -m venv "$venv"
# coinbase-agentkit>=0.7 requires x402<2. This package requires x402>=2.29.
# One resolver transaction for every extra, including agentkit, fails at once.
if ! "$venv/bin/pip" install --disable-pip-version-check --no-input --no-cache-dir \
  -e "${root}[litellm,langchain,fastmcp,mcp,agentkit,openai-agents,test]" \
  >"${venv}.agentkit.log" 2>&1; then
  if ! grep -q "coinbase-agentkit" "${venv}.agentkit.log"; then
    cat "${venv}.agentkit.log" >&2
    printf 'MISSING extra install failed\n' >&2
    exit 1
  fi
  printf 'agentkit extra conflicts: coinbase-agentkit 0.7 requires x402<2\n'
  "$venv/bin/pip" install --disable-pip-version-check --no-input --no-cache-dir \
    -e "${root}[litellm,langchain,fastmcp,mcp,openai-agents,test]" \
    fastapi backoff
else
  printf 'agentkit extra installed\n'
  "$venv/bin/pip" install --disable-pip-version-check --no-input --no-cache-dir fastapi backoff
fi

"$venv/bin/python" - << 'PY'
import importlib
import sys

wanted = {
    "litellm": "litellm",
    "langchain": "langchain",
    "fastmcp": "fastmcp",
    "mcp": "mcp",
    "openai-agents": "agents",
    "test": "pytest",
    "fastapi": "fastapi",
    "backoff": "backoff",
}
missing = []
for extra, module in wanted.items():
    try:
        importlib.import_module(module)
    except Exception:
        missing.append(extra)
if missing:
    print("MISSING extra " + " ".join(missing), file=sys.stderr)
    raise SystemExit(1)
try:
    importlib.import_module("litellm.proxy.guardrails.guardrail_registry")
except Exception as exc:
    print("MISSING litellm proxy " + type(exc).__name__, file=sys.stderr)
    raise SystemExit(1)
print("extras ok")
PY

cd "$root"
export PYTHONPATH="${root}/scripts${PYTHONPATH:+:${PYTHONPATH}}"
exec env -u GROUNDED_SCREEN_KEY -u GROUNDED_EXTRACT_KEY \
  "$venv/bin/python" -m pytest -q -ra -p fail_blank_skip --tb=line
