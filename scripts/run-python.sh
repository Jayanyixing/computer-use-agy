# Shared by desktop and start-mcp.sh. Only the Python entry point writes to stdout.
run_python() {
  local root script
  root="$(CDPATH= cd -P -- "$(dirname "$0")/.." && pwd)"
  script="$root/server/$1"
  shift
  if [[ -x "$root/.venv/bin/python" ]]; then
    exec "$root/.venv/bin/python" -B "$script" "$@"
  fi

  export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:${PATH:-/usr/bin:/bin}"
  if command -v uv >/dev/null 2>&1; then
    # Use uv's cache, even when the plugin is read-only or launched from a project.
    exec uv run --no-project --no-config --isolated --quiet --python '>=3.11' \
      --with-requirements "$root/requirements.txt" python -B "$script" "$@"
  fi

  echo "Missing .venv and uv. Install uv or run: bash \"$root/scripts/install.sh\" --setup-only" >&2
  exit 1
}
