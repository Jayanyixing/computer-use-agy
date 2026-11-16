#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
PLUGIN_DIR="$HOME/.gemini/config/plugins/computer-use"
COPY_MODE=0

for arg in "$@"; do
  case "$arg" in
    --copy) COPY_MODE=1 ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

echo "[1/2] Setting up Python environment in $REPO_ROOT/.venv..."
if command -v uv >/dev/null 2>&1; then
  [[ -d "$REPO_ROOT/.venv" ]] || uv venv "$REPO_ROOT/.venv" --python 3.12
  uv pip install --python "$REPO_ROOT/.venv/bin/python" -r "$REPO_ROOT/requirements.txt"
else
  [[ -d "$REPO_ROOT/.venv" ]] || python3 -m venv "$REPO_ROOT/.venv"
  "$REPO_ROOT/.venv/bin/pip" install --upgrade pip
  "$REPO_ROOT/.venv/bin/pip" install -r "$REPO_ROOT/requirements.txt"
fi

echo "[2/2] Installing Antigravity plugin to $PLUGIN_DIR..."
mkdir -p "$(dirname "$PLUGIN_DIR")"
if [[ -L "$PLUGIN_DIR" || -f "$PLUGIN_DIR" ]]; then
  rm -f "$PLUGIN_DIR"
elif [[ -d "$PLUGIN_DIR" ]]; then
  rm -rf "$PLUGIN_DIR"
fi

if [[ "$COPY_MODE" -eq 1 ]]; then
  mkdir -p "$PLUGIN_DIR"
  rsync -a --exclude='.git' --exclude='.venv' --exclude='__pycache__' --exclude='.DS_Store' "$REPO_ROOT/" "$PLUGIN_DIR/"
  if command -v uv >/dev/null 2>&1; then
    uv venv "$PLUGIN_DIR/.venv" --python 3.12
    uv pip install --python "$PLUGIN_DIR/.venv/bin/python" -r "$PLUGIN_DIR/requirements.txt"
  else
    python3 -m venv "$PLUGIN_DIR/.venv"
    "$PLUGIN_DIR/.venv/bin/pip" install -r "$PLUGIN_DIR/requirements.txt"
  fi
  echo "Copied plugin to $PLUGIN_DIR"
else
  ln -s "$REPO_ROOT" "$PLUGIN_DIR"
  echo "Linked $PLUGIN_DIR -> $REPO_ROOT"
fi

echo ""
echo "Done! Next steps on macOS:"
echo "1. Open System Settings -> Privacy & Security:"
echo "   - Enable Antigravity under Screen Recording (录屏与系统录音)"
echo "   - Enable Antigravity under Accessibility / Device Control & Data Access (辅助功能 / 设备控制和数据访问)"
echo "2. Fully quit (Cmd+Q) and reopen Antigravity."
