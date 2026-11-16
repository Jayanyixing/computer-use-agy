#!/usr/bin/env python3
"""cua-mcp — macOS computer-use MCP server (Codex CUA-compatible surface).

Tools: list_apps, focus_app, screenshot, ax_snapshot, click, drag, scroll,
type_text, press_key, move_mouse, wait, wait_for, set_value, batch.
stdio JSON-RPC, newline-delimited.
"""
import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import time

import Quartz
from AppKit import NSApplicationActivateIgnoringOtherApps, NSWorkspace
from ApplicationServices import (
    AXIsProcessTrusted,
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    AXValueGetValue,
)

LOG = sys.stderr

STAGE_THUMBNAIL_MIN_W = 260
STAGE_THUMBNAIL_MIN_H = 220

SKIP_ROLES = {"AXGroup", "AXSplitter", "AXScrollBar", "AXUnknown"}
INTERACTIVE_ROLES = {
    "AXApplication", "AXWindow", "AXWebArea", "AXScrollArea", "AXTabGroup",
    "AXTextField", "AXTextArea", "AXSearchField", "AXButton", "AXCheckBox",
    "AXRadioButton", "AXPopUpButton", "AXComboBox", "AXSlider", "AXLink",
}


def log(*a):
    print("[cua-mcp]", *a, file=LOG, flush=True)


# ---------------------------------------------------------------- AX & App helpers


def ax_attr(el, name):
    try:
        err, val = AXUIElementCopyAttributeValue(el, name, None)
        if err == 0:
            return val
    except Exception:
        pass
    return None


def ax_pos(el):
    v = ax_attr(el, "AXPosition")
    if v is None:
        return None
    try:
        ok, p = AXValueGetValue(v, 1, None)  # kAXValueCGPointType
        return (float(p.x), float(p.y)) if ok else None
    except Exception:
        return None


def ax_size(el):
    v = ax_attr(el, "AXSize")
    if v is None:
        return None
    try:
        ok, s = AXValueGetValue(v, 2, None)  # kAXValueCGSizeType
        return (float(s.width), float(s.height)) if ok else None
    except Exception:
        return None


def running_apps():
    out = []
    for a in NSWorkspace.sharedWorkspace().runningApplications():
        try:
            out.append({
                "pid": int(a.processIdentifier()),
                "name": str(a.localizedName() or ""),
                "bundle": str(a.bundleIdentifier() or ""),
                "active": bool(a.isActive()),
                "hidden": bool(a.isHidden()),
            })
        except Exception:
            continue
    return out


def find_app(identifier):
    apps = list(NSWorkspace.sharedWorkspace().runningApplications())
    if identifier is None:
        for a in apps:
            if a.isActive():
                return a
        return None
    s = str(identifier).strip().lower()
    for a in apps:
        if s.isdigit() and int(a.processIdentifier()) == int(s):
            return a
    for a in apps:
        if (a.bundleIdentifier() or "").lower() == s:
            return a
    for a in apps:
        if (a.localizedName() or "").lower() == s:
            return a
    for a in apps:
        if s in (a.localizedName() or "").lower() or s in (a.bundleIdentifier() or "").lower():
            return a
    return None


def _activate_app(app_obj, settle_s=0.30):
    app_obj.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
    time.sleep(settle_s)


def _ensure_frontmost(app_identifier, auto_focus=True):
    """Ensure the requested app is frontmost before firing global HID events."""
    if not app_identifier:
        return None
    target = find_app(app_identifier)
    if target is None:
        raise RuntimeError(f"app not found: {app_identifier}")
    active = find_app(None)
    if active and int(active.processIdentifier()) == int(target.processIdentifier()):
        return target
    if not auto_focus:
        active_name = active.localizedName() if active else "unknown"
        raise RuntimeError(f"frontmost app is {active_name!r}, expected {target.localizedName()!r}")
    _activate_app(target, 0.30)
    return target


# ---------------------------------------------------------------- Window & Screenshot


def main_display():
    d = Quartz.CGMainDisplayID()
    b = Quartz.CGDisplayBounds(d)
    return d, float(b.size.width), float(b.size.height)


