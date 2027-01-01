"""Common desktop operations. No agent process, network client or global input."""

import json
import re
import select
import subprocess
import sys
import time
from contextlib import nullcontext
from pathlib import Path

import Quartz
from AppKit import NSWorkspace

if __package__:
    from . import accessibility as ax
    from . import commands, sessions, target_events, windows
else:
    import accessibility as ax
    import commands
    import sessions
    import target_events
    import windows


VERSION = "0.4.0"


def permissions():
    return {
        "version": VERSION, "platform": "macOS", "default_mode": "background",
        "accessibility": bool(ax.AX.AXIsProcessTrusted()),
        "screen_recording": bool(Quartz.CGPreflightScreenCaptureAccess()),
        "targeted_events": bool(Quartz.CGPreflightPostEventAccess()),
        "global_input": False, "reference_seconds": ax.REF_LIFETIME,
    }


def open_app(args):
    bundle = args["bundle"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]+", bundle) or "." not in bundle:
        raise ValueError("Use an exact application bundle ID.")
    workspace = NSWorkspace.sharedWorkspace()
    if workspace.URLForApplicationWithBundleIdentifier_(bundle) is None:
        raise ValueError("This application bundle is not installed.")
    if args.get("dry_run"):
        return {"status": "planned", "bundle": bundle}
    try:
        existing = ax.application(bundle)
    except ax.NotRunning:
        existing = None
    if existing is None:
        # -g requests background launch. The application itself can still present UI.
        out = subprocess.run(["/usr/bin/open", "-g", "-b", bundle], capture_output=True, check=False, timeout=8)
        if out.returncode:
            raise RuntimeError("Background launch failed. Check the app and its permissions.")
        for _ in range(25):
            time.sleep(.1)
            try:
                existing = ax.application(bundle)
                break
            except ax.NotRunning:
                continue
    if existing is None:
        raise ax.Unverified("Launch was requested. Check list_apps before trying again.")
    return {"status": "running", "bundle": bundle, "pid": int(existing.processIdentifier()),
            "frontmost": ax.front_pid() == int(existing.processIdentifier())}


def start_preview(target, lifetime):
    if not Quartz.CGPreflightScreenCaptureAccess():
        raise PermissionError("Screen Recording permission is required for a live preview.")
    child = subprocess.Popen(
        [sys.executable, "-B", str(Path(__file__).with_name("preview.py")),
         "--pid", str(target.pid), "--window-id", str(target.wid), "--lifetime", str(lifetime)],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
    )
    try:
        if not select.select([child.stdout], [], [], 18)[0]:
            raise TimeoutError("Preview startup timed out.")
        line = child.stdout.readline(4096)
        status = json.loads(line) if line else {}
        if status.get("ready") is not True or status.get("pid") != child.pid:
            raise RuntimeError("Preview failed. Check Accessibility, Screen Recording and the window’s accessible controls.")
        return {"status": "previewing", "preview_pid": child.pid, "lifetime": lifetime}
    except BaseException:
        if child.poll() is None:
            child.terminate()
        raise
    finally:
        child.stdout.close()


def image_reference(target, meta):
    w, h = meta["returned_width"], meta["returned_height"]
    token = target.token(int(time.time()), ("image", w, h))
    return f"{token}.{w}x{h}"


def coordinates(target, args):
    if "image_ref" not in args:
        return args
    token, _, size = args["image_ref"].rpartition(".")
    wid, issued = ax.parse_ref(token)
    if not re.fullmatch(r"[1-9]\d{0,3}x[1-9]\d{0,3}", size):
        raise ValueError("Use the complete image_ref from this window's screenshot.")
    w, h = map(int, size.split("x"))
    if wid != target.wid or token != target.token(issued, ("image", w, h)):
        raise RuntimeError("Stale image or wrong target. Capture the window again.")
    ox, oy, width, height = target.bounds
    meta = {"window_origin": [ox, oy], "point_width": width, "point_height": height,
            "returned_width": w, "returned_height": h}
    converted = args.copy()
    for x, y in (("x", "y"), ("x1", "y1"), ("x2", "y2")):
        if x in args:
            converted[x], converted[y] = windows.image_point(meta, args[x], args[y])
    return converted


