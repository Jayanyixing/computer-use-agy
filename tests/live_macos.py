#!/usr/bin/env python3
"""Opt-in background smoke test. Only the disposable fixture receives actions.

Run on an unlocked Mac from a host with Accessibility and Screen Recording.
Use a quiet pointer for about 25 seconds so independent motion is measurable.
No user window is captured and no global event is posted.
"""

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import ApplicationServices as AX
import objc
import Quartz
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from macos_monitor import watch

from server import accessibility as ax


def call(entry, *args, data=None, ok=True):
    raw = subprocess.run([str(entry), *map(str, args)], input=json.dumps(data) if data is not None else None,
                         capture_output=True, text=True, check=False, timeout=35)
    try:
        result = json.loads(raw.stdout)
    except ValueError:
        raise AssertionError((args[0], raw.returncode, raw.stderr[-500:])) from None
    assert result["ok"] is ok and (raw.returncode == 0) is ok, (args[0], result)
    return result


def preview_stop(pid, directory):
    """Press only the preview's own AX stop button and optionally keep its image."""
    assert pid > 1
    app = AX.AXUIElementCreateApplication(pid)
    wins = list(ax.attr(app, "AXWindows") or [])
    buttons = []
    pending = list(wins)
    while pending:
        el = pending.pop()
        assert ax.owner(el) == pid
        if ax.attr(el, "AXRole") == "AXButton":
            labels = [ax.attr(el, k) for k in ("AXTitle", "AXDescription")]
            if "停止" in labels or "停止操作并关闭预览" in labels:
                buttons.append(el)
        pending.extend(ax.attr(el, "AXChildren") or [])
    if directory:
        windows = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, 0)
        mine = [w for w in windows if w.get("kCGWindowOwnerPID") == pid and
                w.get("kCGWindowBounds", {}).get("Width", 0) >= 300]
        if len(mine) == 1:
            path = directory / "preview.png"
            assert not path.exists()
            subprocess.run(["/usr/sbin/screencapture", "-x", "-o", "-a", "-l",
                            str(mine[0]["kCGWindowNumber"]), str(path)], check=True, timeout=8)
    assert len(buttons) == 1, f"Expected one Stop button in preview, got {len(buttons)}"
    assert AX.AXUIElementPerformAction(buttons[0], "AXPress") == 0