def _find_primary_window(app_obj):
    """Find the main layer-0 window for an app via CGWindowListCopyWindowInfo."""
    pid = int(app_obj.processIdentifier())
    wins = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionAll | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    )
    candidates = []
    for w in wins or []:
        if int(w.get("kCGWindowOwnerPID", 0)) != pid or int(w.get("kCGWindowLayer", -1)) != 0:
            continue
        bounds = w.get("kCGWindowBounds") or {}
        bw = float(bounds.get("Width", 0))
        bh = float(bounds.get("Height", 0))
        if bw <= 2 or bh <= 2:
            continue
        name = str(w.get("kCGWindowName") or "").strip()
        onscreen = bool(w.get("kCGWindowIsOnscreen"))
        normal_sized = bw >= STAGE_THUMBNAIL_MIN_W and bh >= STAGE_THUMBNAIL_MIN_H
        candidates.append({
            "id": int(w["kCGWindowNumber"]),
            "name": name,
            "onscreen": onscreen,
            "x": float(bounds.get("X", 0)),
            "y": float(bounds.get("Y", 0)),
            "w": bw,
            "h": bh,
            "score": (onscreen, normal_sized, bool(name), bw * bh),
        })
    if not candidates:
        return None
    candidates.sort(key=lambda item: item["score"], reverse=True)
    return candidates[0]


def _cg_display_image(d, Image):
    img = Quartz.CGDisplayCreateImage(d)
    if img is None:
        return None
    pw, ph = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
    provider = Quartz.CGImageGetDataProvider(img)
    data = Quartz.CGDataProviderCopyData(provider)
    raw = bytes(data)
    bpr = Quartz.CGImageGetBytesPerRow(img)
    mode = "RGBA" if Quartz.CGImageGetBitsPerPixel(img) == 32 else "RGB"
    return Image.frombuffer(mode, (pw, ph), raw, "raw", mode, bpr, 1).copy()


def _screencapture_cli(extra_args, Image):
    fd, tmp_path = tempfile.mkstemp(prefix="cua-sc-", suffix=".png")
    os.close(fd)
    try:
        cmd = ["/usr/sbin/screencapture", "-x", *extra_args, "-t", "png", tmp_path]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if res.returncode != 0 or not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
            raise RuntimeError(f"screencapture failed (rc={res.returncode}): {res.stderr.strip()}")
        with Image.open(tmp_path) as captured:
            return captured.convert("RGB")
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _capture_display_image(Image):
    d, w, h = main_display()
    im = _cg_display_image(d, Image)
    used_fallback = False
    if im is not None:
        lo, hi = im.convert("L").getextrema()
        if lo == hi:
            im = None
    if im is None:
        im = _screencapture_cli(["-m"], Image)
        used_fallback = True
    return im, w, h, ("screencapture" if used_fallback else "cgdisplay")


def screenshot_png(max_width=None, app=None, restore_focus=False):
    """Capture a background window (when full-sized), a temporarily focused window, or the main display."""
    from PIL import Image

    prev_app = find_app(None) if restore_focus else None
    capture_mode = "display"
    win_meta = None
    backend = "screencapture"

    if app:
        target_app = find_app(app)
        if target_app is None:
            raise RuntimeError(f"app not found: {app}")
        win = _find_primary_window(target_app)
        full_sized = bool(win and win["w"] >= STAGE_THUMBNAIL_MIN_W and win["h"] >= STAGE_THUMBNAIL_MIN_H)
        if full_sized:
            im = _screencapture_cli(["-o", "-l", str(win["id"])], Image)
            point_w, point_h = win["w"], win["h"]
            win_meta = win
            capture_mode = "background_window"
        else:
            # Stage Manager strip thumbnails (e.g. 140x169) require activating briefly to get full size.
            _activate_app(target_app, 0.35)
            try:
                win = _find_primary_window(target_app)
                if win and win["w"] >= STAGE_THUMBNAIL_MIN_W and win["h"] >= STAGE_THUMBNAIL_MIN_H:
                    im = _screencapture_cli(["-o", "-l", str(win["id"])], Image)
                    point_w, point_h = win["w"], win["h"]
                    win_meta = win
                    capture_mode = "focused_window"
                else:
                    im, point_w, point_h, backend = _capture_display_image(Image)
                    capture_mode = "focused_display"
            finally:
                if prev_app and int(prev_app.processIdentifier()) != int(target_app.processIdentifier()):
                    _activate_app(prev_app, 0.15)
    else:
        im, point_w, point_h, backend = _capture_display_image(Image)

    pw, ph = im.size[0], im.size[1]
    target = int(max_width) if max_width else int(round(point_w))
    if target > 0 and im.size[0] != target:
        im = im.resize((target, max(1, int(round(ph * target / pw)))), Image.LANCZOS)

    lo, hi = im.convert("L").getextrema()
    uniform_or_black = (lo == hi) or (hi < 20)

    buf = io.BytesIO()
    im.convert("RGB").save(buf, format="PNG", optimize=False)

    coord_scale = round(point_w / im.size[0], 6)
    is_one_to_one = abs(im.size[0] - point_w) <= 1.0
    if win_meta:
        ox, oy = win_meta["x"], win_meta["y"]
        coord_note = (
            f"window capture: screen_x = {ox} + img_x * {coord_scale}, screen_y = {oy} + img_y * {coord_scale}"
        )
    elif is_one_to_one:
        coord_note = "click/drag use SCREENSHOT coordinates 1:1 (image is already in points)"
    else:
        coord_note = f"multiply image (x,y) by {coord_scale} to get click/drag point coordinates"

    meta = {
        "pixel_width": pw,
        "pixel_height": ph,
        "point_width": point_w,
        "point_height": point_h,
        "scale": pw / point_w if point_w else 1.0,
        "returned_width": im.size[0],
        "returned_height": im.size[1],
        "coord_scale_from_image": coord_scale,
        "coord_space": coord_note,
        "capture_mode": capture_mode,
        "capture_backend": backend,
    }
    if win_meta:
        meta["window_id"] = win_meta["id"]
        meta["window_origin"] = [win_meta["x"], win_meta["y"]]
        if win_meta["name"]:
            meta["window_name"] = win_meta["name"]
    if uniform_or_black:
        meta["warning"] = (
            "screenshot is uniformly solid/blank - Screen Recording permission is probably "
            "missing or not yet inherited after restarting the host app"
        )
    return buf.getvalue(), meta