def capture(target, args, public=None, partial=False):
    if not Quartz.CGPreflightScreenCaptureAccess():
        raise PermissionError("Enable Screen Recording for the host to capture a window. AX observation still works.")
    if public is None and args.get("marks"):
        nodes, partial = ax.scan(target, {})
        public = [n.public(target, int(time.time()), i) for i, n in enumerate(nodes)]
    if public is None or partial:
        # Deliberately small observation limits must never reduce masking.
        try:
            regions, partial = ax.secure_frames(target)
        except (PermissionError, RuntimeError):
            regions, partial = [], True
        if partial and not args.get("allow_unmasked"):
            raise PermissionError("Cannot check all secure regions. Use AX only or explicitly request an unmasked screenshot of a non-sensitive window.")
        public = [n for n in (public or []) if not n.get("secure")] + regions
    if args.get("marks") and not public:
        raise RuntimeError("There are no accessible controls to mark. Use screenshot with ocr instead.")
    target.check()
    if target.staged is True:
        if __package__:
            from . import screenkit
        else:
            import screenkit
        try:
            png, meta = screenkit.capture(target.pid, target.wid, target.bounds, args.get("max_width"))
        except RuntimeError as exc:
            raise RuntimeError("Stage Manager did not expose a full window image. Use observe without an image and AX controls.") from exc
    else:
        png, meta = windows.capture_window(target.pid, target.wid, args.get("max_width"))
    target.check()
    if __package__:
        from . import vision
    else:
        import vision
    png, info = vision.process(png, meta, public, marks=args.get("marks", False), ocr=args.get("ocr", False))
    meta.update(info)
    meta["image_ref"] = image_reference(target, meta)
    if partial:
        meta["privacy_warning"] = "AX inspection incomplete. Some secure regions may be unknown."
    return meta, png


def snapshot(target, args):
    nodes, partial = ax.scan(target, args)
    target.check()
    issued = int(time.time())
    public = [node.public(target, issued, i) for i, node in enumerate(nodes)]
    return {"nodes": public, "truncated": partial, "ref_ttl_seconds": ax.REF_LIFETIME,
            "window_frame": target.bounds, "stage_manager": target.staged,
            "frontmost": target.front_at_start == target.pid}


def wait_for(target, args, control):
    timeout = args.get("timeout_ms", 5000) / 1000
    deadline = time.monotonic() + timeout
    absent = args.get("state") == "absent"
    while True:
        control.check()
        target.check()
        nodes, partial = ax.scan(target, args)
        matches = [n for n in nodes if n.matches(args)]
        control.check()
        target.check()
        if (absent and not matches and not partial) or (not absent and matches):
            return {"status": "verified", "matches": len(matches), "state": "absent" if absent else "present"}
        if time.monotonic() >= deadline:
            raise TimeoutError("Condition not verified. Inspect the current state before any retry.")
        control.wait(min(args.get("poll_ms", 200) / 1000, max(0, deadline - time.monotonic())))


def point_for(node):
    if node and node.frame:
        x, y, w, h = node.frame
        return [x + w / 2, y + h / 2]
    return None


def post(target, name, data, guard):
    if not target.window["onscreen"] or (target.window.get("possible_thumbnail") and not target.staged):
        raise RuntimeError("Targeted events require a visible, normal-sized window. Use AX controls.")
    if not Quartz.CGPreflightPostEventAccess():
        raise PermissionError("Targeted events are unavailable. Check host Accessibility permission.")
    target_events.validate_event(name, data, target.bounds)
    # A key sent to a PID is routed to its first responder, never an arbitrary window.
    widget = target.check_key_window() if name == "press_key" else None

    def check():
        target.check()
        guard()
        if widget is not None and target.check_key_window() != widget:
            raise RuntimeError("Keyboard destination changed. Observe before continuing.")
        guard()

    check()
    if data.get("dry_run"):
        return {"status": "planned", "method": "pid_event"}
    try:
        target_events.post_to_window(name, data, pid=target.pid, window_id=target.wid,
                                     bounds=target.bounds, check=check)
    except Exception as exc:
        raise ax.Unverified(f"Targeted input interrupted. {exc} Verify before retrying.") from exc
    return {"status": "dispatched", "method": "pid_event",
            "verify": "The receiver may ignore targeted events. Check wait_for or observe."}


