#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:${PATH:-/usr/bin:/bin}"
repo="$(CDPATH= cd -P -- "$(dirname "$0")/.." && pwd)"
plugins="$HOME/.gemini/config/plugins"
target="$plugins/computer-use"

fail() { echo "$*" >&2; exit 1; }

case "${1:-}" in
  '') mode=link ;;
  --copy) mode=copy ;;
  --setup-only) mode=setup ;;
  *) fail "Usage: $0 [--copy | --setup-only]" ;;
esac
[[ $# -le 1 ]] || fail "Choose either --copy or --setup-only."

check_python() {
  "$1" -I -S -c 'import sys; sys.exit(sys.version_info < (3, 11))' ||
    fail "Python 3.11+ required. Check $1 or install uv."
}

setup() {
  local venv="$1/.venv" python="$1/.venv/bin/python"
  if [[ -e "$venv" || -L "$venv" ]]; then
    [[ ! -L "$venv" && -f "$venv/pyvenv.cfg" && -x "$python" ]] ||
      fail "Refusing to replace an unrecognized environment at $venv."
  elif command -v uv >/dev/null 2>&1; then
    uv venv --no-project --no-config --python '>=3.11' "$venv"
  else
    check_python python3
    python3 -I -m venv "$venv"
  fi
  check_python "$python"
  if command -v uv >/dev/null 2>&1; then
    uv pip install --no-config --python "$python" -r "$1/requirements.txt"
  else
    "$python" -I -m pip install --disable-pip-version-check -r "$1/requirements.txt"
  fi
}

if [[ "$mode" == setup ]]; then
  setup "$repo"
  exit 0
fi

cd "$repo"
# Ship only runtime files. Never copy the checkout's environment or local config.
shopt -s nullglob
files=(LICENSE README.md pyproject.toml requirements.txt assets/logo.svg server/*.py
       skills/computer-use/{SKILL.md,scripts/desktop,references/*.md}
       scripts/{desktop,install.sh,run-python.sh,start-mcp.sh})
shopt -u nullglob

conflict() {
  fail "Existing installation left untouched: $target. Move it aside before installing."
}

if [[ -e "$target" || -L "$target" ]]; then
  if [[ "$mode" == link && -L "$target" && "$target" -ef "$repo" ]]; then
    setup "$repo"
  elif [[ "$mode" == copy && -d "$target" && ! -L "$target" ]]; then
    [[ -x "$target/.venv/bin/python" && ! -e "$target/mcp_config.json" &&
       ! -e "$target/hooks.json" ]] || conflict
    for file in plugin.json "${files[@]}"; do
      [[ -f "$target/$file" ]] || conflict
      cmp -s "$file" "$target/$file" || conflict
    done
  else
    conflict
  fi
  echo "Already installed at $target"
  exit 0
fi

mkdir -p "$plugins"
if [[ "$mode" == link ]]; then
  setup "$repo"
  [[ ! -e "$target" && ! -L "$target" ]] || conflict
  ln -s "$repo" "$target"
else
  # A venv embeds absolute paths. Build in place and publish the manifest last.
  mkdir "$target"
  preserve_incomplete_copy() {
    local backup
    backup="$(mktemp -d "$plugins/../.computer-use-incomplete.XXXXXXXX")"
    mv "$target" "$backup/"
    echo "Incomplete copy preserved under $backup" >&2
  }
  trap preserve_incomplete_copy EXIT
  for file in "${files[@]}"; do
    mkdir -p "$target/$(dirname "$file")"
    cp -p "$file" "$target/$file"
  done
  setup "$target"
  cp -p plugin.json "$target/"
  trap - EXIT
fi
echo "Installed at $target"