# ---------------------------------------------------------------- input


def _post(ev):
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)


def mouse_click(x, y, button="left", count=1):
    pt = (float(x), float(y))
    Quartz.CGWarpMouseCursorPosition(pt)
    time.sleep(0.05)
    down, up = (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp)
    btn = Quartz.kCGMouseButtonLeft
    if button == "right":
        down, up, btn = Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp, Quartz.kCGMouseButtonRight
    elif button == "middle":
        down, up, btn = Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp, Quartz.kCGMouseButtonCenter
    for i in range(max(1, int(count))):
        d_ev = Quartz.CGEventCreateMouseEvent(None, down, pt, btn)
        u_ev = Quartz.CGEventCreateMouseEvent(None, up, pt, btn)
        Quartz.CGEventSetIntegerValueField(d_ev, Quartz.kCGMouseEventClickState, i + 1)
        Quartz.CGEventSetIntegerValueField(u_ev, Quartz.kCGMouseEventClickState, i + 1)
        _post(d_ev)
        time.sleep(0.02)
        _post(u_ev)
        time.sleep(0.05)


def mouse_drag(x1, y1, x2, y2):
    start = (float(x1), float(y1))
    end = (float(x2), float(y2))
    Quartz.CGWarpMouseCursorPosition(start)
    time.sleep(0.05)
    _post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDown, start, Quartz.kCGMouseButtonLeft))
    steps = 18
    for i in range(1, steps + 1):
        x = start[0] + (end[0] - start[0]) * i / steps
        y = start[1] + (end[1] - start[1]) * i / steps
        _post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDragged, (x, y), Quartz.kCGMouseButtonLeft))
        time.sleep(0.012)
    _post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseUp, end, Quartz.kCGMouseButtonLeft))


def scroll(direction, amount=6, x=None, y=None):
    if x is not None and y is not None:
        Quartz.CGWarpMouseCursorPosition((float(x), float(y)))
        time.sleep(0.03)
    dy = dx = 0
    d = str(direction).lower()
    n = int(amount if amount is not None else 6)
    if d in ("up", "u"):
        dy = n
    elif d in ("down", "d"):
        dy = -n
    elif d in ("left", "l"):
        dx = -n
    elif d in ("right", "r"):
        dx = n
    else:
        raise ValueError(f"unknown scroll direction: {direction}")
    ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 2, dy, dx)
    _post(ev)


MODS = {
    "cmd": Quartz.kCGEventFlagMaskCommand,
    "command": Quartz.kCGEventFlagMaskCommand,
    "shift": Quartz.kCGEventFlagMaskShift,
    "alt": Quartz.kCGEventFlagMaskAlternate,
    "opt": Quartz.kCGEventFlagMaskAlternate,
    "option": Quartz.kCGEventFlagMaskAlternate,
    "ctrl": Quartz.kCGEventFlagMaskControl,
    "control": Quartz.kCGEventFlagMaskControl,
    "fn": Quartz.kCGEventFlagMaskSecondaryFn,
}

KEYS = {
    "return": 36, "enter": 36, "ret": 36,
    "tab": 48, "space": 49,
    "delete": 51, "backspace": 51, "del": 51, "bs": 51,
    "escape": 53, "esc": 53,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121, "forwarddelete": 117,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "-": 27, "minus": 27, "=": 24, "equal": 24,
    "[": 33, "]": 30, "\\": 42, ";": 41, "'": 39,
    ",": 43, ".": 47, "/": 44, "`": 50,
}
for c, kc in {
    "a": 0, "b": 11, "c": 8, "d": 2, "e": 14, "f": 3, "g": 5, "h": 4, "i": 34,
    "j": 38, "k": 40, "l": 37, "m": 46, "n": 45, "o": 31, "p": 35, "q": 12,
    "r": 15, "s": 1, "t": 17, "u": 32, "v": 9, "w": 13, "x": 7, "y": 16, "z": 6,
}.items():
    KEYS[c] = kc
