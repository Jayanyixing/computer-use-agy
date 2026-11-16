#!/usr/bin/env python3
"""Antigravity lifecycle hooks for computer-use-agy (PostToolUse & Stop)."""
import json
import os
import re
import subprocess
import sys

SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
CUA_SERVERS = {"cua", "computer-use_cua"}
ABORT_REASONS = {"USER_CANCELED", "ERROR", "MAX_INVOCATIONS", "MAX_FORCED_INVOCATIONS"}
INPUT_TOOLS = {"click", "drag", "scroll", "type_text", "press_key", "set_value"}


def _state_path(conversation_id):
    base = (os.environ.get("PLUGIN_DATA") or "").strip()
    if not base:
        app_data = (os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or "").strip() or os.path.expanduser(
            "~/.gemini/antigravity"
        )
        base = os.path.join(app_data, "sidecar_data", "computer-use")
    return os.path.join(base, f"turn_{conversation_id}.json")


def _read_state(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _write_state(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _is_antigravity(app_name):
    s = str(app_name or "").strip().lower()
    return s in ("antigravity", "com.google.antigravity")


def _handle_post_tool(payload, state_file):
    tc = payload.get("toolCall") or {}
    args = tc.get("args") or {}
    server = str(args.get("ServerName") or "").strip()
    if server not in CUA_SERVERS:
        return
    tool = str(args.get("ToolName") or "").strip()
    t_args = args.get("Arguments") or {}
    if not isinstance(t_args, dict):
        t_args = {}

    state = _read_state(state_file)
    stolen = bool(state.get("focusStolen", False))
    target_app = state.get("lastFocusedApp")

    if tool == "focus_app":
        app = t_args.get("app")
        stolen = bool(app) and not _is_antigravity(app)
        target_app = app
    elif tool == "batch":
        if t_args.get("restore_focus"):
            stolen = False
        else:
            for st in t_args.get("steps") or []:
                st_tool = st.get("tool")
                st_args = st.get("args") or {}
                if st_tool == "focus_app" or (st_tool in INPUT_TOOLS and st_args.get("app")):
                    app = st_args.get("app")
                    stolen = bool(app) and not _is_antigravity(app)
                    target_app = app
    elif tool in INPUT_TOOLS and t_args.get("app"):
        app = t_args.get("app")
        if not _is_antigravity(app):
            stolen = True
            target_app = app

    _write_state(state_file, {"focusStolen": stolen, "lastFocusedApp": target_app, "lastTool": tool})


def _handle_stop(payload, state_file):
    state = _read_state(state_file)
    try:
        if os.path.exists(state_file):
            os.unlink(state_file)
    except OSError:
        pass

    reason = str(payload.get("terminationReason") or "").strip()
    if state.get("focusStolen") and reason in ABORT_REASONS:
        try:
            subprocess.run(["/usr/bin/open", "-a", "Antigravity"], capture_output=True, timeout=3)
        except Exception:
            pass


def main():
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    raw = sys.stdin.read().strip()
    payload = json.loads(raw) if raw else {}
    conv_id = str(payload.get("conversationId") or "").strip()
    if not conv_id or not SAFE_ID_RE.match(conv_id):
        sys.stdout.write("{}")
        return

    state_file = _state_path(conv_id)
    if event == "PostToolUse":
        _handle_post_tool(payload, state_file)
    elif event == "Stop":
        _handle_stop(payload, state_file)
    sys.stdout.write("{}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.stdout.write("{}")
