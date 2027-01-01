#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/run-python.sh"
run_python cua_mcp.py "$@"