for c, kc in {"0": 29, "1": 18, "2": 19, "3": 20, "4": 21, "5": 23, "6": 22, "7": 26, "8": 28, "9": 25}.items():
    KEYS[c] = kc


def press_key(key, modifiers=None, times=1):
    k = str(key).lower()
    code = KEYS.get(k)
    if code is None:
        raise ValueError(f"unknown key: {key}")
    flags = 0
    for m in (modifiers or []):
        flags |= MODS.get(str(m).lower(), 0)
    for _ in range(max(1, int(times or 1))):
        d = Quartz.CGEventCreateKeyboardEvent(None, code, True)
        u = Quartz.CGEventCreateKeyboardEvent(None, code, False)
        if flags:
            Quartz.CGEventSetFlags(d, flags)
            Quartz.CGEventSetFlags(u, flags)
        _post(d)
        time.sleep(0.02)
        _post(u)
        time.sleep(0.03)


def type_text(text):
    """Type arbitrary unicode via CGEventKeyboardSetUnicodeString (per chunk)."""
    text = str(text)
    for chunk_start in range(0, len(text), 16):
        chunk = text[chunk_start:chunk_start + 16]
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
            Quartz.CGEventKeyboardSetUnicodeString(ev, len(chunk), chunk)
            _post(ev)
            time.sleep(0.008)
        time.sleep(0.012)
    return len(text)


# ---------------------------------------------------------------- AX tree

AX_CACHE = {"elements": [], "app": None, "app_name": None, "stamp": 0}


def _collect_ax_nodes(app=None, max_nodes=400, max_depth=35, include_menu=False):
    """Walk an app's Accessibility tree and update AX_CACHE."""
    a = find_app(app)
    if a is None:
        raise RuntimeError(f"app not found: {app}" if app else "no active app found")
    pid = int(a.processIdentifier())
    root = AXUIElementCreateApplication(pid)
    nodes = []

    def walk(el, depth):
        if len(nodes) >= max_nodes or depth > max_depth:
            return
        role = str(ax_attr(el, "AXRole") or "")
        if role == "AXMenuBar" and not include_menu:
            return
        title = ax_attr(el, "AXTitle")
        desc = ax_attr(el, "AXDescription")
        val = ax_attr(el, "AXValue")
        rd = ax_attr(el, "AXRoleDescription")
        if isinstance(val, (int, float)) and role == "AXScrollBar":
            val = None
        if not isinstance(val, (str, int, float, bool)):
            val = None
        pos = ax_pos(el)
        size = ax_size(el)
        kids = ax_attr(el, "AXChildren") or []
        label = " ".join(x for x in [str(title or "").strip(), str(desc or "").strip()] if x)

        zero_box = bool(pos and size and (round(size[0]) <= 0 or round(size[1]) <= 0))
        has_content = bool(label) or (val not in (None, ""))
        keep = bool(role) and (role not in SKIP_ROLES) and not zero_box and (has_content or role in INTERACTIVE_ROLES)
        if keep:
            idx = len(nodes)
            nodes.append({
                "index": idx,
                "role": role,
                "label": label[:120],
                "value": (str(val)[:120] if val is not None else None),
                "frame": [round(pos[0]), round(pos[1]), round(size[0]), round(size[1])] if pos and size else None,
                "el": el,
                "roleDescription": str(rd or ""),
            })
        for kid in list(kids)[:200]:
            walk(kid, depth + 1)

    walk(root, 0)
    AX_CACHE["elements"] = nodes
    AX_CACHE["app"] = a.bundleIdentifier() or str(pid)
    AX_CACHE["app_name"] = str(a.localizedName() or "")
    AX_CACHE["stamp"] = time.time()
    return a, pid, nodes


def _format_ax_node(n):
    fr = n["frame"]
    frs = f" @{fr[0]},{fr[1]} {fr[2]}x{fr[3]}" if fr else ""
    extra = f" = {n['value']!r}" if n["value"] not in (None, "") else ""
    return f"[{n['index']}] {n['role']} {n['label']!r}{extra}{frs}"


