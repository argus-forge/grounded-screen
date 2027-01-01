#!/bin/bash
# Pin mcp-publisher. Source this file, then call resolve_publisher.
# MCP_PUBLISHER_BIN skips the download. The URL is the pinned release.
set +x

PIN_VERSION="1.8.68"
PIN_AMD64="fa5afe0e023bebf4e009d22a719542de96854914d0337d4e619867196c31f362"
PIN_ARM64="6f25bb05dd2c50874289523e1cb2618e7df120f897beb296bb51b88932aa7612"

resolve_publisher() {
  local arch sum url cache archive stamp tmp got found
  if [[ -n "${MCP_PUBLISHER_BIN:-}" ]]; then
    MCP_PUBLISHER="$MCP_PUBLISHER_BIN"
    return 0
  fi
  arch="$(uname -m)"
  case "$arch" in
    x86_64|amd64)
      arch="amd64"
      sum="$PIN_AMD64"
      ;;
    aarch64|arm64)
      arch="arm64"
      sum="$PIN_ARM64"
      ;;
    *)
      return 1
      ;;
  esac
  cache="${TMPDIR:-/tmp}/mcp-publisher-v${PIN_VERSION}-linux-${arch}"
  mkdir -p "$cache"
  archive="${cache}/mcp-publisher.tar.gz"
  stamp="${cache}/sha256"
  if [[ -x "${cache}/mcp-publisher" && -f "$stamp" && "$(<"$stamp")" == "$sum" ]]; then
    MCP_PUBLISHER="${cache}/mcp-publisher"
    return 0
  fi
  rm -f "${cache}/mcp-publisher" "$stamp"
  url="https://github.com/modelcontextprotocol/registry/releases/download/v${PIN_VERSION}/mcp-publisher_linux_${arch}.tar.gz"
  tmp="$(mktemp "${cache}/archive.XXXXXX")"
  if ! command -v curl >/dev/null 2>&1; then
    rm -f "$tmp"
    return 1
  fi
  if ! curl -fsSL --retry 2 --retry-delay 1 -o "$tmp" "$url"; then
    rm -f "$tmp"
    return 1
  fi
  got="$(sha256sum "$tmp" | awk 'NR==1 { print $1 }')"
  if [[ "$got" != "$sum" ]]; then
    rm -f "$tmp"
    return 1
  fi
  mv "$tmp" "$archive"
  if ! tar -xzf "$archive" -C "$cache"; then
    return 1
  fi
  if [[ ! -f "${cache}/mcp-publisher" ]]; then
    found="$(find "$cache" -type f -name mcp-publisher -print -quit)"
    if [[ -z "$found" ]]; then
      return 1
    fi
    mv "$found" "${cache}/mcp-publisher"
  fi
  chmod 755 "${cache}/mcp-publisher"
  printf '%s\n' "$sum" > "$stamp"
  MCP_PUBLISHER="${cache}/mcp-publisher"
  return 0
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  set -euo pipefail
  resolve_publisher
  printf '%s\n' "$MCP_PUBLISHER"
fi
