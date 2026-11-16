#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VENV_PY="$PLUGIN_ROOT/.venv/bin/python"
SERVER_SCRIPT="$PLUGIN_ROOT/server/cua_mcp.py"

if [[ -x "$VENV_PY" ]]; then
  exec "$VENV_PY" "$SERVER_SCRIPT"
fi

if command -v uv >/dev/null 2>&1; then
  exec uv run --project "$PLUGIN_ROOT" --quiet python "$SERVER_SCRIPT"
fi

echo "Error: $VENV_PY not found and uv is not on PATH. Run scripts/install.sh first." >&2
exit 1