def ax_snapshot(app=None, max_nodes=400, max_depth=35, include_menu=False):
    a, pid, nodes = _collect_ax_nodes(app, max_nodes, max_depth, include_menu)
    lines = [
        f"app={a.localizedName()} pid={pid} bundle={a.bundleIdentifier()} ax_trusted={bool(AXIsProcessTrusted())}"
    ]
    lines.extend(_format_ax_node(n) for n in nodes)
    if len(nodes) >= max_nodes:
        lines.append(f"... truncated at {max_nodes} nodes")
    return "\n".join(lines), len(nodes)


def _match_ax_nodes(nodes, label=None, role=None, value=None, exact=False):
    """Filter AX nodes by optional role, label (or static text value fallback), and value."""
    out = []
    role_q = str(role).strip().lower() if role else None
    label_q = str(label).strip().lower() if label is not None else None
    val_q = str(value).strip().lower() if value is not None else None

    for n in nodes:
        if role_q:
            nr = n["role"].lower()
            if nr != role_q and nr != f"ax{role_q}":
                continue
        if label_q is not None:
            nl = (n["label"] or "").lower()
            nv = str(n["value"] or "").lower()
            haystack = nl if nl else nv
            if exact:
                if haystack != label_q:
                    continue
            elif label_q not in haystack:
                continue
        if val_q is not None:
            nv = str(n["value"] or "").lower()
            if exact:
                if nv != val_q:
                    continue
            elif val_q not in nv:
                continue
        out.append(n)
    return out


def _resolve_node_by_args(args):
    """Resolve an AX node either from cached index or by live semantic matching."""
    if args.get("index") is not None and args.get("label") is None and args.get("role") is None:
        els = AX_CACHE["elements"]
        if not els:
            raise RuntimeError("no ax snapshot cached; call ax_snapshot first")
        i = int(args["index"])
        if i < 0 or i >= len(els):
            raise IndexError(f"index {i} out of range (0..{len(els) - 1})")
        return els[i], AX_CACHE.get("app_name")

    app_id = args.get("app")
    a, _, nodes = _collect_ax_nodes(
        app_id,
        int(args.get("max_nodes") or 400),
        int(args.get("max_depth") or 35),
        bool(args.get("include_menu", False)),
    )
    matches = _match_ax_nodes(
        nodes,
        label=args.get("label"),
        role=args.get("role"),
        value=args.get("value"),
        exact=bool(args.get("exact", False)),
    )
    if not matches:
        raise RuntimeError(
            f"no AX element matched (app={a.localizedName()!r}, label={args.get('label')!r}, role={args.get('role')!r})"
        )
    pick = int(args.get("match_index") or 0)
    if pick < 0 or pick >= len(matches):
        raise IndexError(f"match_index {pick} out of range (0..{len(matches) - 1})")
    return matches[pick], a.localizedName()


def _press_or_click_node(n, app_name=None, button="left", count=1):
    """Trigger AXPress when left single-click, falling back to center pointer click."""
    if button == "left" and int(count or 1) == 1:
        try:
            err = AXUIElementPerformAction(n["el"], "AXPress")
            if err == 0:
                return f"AXPress ok on {_format_ax_node(n)}"
        except Exception:
            pass
    fr = n["frame"]
    if fr:
        if app_name:
            _ensure_frontmost(app_name, auto_focus=True)
        mouse_click(fr[0] + fr[2] / 2.0, fr[1] + fr[3] / 2.0, button=button, count=count)
        return f"clicked center of {_format_ax_node(n)}"
    raise RuntimeError(f"element [{n['index']}] has no frame and AXPress failed")


def wait_for_ax(app=None, label=None, role=None, value=None, exact=False, timeout_ms=5000, poll_ms=200, max_nodes=400):
    """Poll an app's AX tree until a matching element appears or timeout expires."""
    if label is None and role is None and value is None:
        raise ValueError("wait_for requires at least one of label, role, or value")
    deadline = time.time() + max(100, int(timeout_ms)) / 1000.0
    interval = max(50, int(poll_ms)) / 1000.0
    while True:
        a, _, nodes = _collect_ax_nodes(app, max_nodes=max_nodes)
        matches = _match_ax_nodes(nodes, label=label, role=role, value=value, exact=exact)
        if matches:
            return f"found {len(matches)} match(es) in {a.localizedName()}: {_format_ax_node(matches[0])}"
        if time.time() >= deadline:
            raise TimeoutError(
                f"timed out after {timeout_ms}ms waiting for (app={a.localizedName()!r}, label={label!r}, role={role!r})"
            )
        time.sleep(interval)


