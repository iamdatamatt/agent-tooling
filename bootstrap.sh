#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

PY=""
for cand in python3 python python3.15 python3.14 python3.13 python3.12 python3.11; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      PY="$cand"
      break
    fi
  fi
done

if [ -z "$PY" ]; then
  echo "Error: Python 3.11+ is required (for tomllib and mcp>=2)." >&2
  echo "Install via: brew install python@3.12 (macOS) or uv python install 3.12 / apt install python3.12-venv (Linux)." >&2
  exit 1
fi

exec "$PY" -m tooling bootstrap "$@"