def mutate(target, name, data, control, guard):
    data = coordinates(target, data)
    if "index" in data:
        raise ValueError("Use ref from observe. Bare indexes have no identity across CLI calls.")
    guard()
    if data.get("mode") == "targeted":
        result = post(target, name, data, guard)
        pt = ([data["x2"], data["y2"]] if name == "drag" else
              [data["x"], data["y"]] if "x" in data else None)
    elif name == "drag":
        result = ax.drag(target, data)
        pt = (data["x2"], data["y2"])
    else:
        node = ax.resolve(target, data)
        target.check_element(node.el)
        pt = point_for(node)
        if name == "click" and "x" in data and node.role in ax.TEXT_ROLES:
            pt = (data["x"], data["y"])
            result = ax.select_text(target, node, data, pt)
        elif name in {"click", "action"}:
            result = ax.perform(target, node, data, ax.ACTIONS[data.get("action", "press")])
        elif name == "select_text":
            result = ax.select_match(target, node, data)
        elif name in {"set_value", "type_text"}:
            result = ax.text_edit(target, node, data, insert=name == "type_text")
        elif name == "scroll":
            result = ax.scroll(target, node, data)
        else:
            raise ValueError("No background route for this tool.")
    if not data.get("dry_run"):
        try:
            control.record(name, pt)
        except OSError:
            result["preview_warning"] = "Could not update the preview pointer."
        time.sleep(.04)
        try:
            guard()
        except (sessions.Stopped, RuntimeError) as exc:
            raise ax.Unverified(f"Input may have completed. {exc}") from exc
    return result


def failure(exc):
    if isinstance(exc, ax.Unverified):
        code = "unverified"
    elif isinstance(exc, sessions.Stopped):
        code = "stopped"
    elif isinstance(exc, PermissionError):
        code = "permission"
    elif isinstance(exc, TimeoutError):
        code = "timeout"
    elif isinstance(exc, (ValueError, TypeError)):
        code = "invalid_arguments"
    else:
        code = "unavailable"
    # Never stringify arbitrary OS/bridge exceptions containing text or screenshots.
    detail = (str(exc) if isinstance(exc, (ValueError, RuntimeError, PermissionError, TimeoutError))
              and not isinstance(exc, UnicodeError) else f"{type(exc).__name__}. Check target and permissions.")
    return {"ok": False, "error": code, "message": detail}