def ax_set_value(args):
    """Set text on an AX element via AXValue, optionally falling back to focus+click+Cmd+A+type_text."""
    text = str(args["text"])
    n, app_name = _resolve_node_by_args(args)
    try:
        err = AXUIElementSetAttributeValue(n["el"], "AXValue", text)
        if err == 0:
            return f"AXValue set on {_format_ax_node(n)}"
    except Exception:
        pass
    if not bool(args.get("fallback_type", True)):
        raise RuntimeError(f"AXSetValue rejected on {_format_ax_node(n)}")
    target_app = args.get("app") or app_name
    if target_app:
        _ensure_frontmost(target_app, auto_focus=True)
    fr = n["frame"]
    if fr:
        mouse_click(fr[0] + fr[2] / 2.0, fr[1] + fr[3] / 2.0)
    else:
        AXUIElementPerformAction(n["el"], "AXPress")
    time.sleep(0.05)
    press_key("a", modifiers=["cmd"])
    n_chars = type_text(text)
    return f"fallback typed {n_chars} chars into {_format_ax_node(n)}"


# ---------------------------------------------------------------- MCP tools

TOOLS = [
    {
        "name": "list_apps",
        "description": "List running macOS applications (pid, name, bundle id, frontmost).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "focus_app",
        "description": "Bring an app to the front. identifier = app name, bundle id, or pid.",
        "inputSchema": {
            "type": "object",
            "properties": {"app": {"type": "string"}},
            "required": ["app"],
            "additionalProperties": False,
        },
    },
    {
        "name": "screenshot",
        "description": (
            "Capture an app window in the background (when full-sized) or the main display in POINTS. "
            "If app is in a Stage Manager strip thumbnail, briefly focuses it and restores focus if restore_focus=true."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Optional target app name/bundle/pid for single-window capture."},
                "max_width": {"type": "integer", "description": "Optional downscale width in px."},
                "restore_focus": {"type": "boolean", "description": "Restore previous active app if focus was needed (default false)."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "ax_snapshot",
        "description": (
            "Dump the accessibility tree of an app as indexed lines: [index] role label = value @x,y w x h. "
            "Reads background apps without stealing focus. Skips AXMenuBar and 0x0 nodes by default."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "app name / bundle id / pid; omit for frontmost"},
                "max_nodes": {"type": "integer"},
                "max_depth": {"type": "integer"},
                "include_menu": {"type": "boolean", "description": "Include AXMenuBar items (default false)."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "click",
        "description": (
            "Click by (x,y) points, cached ax_snapshot index, or live semantic match (app + label/role/value)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"},
                "y": {"type": "number"},
                "index": {"type": "integer"},
                "app": {"type": "string", "description": "Target app for semantic match or frontmost verification."},
                "label": {"type": "string", "description": "Live AX match against title/description/text."},
                "role": {"type": "string", "description": "Optional AX role filter (e.g. AXButton, AXLink, button)."},
                "value": {"type": "string"},
                "exact": {"type": "boolean"},
                "match_index": {"type": "integer"},
                "auto_focus": {"type": "boolean", "description": "Auto-focus app for coordinate clicks (default true)."},
                "button": {"type": "string", "enum": ["left", "right", "middle"]},
                "count": {"type": "integer"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "drag",
        "description": "Drag from (x1,y1) to (x2,y2) in points.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x1": {"type": "number"},
                "y1": {"type": "number"},
                "x2": {"type": "number"},
                "y2": {"type": "number"},
                "app": {"type": "string"},
            },
            "required": ["x1", "y1", "x2", "y2"],
            "additionalProperties": False,
        },
    },
    {
        "name": "scroll",
        "description": "Scroll at optional (x,y) or current pointer position. Optionally checks/focuses app first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                "amount": {"type": "integer"},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "app": {"type": "string"},
                "auto_focus": {"type": "boolean"},
            },
            "required": ["direction"],
            "additionalProperties": False,
        },
    },
    {
        "name": "type_text",
        "description": "Type unicode text into the focused element (works for CJK). Optionally verifies/focuses app.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "app": {"type": "string"},
                "auto_focus": {"type": "boolean"},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "press_key",
        "description": "Press a key (return/tab/space/escape/arrows/letters/digits/f1-f12/punctuation) with optional modifiers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string"},
                "modifiers": {"type": "array", "items": {"type": "string"}},
                "times": {"type": "integer"},
                "app": {"type": "string"},
                "auto_focus": {"type": "boolean"},
            },
            "required": ["key"],
            "additionalProperties": False,
        },
    },
    {
        "name": "move_mouse",
        "description": "Move the pointer to (x,y) in points without clicking.",
        "inputSchema": {
            "type": "object",
            "properties": {"x": {"type": "number"}, "y": {"type": "number"}},
            "required": ["x", "y"],
            "additionalProperties": False,
        },
    },
    {
        "name": "wait",
        "description": "Pause execution for ms milliseconds (0..10000) to let animations or pages settle.",
        "inputSchema": {
            "type": "object",
            "properties": {"ms": {"type": "integer"}},
            "required": ["ms"],
            "additionalProperties": False,
        },
    },
    {
        "name": "wait_for",
        "description": "Poll an app's Accessibility tree until an element matching label/role/value appears.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string"},
                "label": {"type": "string"},
                "role": {"type": "string"},
                "value": {"type": "string"},
                "exact": {"type": "boolean"},
                "timeout_ms": {"type": "integer"},
                "poll_ms": {"type": "integer"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "set_value",
        "description": "Set text on an AX element directly via AXValue (background-safe when supported), with optional typing fallback.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "app": {"type": "string"},
                "index": {"type": "integer"},
                "label": {"type": "string"},
                "role": {"type": "string"},
                "exact": {"type": "boolean"},
                "fallback_type": {"type": "boolean"},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "batch",
        "description": (
            "Execute a sequence of UI steps in one turn (focus_app, click, drag, scroll, type_text, "
            "press_key, move_mouse, wait, wait_for, set_value, ax_snapshot) with optional screenshot and focus restore."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "tool": {
                                "type": "string",
                                "enum": [
                                    "focus_app", "click", "drag", "scroll", "type_text",
                                    "press_key", "move_mouse", "wait", "wait_for",
                                    "set_value", "ax_snapshot",
                                ],
                            },
                            "args": {"type": "object"},
                        },
                        "required": ["tool"],
                        "additionalProperties": False,
                    },
                },
                "step_delay_ms": {"type": "integer", "description": "Delay between steps in ms (default 120)."},
                "include_screenshot": {"type": "boolean", "description": "Attach final screenshot (default true)."},
                "screenshot_app": {"type": "string", "description": "Optional app to screenshot (supports background window capture)."},
                "screenshot_max_width": {"type": "integer"},
                "restore_focus": {"type": "boolean", "description": "Restore previously active app when batch finishes (default false)."},
            },
            "required": ["steps"],
            "additionalProperties": False,
        },
    },
]


