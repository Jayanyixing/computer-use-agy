#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
HOOK_PY="$PLUGIN_ROOT/hooks/cua_hooks.py"

if [[ -x "$PLUGIN_ROOT/.venv/bin/python" ]]; then
  exec "$PLUGIN_ROOT/.venv/bin/python" -S "$HOOK_PY" "$@"
fi

if command -v python3 >/dev/null 2>&1; then
  exec python3 -S "$HOOK_PY" "$@"
fi

printf '{}'