def run(name, args):
    """Return a JSON-compatible receipt and an optional single-window PNG."""
    commands.validate(name, args)
    if name == "status":
        return permissions(), None
    if name == "list_apps":
        return {"apps": ax.running_apps(args.get("include_helpers", False))}, None
    if name == "list_windows":
        app = ax.application(args["app"])
        pid = int(app.processIdentifier())
        return {"pid": pid, "windows": windows.list_windows(pid)}, None
    if name == "open_app":
        return open_app(args), None
    if name == "wait":
        time.sleep(args["ms"] / 1000)
        return {"waited_ms": args["ms"]}, None

    parent, steps = commands.batch_steps(args) if name == "batch" else (args, [(name, args)])
    wid = parent.get("window_id")
    for _, data in steps:
        for key in ("ref", "image_ref"):
            if key in data:
                token = data[key] if key == "ref" else data[key].rpartition(".")[0]
                ref_wid, _ = ax.parse_ref(token)
                if wid is not None and wid != ref_wid:
                    raise ValueError("References must belong to the selected window.")
                wid = ref_wid
    target = ax.Target(parent["app"], wid)
    result = target.metadata()
    if name not in ("stop", "resume"):
        if target.window.get("possible_thumbnail"):
            # Resolve logical coordinates before validating references or event bounds.
            _ = target.ax_window
        elif any("image_ref" in data for _, data in steps):
            try:
                _ = target.ax_window
            except (PermissionError, RuntimeError):
                # Explicit unmasked captures can be issued without an AX document.
                # A token that did include one will not match in this state.
                pass
    if name in ("observe", "ax_snapshot", "screenshot"):
        png = None
        if name != "screenshot":
            result.update(snapshot(target, args))
        if name == "screenshot" or args.get("include_screenshot") or args.get("marks") or args.get("ocr"):
            image, png = capture(target, args, result.get("nodes"), result.get("truncated", False))
            result["image"] = image
        return result, png

    ctl = sessions.control(target.pid, target.wid)
    if name in ("stop", "resume"):
        if name == "stop":
            ctl.stop()
        else:
            ctl.resume()
        return {**result, "status": "stopped" if name == "stop" else "resumed"}, None
    ctl.check()
    if name == "preview":
        return {**result, **start_preview(target, args.get("lifetime", 90))}, None

    original_front = target.front_at_start
    def guard():
        ctl.check()
        current = ax.front_pid()
        if original_front is None or current is None:
            raise RuntimeError("Cannot confirm foreground ownership.")
        if (original_front == target.pid) != (current == target.pid):
            raise RuntimeError("Target gained or lost foreground focus. Stop and re-observe.")

    target.before_input = guard
    # Static validation, including all coordinate ranges and key names, precedes
    # any mutation. UI-dependent selectors are resolved just before each step.
    for tool, data in steps:
        if "index" in data:
            raise ValueError("Use ref from observe. Bare indexes are bound to one MCP observation.")
        converted = coordinates(target, data)
        if data.get("mode") == "targeted":
            target_events.validate_event(tool, converted, target.bounds)
        elif tool == "drag" and not all(ax.inside(target.bounds, converted[x], converted[y])
                                       for x, y in (("x1", "y1"), ("x2", "y2"))):
            raise ValueError("Drag endpoints must be inside the selected window.")
        elif "x" in converted and not ax.inside(target.bounds, converted["x"], converted["y"]):
            raise ValueError("Point outside the selected window.")
    writing = any(tool in commands.MUTATIONS for tool, _ in steps)
    with ctl.exclusive() if writing else nullcontext():
        receipts = []
        pending_effect = False
        delay = args.get("step_delay_ms", 100) / 1000
        started = time.monotonic()
        for i, (tool, data) in enumerate(steps):
            try:
                if i:
                    ctl.wait(delay)
                if time.monotonic() - started > 60:
                    raise TimeoutError("Batch time limit reached.")
                if writing:
                    guard()
                if tool == "wait":
                    ctl.wait(data["ms"] / 1000)
                    item = {"waited_ms": data["ms"]}
                elif tool == "wait_for":
                    item = wait_for(target, data, ctl)
                    pending_effect = False
                elif tool == "ax_snapshot":
                    item = snapshot(target, data)
                else:
                    if pending_effect:
                        raise RuntimeError("Previous effect unverified. Use wait_for before further batch input.")
                    item = mutate(target, tool, data, ctl, guard)
                    pending_effect = item["status"] == "dispatched"
                if name != "batch":
                    return {**result, **item}, None
                receipts.append({"step": i, "tool": tool, **item})
            except Exception as exc:
                if name != "batch":
                    raise
                return {**result, **failure(exc), "failed_step": i, "failed_tool": tool,
                        "completed": receipts, "retry": "Inspect current state. Never replay the entire batch."}, None
        result["completed"] = receipts
        png = None
        if args.get("include_screenshot"):
            try:
                ctl.check()
                result["image"], png = capture(target, {"max_width": args.get("screenshot_max_width")})
            except Exception as exc:  # noqa: BLE001 - keep prior receipts on all native capture errors.
                return {**result, **failure(exc), "failed_tool": "screenshot",
                        "retry": "Earlier steps ran. Retry only the observation."}, None
        return result, png


def execute(name, args):
    try:
        result, image = run(name, args)
        return {"ok": True, **result}, image
    except Exception as exc:  # noqa: BLE001 - sanitize errors at the terminal and MCP boundary.
        return failure(exc), None