def ok_text(t):
    return {"content": [{"type": "text", "text": t}], "isError": False}


def _run_single_text(name, args):
    args = args or {}
    if name == "list_apps":
        apps = [a for a in running_apps() if a["name"]]
        apps.sort(key=lambda a: (not a["active"], a["name"].lower()))
        return "\n".join(
            f"pid={a['pid']:<7} {'*' if a['active'] else ' '} {a['name']} [{a['bundle']}]" for a in apps
        )
    if name == "focus_app":
        a = find_app(args.get("app"))
        if a is None:
            raise RuntimeError(f"app not found: {args.get('app')}")
        _activate_app(a, 0.35)
        return f"focused {a.localizedName()} pid={a.processIdentifier()}"
    if name == "ax_snapshot":
        txt, _ = ax_snapshot(
            args.get("app"),
            int(args.get("max_nodes") or 400),
            int(args.get("max_depth") or 35),
            bool(args.get("include_menu", False)),
        )
        return txt
    if name == "click":
        btn = args.get("button") or "left"
        cnt = args.get("count") or 1
        if args.get("x") is not None and args.get("y") is not None:
            if args.get("app"):
                _ensure_frontmost(args["app"], auto_focus=bool(args.get("auto_focus", True)))
            mouse_click(args["x"], args["y"], btn, cnt)
            return f"clicked ({args['x']},{args['y']}) button={btn} count={cnt}"
        if any(args.get(k) is not None for k in ("index", "label", "role", "value")):
            node, app_name = _resolve_node_by_args(args)
            return _press_or_click_node(node, app_name=args.get("app") or app_name, button=btn, count=cnt)
        raise ValueError("click needs (x,y), index, or semantic selector (label/role/value)")
    if name == "drag":
        if args.get("app"):
            _ensure_frontmost(args["app"], auto_focus=True)
        mouse_drag(args["x1"], args["y1"], args["x2"], args["y2"])
        return f"dragged ({args['x1']},{args['y1']}) -> ({args['x2']},{args['y2']})"
    if name == "scroll":
        if args.get("app"):
            _ensure_frontmost(args["app"], auto_focus=bool(args.get("auto_focus", True)))
        scroll(args["direction"], args.get("amount"), args.get("x"), args.get("y"))
        return f"scrolled {args['direction']} x{args.get('amount') or 6}"
    if name == "type_text":
        if args.get("app"):
            _ensure_frontmost(args["app"], auto_focus=bool(args.get("auto_focus", True)))
        n = type_text(args["text"])
        return f"typed {n} chars"
    if name == "press_key":
        if args.get("app"):
            _ensure_frontmost(args["app"], auto_focus=bool(args.get("auto_focus", True)))
        press_key(args["key"], args.get("modifiers"), args.get("times") or 1)
        return f"pressed {args['key']}" + (f" with {args['modifiers']}" if args.get("modifiers") else "")
    if name == "move_mouse":
        Quartz.CGWarpMouseCursorPosition((float(args["x"]), float(args["y"])))
        return f"moved to ({args['x']},{args['y']})"
    if name == "wait":
        ms = max(0, min(10000, int(args.get("ms") or 0)))
        time.sleep(ms / 1000.0)
        return f"waited {ms}ms"
    if name == "wait_for":
        return wait_for_ax(
            app=args.get("app"),
            label=args.get("label"),
            role=args.get("role"),
            value=args.get("value"),
            exact=bool(args.get("exact", False)),
            timeout_ms=int(args.get("timeout_ms") or 5000),
            poll_ms=int(args.get("poll_ms") or 200),
        )
    if name == "set_value":
        return ax_set_value(args)
    raise ValueError(f"unknown tool: {name}")