def exercise(entry, msg, folder, keep, preview):
    pid, wid = msg["pid"], msg["window_id"]
    target = ("--app", pid, "--window-id", wid)

    def invoke(name, *more, **extra):
        return call(entry, name, *target, *more, **extra)

    windows = call(entry, "list_windows", "--app", pid)["windows"]
    assert wid in [w["id"] for w in windows]
    view = invoke("observe", "--marks", "--ocr", "--image", folder / "marked.png", "--max-width", 760)
    controls = {n["identifier"]: n for n in view["nodes"] if n.get("identifier")}
    field = controls["fixture.text"]
    button = controls["fixture.button"]
    secure = controls["fixture.secure"]
    assert view["pid"] == pid and view["window_id"] == wid and not view["truncated"]
    assert secure["secure"] and not {"value", "ref"}.intersection(secure)
    image = view["image"]
    assert image["redacted"] >= 1 and button["index"] in image["marks"]
    assert any("fixture" in row["text"].lower() for row in image["ocr"]), image["ocr"]
    with Image.open(image["path"]) as png:
        x, y, w, h = secure["frame"]
        ox, oy = image["window_origin"]
        sx, sy = image["coord_scale_x"], image["coord_scale_y"]
        assert png.getpixel((round((x+w/2-ox)/sx), round((y+h/2-oy)/sy))) == (0, 0, 0)
    print("window capture, numbered marks, local OCR and secure mask passed", flush=True)
    invoke("click", "--ref", button["ref"], "--dry-run")
    invoke("set_value", "--identifier", "fixture.secure", "--text", "blocked", ok=False)
    invoke("set_value", "--ref", field["ref"], "--text", "后台 🌏 字段")
    old = invoke("set_value", "--ref", field["ref"], "--text", "stale", ok=False)
    assert "Stale" in old["message"]
    invoke("type_text", "--identifier", "fixture.text", "--text", "😊")
    invoke("wait_for", "--identifier", "fixture.text", "--value", "后台 🌏 字段😊")
    assert invoke("click", "--ref", button["ref"])["status"] == "dispatched"
    steps = [
        {"tool": "wait_for", "args": {"identifier": "fixture.status", "value": "Clicked 1"}},
        {"tool": "click", "args": {"label": "Fixture Checkbox"}},
        {"tool": "wait_for", "args": {"identifier": "fixture.checkbox", "value": "1"}},
        {"tool": "scroll", "args": {"identifier": "fixture.scroll", "direction": "down"}},
    ]
    batch = invoke("batch", "--stdin", data=steps)
    assert batch["completed"][-1]["status"] == "verified"
    print("cross-command refs, UTF-16 insert, readback, AX button, checkbox and scrolling passed", flush=True)
    x, y, w, h = button["frame"]
    point = ("--image-ref", image["image_ref"], "--x", (x+w/2-ox)/sx, "--y", (y+h/2-oy)/sy)
    invoke("click", *point)
    invoke("wait_for", "--identifier", "fixture.status", "--value", "Clicked 2")
    invoke("click", "--x", ox - 1, "--y", oy, "--mode", "targeted", ok=False)
    invoke("drag", "--x1", 1, "--x2", 2, "--y1", 3, "--y2", 4, ok=False)
    invoke("batch", "--stdin", data=[
        {"tool": "click", "args": {"label": "Fixture Button"}},
        {"tool": "press_key", "args": {"key": "q", "auto_focus": True}},
    ], ok=False)
    partial = invoke("batch", "--stdin", data=[
        {"tool": "wait", "args": {"ms": 1}},
        {"tool": "wait_for", "args": {"label": "never present", "timeout_ms": 100}},
        {"tool": "click", "args": {"label": "Fixture Button"}},
    ], ok=False)
    assert partial["failed_step"] == 1 and len(partial["completed"]) == 1
    invoke("wait_for", "--identifier", "fixture.status", "--value", "Clicked 2")
    print("image-space AX hit, out-of-window rejection and batch failure stops passed", flush=True)
    if preview:
        launched = invoke("preview", "--lifetime", 45)
        invoke("move_mouse", *point, "--mode", "targeted")
        time.sleep(.5)
        preview_stop(launched["preview_pid"], folder if keep else None)
        time.sleep(.35)
    else:
        invoke("stop")
    stopped = invoke("click", "--label", "Fixture Button", ok=False)
    assert stopped["error"] == "stopped"
    invoke("resume")
    invoke("wait_for", "--identifier", "fixture.status", "--value", "Clicked 2")
    print("stop gate and explicit resume passed", flush=True)
    # PID delivery is intentionally distinguished from successful app behavior.
    targeted = invoke("click", *point, "--mode", "targeted")
    assert targeted["status"] == "dispatched"
    time.sleep(.25)
    after = invoke("observe")
    actual = next(n["value"] for n in after["nodes"] if n.get("identifier") == "fixture.status")
    assert actual == "Clicked 3", "PID click did not reach the real AppKit button."
    print("PID click received:", actual == "Clicked 3", flush=True)
    return 3 if actual == "Clicked 3" else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entry", type=Path, default=ROOT / "skills/computer-use/scripts/desktop")
    parser.add_argument("--artifacts", type=Path, help="New directory to retain only the two test images.")
    parser.add_argument("--no-preview", action="store_true")
    args = parser.parse_args()
    entry = args.entry.resolve()
    status = call(entry, "status")
    assert all(status[k] for k in ("accessibility", "screen_recording", "targeted_events")), status
    if args.artifacts:
        args.artifacts.mkdir(mode=0o700, parents=True, exist_ok=False)
    def run():
        with tempfile.TemporaryDirectory() as temp, objc.autorelease_pool():
            p = subprocess.Popen([sys.executable, "-B", "-u", str(ROOT / "tests/fixture.py"), "--lifetime", "120"],
                                 stdout=subprocess.PIPE, text=True)
            try:
                msg = json.loads(p.stdout.readline())
                assert msg["event"] == "ready" and msg["pid"] == p.pid
                assert ax.front_pid() != p.pid
                expected = exercise(entry, msg, args.artifacts or Path(temp), bool(args.artifacts), not args.no_preview)
            finally:
                p.terminate()
                output = p.communicate(timeout=5)[0]
            state = json.loads(output.splitlines()[-1])["state"]
            assert state["text"] == "后台 🌏 字段😊" and state["secure_empty"] and state["checked"]
            assert state["clicks"] == expected and state["scroll_y"] > 0
            print("fixture independently confirmed changes", flush=True)

    watch(run)


if __name__ == "__main__":
    main()
