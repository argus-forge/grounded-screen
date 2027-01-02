#!/bin/sh
# From any folder: read public main, show what would go out, and push.
# --check does the read and the list, then stops. It does not push.
set -eu
CHECK=0
if [ "${1:-}" = "--check" ] || [ "${1:-}" = "check" ]; then
  CHECK=1
fi
ROOT=$(CDPATH= cd -- "$(dirname "$0")/../.." && pwd)
cd "$ROOT"
REMOTE=$(git ls-remote origin refs/heads/main)
READ=$(printf '%s\n' "$REMOTE" | awk 'NR==1 {print $1}')
EXPECT=8b292da332d66db7084f5215c87069c16f320cf9
echo "remote_line=$REMOTE"
echo "read_origin_main=$READ"
echo "expected_main=$EXPECT"
if [ "$READ" != "$EXPECT" ]; then
  echo "main_moved=yes"
  echo "push=refused"
  exit 1
fi
echo "main_moved=no"
echo "head=$(git rev-parse HEAD)"
echo "outgoing:"
git log --oneline "$EXPECT"..HEAD
echo "files:"
git diff --stat "$EXPECT"...HEAD
if [ "$CHECK" = 1 ]; then
  echo "push=skipped"
  exit 0
fi
git push -u origin HEAD
echo "push=done"