def call_tool(name, args):
    args = args or {}
    if name == "screenshot":
        png, meta = screenshot_png(
            max_width=args.get("max_width"),
            app=args.get("app"),
            restore_focus=bool(args.get("restore_focus", False)),
        )
        return {
            "content": [
                {"type": "image", "data": base64.b64encode(png).decode(), "mimeType": "image/png"},
                {"type": "text", "text": json.dumps(meta, ensure_ascii=False)},
            ],
            "isError": False,
        }
    if name == "batch":
        steps = args.get("steps") or []
        delay_s = max(0, min(2000, int(args.get("step_delay_ms", 120)))) / 1000.0
        include_shot = bool(args.get("include_screenshot", True))
        shot_app = args.get("screenshot_app")
        shot_w = args.get("screenshot_max_width")
        restore_focus = bool(args.get("restore_focus", False))
        prev_app = find_app(None) if restore_focus else None

        results = []
        failed = None
        for idx, step in enumerate(steps):
            st_tool = step.get("tool")
            st_args = step.get("args") or {}
            try:
                out = _run_single_text(st_tool, st_args)
                results.append(f"[{idx}] {st_tool}: {out}")
            except Exception as e:
                failed = f"[{idx}] {st_tool} ERROR {type(e).__name__}: {e}"
                results.append(failed)
                break
            if delay_s > 0 and idx < len(steps) - 1:
                time.sleep(delay_s)

        content = []
        try:
            if include_shot:
                if delay_s > 0:
                    time.sleep(delay_s)
                try:
                    png, meta = screenshot_png(max_width=shot_w, app=shot_app, restore_focus=False)
                    content.append({"type": "image", "data": base64.b64encode(png).decode(), "mimeType": "image/png"})
                    results.append(json.dumps(meta, ensure_ascii=False))
                except Exception as e:
                    results.append(f"[screenshot] ERROR {type(e).__name__}: {e}")
        finally:
            if restore_focus and prev_app:
                cur = find_app(None)
                if not cur or int(cur.processIdentifier()) != int(prev_app.processIdentifier()):
                    _activate_app(prev_app, 0.15)
                    results.append(f"[restore_focus] restored {prev_app.localizedName()}")

        content.append({"type": "text", "text": "\n".join(results)})
        return {"content": content, "isError": failed is not None}
    return ok_text(_run_single_text(name, args))


# ---------------------------------------------------------------- MCP loop


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle(msg):
    mid = msg.get("id")
    method = msg.get("method")
    if method is None:
        return
    if method == "initialize":
        pv = (msg.get("params") or {}).get("protocolVersion") or "2024-11-05"
        send({
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "protocolVersion": pv,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "cua-mcp", "version": "0.3.0"},
                "instructions": (
                    "macOS computer use. Prefer background ax_snapshot(app) and screenshot(app=...) before focusing; "
                    "use batch([...], restore_focus=true) with semantic click(app,label,role)/wait_for/set_value to run "
                    "multi-step UI flows in one turn."
                ),
            },
        })
        return
    if method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        return
    if method == "tools/call":
        p = msg.get("params") or {}
        try:
            res = call_tool(p.get("name"), p.get("arguments"))
        except Exception as e:
            log("tool error", p.get("name"), repr(e))
            res = {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
        send({"jsonrpc": "2.0", "id": mid, "result": res})
        return
    if method == "ping":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
        return
    if mid is not None:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}})


def main():
    log("start", "ax_trusted=", bool(AXIsProcessTrusted()))
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception as e:
            log("bad json", e)
            continue
        if isinstance(msg, list):
            for m in msg:
                handle(m)
        else:
            handle(msg)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
