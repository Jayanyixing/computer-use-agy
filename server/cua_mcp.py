#!/usr/bin/env python3
"""cua-mcp — macOS computer-use MCP server (Codex CUA-compatible surface).

Tools: list_apps, focus_app, screenshot, ax_snapshot, click, drag, scroll,
type_text, press_key, move_mouse.  stdio JSON-RPC, newline-delimited.
"""
import sys, json, base64, io, time, traceback, os

import Quartz
from AppKit import NSWorkspace, NSApplicationActivateIgnoringOtherApps
from ApplicationServices import (
    AXUIElementCreateApplication, AXUIElementCopyAttributeValue,
    AXUIElementPerformAction, AXValueGetValue, AXIsProcessTrusted,
)

LOG = sys.stderr
def log(*a):
    print("[cua-mcp]", *a, file=LOG, flush=True)

# ---------------------------------------------------------------- helpers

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
        ok, p = AXValueGetValue(v, 1, None)   # kAXValueCGPointType
        return (float(p.x), float(p.y)) if ok else None
    except Exception:
        return None

def ax_size(el):
    v = ax_attr(el, "AXSize")
    if v is None:
        return None
    try:
        ok, s = AXValueGetValue(v, 2, None)   # kAXValueCGSizeType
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
    if identifier is None:
        for a in NSWorkspace.sharedWorkspace().runningApplications():
            if a.isActive():
                return a
        return None
    s = str(identifier).strip().lower()
    apps = [a for a in NSWorkspace.sharedWorkspace().runningApplications()]
    for a in apps:  # pid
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

def main_display():
    d = Quartz.CGMainDisplayID()
    b = Quartz.CGDisplayBounds(d)
    return d, float(b.size.width), float(b.size.height)

def screenshot_png(max_width=None):
    d, w, h = main_display()
    img = Quartz.CGDisplayCreateImage(d)
    if img is None:
        raise RuntimeError("CGDisplayCreateImage returned None (missing Screen Recording permission?)")
    from PIL import Image
    pw, ph = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
    # CGImage -> PIL
    provider = Quartz.CGImageGetDataProvider(img)
    data = Quartz.CGDataProviderCopyData(provider)
    raw = bytes(data)
    bpr = Quartz.CGImageGetBytesPerRow(img)
    mode = "RGBA" if Quartz.CGImageGetBitsPerPixel(img) == 32 else "RGB"
    im = Image.frombuffer(mode, (pw, ph), raw, "raw", mode, bpr, 1)
    target = int(max_width) if max_width else int(round(w))
    if im.size[0] != target:
        im = im.resize((target, int(round(ph * target / pw))), Image.LANCZOS)
    gray = im.convert("L")
    gpx = list(gray.get_flattened_data()) if hasattr(gray, "get_flattened_data") else list(gray.getdata())
    dark = (max(gpx) < 20)
    buf = io.BytesIO()
    im.convert("RGB").save(buf, format="PNG", optimize=False)
    meta = {"pixel_width": pw, "pixel_height": ph,
            "point_width": w, "point_height": h,
            "scale": pw / w,
            "returned_width": im.size[0], "returned_height": im.size[1],
            "coord_space": "click/drag use SCREENSHOT coordinates 1:1 (image is already in points)"}
    if dark:
        meta["warning"] = ("screenshot is uniformly black - Screen Recording permission is probably missing "
                           "for the process running this MCP server")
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
        _post(d_ev); time.sleep(0.02); _post(u_ev); time.sleep(0.05)

def mouse_drag(x1, y1, x2, y2):
    start = (float(x1), float(y1)); end = (float(x2), float(y2))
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

def scroll(direction, amount=3):
    dy = dx = 0
    d = str(direction).lower()
    n = int(amount or 3)
    if d in ("up", "u"):
        dy = n
    elif d in ("down", "d"):
        dy = -n
    elif d in ("left", "l"):
        dx = -n
    elif d in ("right", "r"):
        dx = n
    ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 2, dy, dx)
    _post(ev)

MODS = {"cmd": Quartz.kCGEventFlagMaskCommand, "command": Quartz.kCGEventFlagMaskCommand,
        "shift": Quartz.kCGEventFlagMaskShift, "alt": Quartz.kCGEventFlagMaskAlternate,
        "opt": Quartz.kCGEventFlagMaskAlternate, "option": Quartz.kCGEventFlagMaskAlternate,
        "ctrl": Quartz.kCGEventFlagMaskControl, "control": Quartz.kCGEventFlagMaskControl,
        "fn": Quartz.kCGEventFlagMaskSecondaryFn}

KEYS = {
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51,
    "escape": 53, "esc": 53, "left": 123, "right": 124, "down": 125, "up": 126,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121, "forwarddelete": 117,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98,
    "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}
for c in "abcdefghijklmnopqrstuvwxyz":
    KEYS[c] = {"a":0,"b":11,"c":8,"d":2,"e":14,"f":3,"g":5,"h":4,"i":34,"j":38,"k":40,"l":37,
               "m":46,"n":45,"o":31,"p":35,"q":12,"r":15,"s":1,"t":17,"u":32,"v":9,"w":13,
               "x":7,"y":16,"z":6}[c]
for c in "0123456789":
    KEYS[c] = {"0":29,"1":18,"2":19,"3":20,"4":21,"5":23,"6":22,"7":26,"8":28,"9":25}[c]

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
            Quartz.CGEventSetFlags(d, flags); Quartz.CGEventSetFlags(u, flags)
        _post(d); time.sleep(0.02); _post(u); time.sleep(0.03)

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

AX_CACHE = {"elements": [], "app": None, "stamp": 0}

SKIP_ROLES = {"AXGroup", "AXSplitter", "AXScrollBar", "AXUnknown"}

def ax_snapshot(app=None, max_nodes=400, max_depth=14):
    a = find_app(app)
    if a is None:
        raise RuntimeError("app not found")
    pid = int(a.processIdentifier())
    root = AXUIElementCreateApplication(pid)
    nodes = []
    def walk(el, depth, path):
        if len(nodes) >= max_nodes or depth > max_depth:
            return
        role = str(ax_attr(el, "AXRole") or "")
        title = ax_attr(el, "AXTitle")
        desc = ax_attr(el, "AXDescription")
        val = ax_attr(el, "AXValue")
        rd = ax_attr(el, "AXRoleDescription")
        if isinstance(val, (int, float)) and role == "AXScrollBar":
            val = None
        if not isinstance(val, (str, int, float, bool)):
            val = None
        pos = ax_pos(el); size = ax_size(el)
        kids = ax_attr(el, "AXChildren") or []
        label = " ".join(x for x in [str(title or "").strip(), str(desc or "").strip()] if x)
        idx = None
        if role and role not in SKIP_ROLES:
            idx = len(nodes)
            nodes.append({"index": idx, "role": role, "label": label[:120],
                          "value": (str(val)[:120] if val is not None else None),
                          "frame": [round(pos[0]), round(pos[1]), round(size[0]), round(size[1])] if pos and size else None,
                          "el": el, "roleDescription": str(rd or "")})
        for kid in list(kids)[:200]:
            walk(kid, depth + 1, path + [role])
    walk(root, 0, [])
    AX_CACHE["elements"] = nodes
    AX_CACHE["app"] = a.bundleIdentifier() or str(pid)
    AX_CACHE["stamp"] = time.time()
    lines = [f"app={a.localizedName()} pid={pid} bundle={a.bundleIdentifier()}"]
    for n in nodes:
        fr = n["frame"]
        frs = f" @{fr[0]},{fr[1]} {fr[2]}x{fr[3]}" if fr else ""
        extra = f" = {n['value']!r}" if n["value"] not in (None, "") else ""
        lines.append(f"[{n['index']}] {n['role']} {n['label']!r}{extra}{frs}")
    if len(nodes) >= max_nodes:
        lines.append(f"... truncated at {max_nodes} nodes")
    return "\n".join(lines), len(nodes)

def ax_click(index):
    els = AX_CACHE["elements"]
    if not els:
        raise RuntimeError("no ax snapshot cached; call ax_snapshot first")
    i = int(index)
    if i < 0 or i >= len(els):
        raise IndexError(f"index {i} out of range (0..{len(els)-1})")
    n = els[i]
    el = n["el"]
    try:
        err = AXUIElementPerformAction(el, "AXPress")
        if err == 0:
            return f"AXPress ok on [{i}] {n['role']} {n['label']!r}"
    except Exception:
        pass
    fr = n["frame"]
    if fr:
        mouse_click(fr[0] + fr[2] / 2.0, fr[1] + fr[3] / 2.0)
        return f"clicked center of [{i}] {n['role']} {n['label']!r} at {fr}"
    raise RuntimeError(f"element [{i}] has no frame and AXPress failed")

# ---------------------------------------------------------------- MCP tools

TOOLS = [
    {"name": "list_apps", "description": "List running macOS applications (pid, name, bundle id, frontmost).",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "focus_app", "description": "Bring an app to the front. identifier = app name, bundle id, or pid.",
     "inputSchema": {"type": "object", "properties": {"app": {"type": "string"}}, "required": ["app"], "additionalProperties": False}},
    {"name": "screenshot", "description": "Capture the main display as a PNG sized in POINTS, so screenshot coordinates map 1:1 to click(x,y)/drag. Returns geometry metadata alongside the image.",
     "inputSchema": {"type": "object", "properties": {"max_width": {"type": "integer", "description": "Optional downscale width in px (default: native point width)."}}, "additionalProperties": False}},
    {"name": "ax_snapshot", "description": "Dump the accessibility tree of an app as indexed lines: [index] role label = value @x,y w x h. Use the index with click(index=...).",
     "inputSchema": {"type": "object", "properties": {"app": {"type": "string", "description": "app name / bundle id / pid; omit for frontmost"},
                                                       "max_nodes": {"type": "integer"}}, "additionalProperties": False}},
    {"name": "click", "description": "Click at screen coordinates (points) or on an element index from the last ax_snapshot.",
     "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"},
                                                       "index": {"type": "integer"},
                                                       "button": {"type": "string", "enum": ["left", "right", "middle"]},
                                                       "count": {"type": "integer"}}, "additionalProperties": False}},
    {"name": "drag", "description": "Drag from (x1,y1) to (x2,y2) in points.",
     "inputSchema": {"type": "object", "properties": {"x1": {"type": "number"}, "y1": {"type": "number"},
                                                       "x2": {"type": "number"}, "y2": {"type": "number"}},
                     "required": ["x1", "y1", "x2", "y2"], "additionalProperties": False}},
    {"name": "scroll", "description": "Scroll the focused surface. direction = up/down/left/right, amount = lines.",
     "inputSchema": {"type": "object", "properties": {"direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                                                       "amount": {"type": "integer"}}, "required": ["direction"], "additionalProperties": False}},
    {"name": "type_text", "description": "Type unicode text into the focused element (works for CJK).",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"], "additionalProperties": False}},
    {"name": "press_key", "description": "Press a key by name (return/tab/space/escape/arrows/letters/digits/f1-f12) with optional modifiers.",
     "inputSchema": {"type": "object", "properties": {"key": {"type": "string"},
                                                       "modifiers": {"type": "array", "items": {"type": "string"}},
                                                       "times": {"type": "integer"}}, "required": ["key"], "additionalProperties": False}},
    {"name": "move_mouse", "description": "Move the pointer to (x,y) in points without clicking.",
     "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}, "y": {"type": "number"}},
                     "required": ["x", "y"], "additionalProperties": False}},
]

def ok_text(t):
    return {"content": [{"type": "text", "text": t}], "isError": False}

def call_tool(name, args):
    args = args or {}
    if name == "list_apps":
        apps = [a for a in running_apps() if a["name"]]
        apps.sort(key=lambda a: (not a["active"], a["name"].lower()))
        return ok_text("\n".join(f"pid={a['pid']:<7} {'*' if a['active'] else ' '} {a['name']} [{a['bundle']}]" for a in apps))
    if name == "focus_app":
        a = find_app(args.get("app"))
        if a is None:
            raise RuntimeError(f"app not found: {args.get('app')}")
        a.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
        time.sleep(0.35)
        return ok_text(f"focused {a.localizedName()} pid={a.processIdentifier()}")
    if name == "screenshot":
        png, meta = screenshot_png(args.get("max_width"))
        return {"content": [{"type": "image", "data": base64.b64encode(png).decode(), "mimeType": "image/png"},
                            {"type": "text", "text": json.dumps(meta, ensure_ascii=False)}], "isError": False}
    if name == "ax_snapshot":
        txt, n = ax_snapshot(args.get("app"), int(args.get("max_nodes") or 400))
        return ok_text(txt)
    if name == "click":
        if args.get("index") is not None:
            return ok_text(ax_click(int(args["index"])))
        if args.get("x") is None or args.get("y") is None:
            raise ValueError("click needs (x,y) or index")
        mouse_click(args["x"], args["y"], args.get("button") or "left", args.get("count") or 1)
        return ok_text(f"clicked ({args['x']},{args['y']}) button={args.get('button') or 'left'} count={args.get('count') or 1}")
    if name == "drag":
        mouse_drag(args["x1"], args["y1"], args["x2"], args["y2"])
        return ok_text(f"dragged ({args['x1']},{args['y1']}) -> ({args['x2']},{args['y2']})")
    if name == "scroll":
        scroll(args["direction"], args.get("amount") or 3)
        return ok_text(f"scrolled {args['direction']} x{args.get('amount') or 3}")
    if name == "type_text":
        n = type_text(args["text"])
        return ok_text(f"typed {n} chars")
    if name == "press_key":
        press_key(args["key"], args.get("modifiers"), args.get("times") or 1)
        return ok_text(f"pressed {args['key']}" + (f" with {args['modifiers']}" if args.get("modifiers") else ""))
    if name == "move_mouse":
        Quartz.CGWarpMouseCursorPosition((float(args["x"]), float(args["y"])))
        return ok_text(f"moved to ({args['x']},{args['y']})")
    raise ValueError(f"unknown tool: {name}")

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
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": pv,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "cua-mcp", "version": "0.1.0"},
            "instructions": ("macOS computer use. Workflow: screenshot to see the screen, "
                             "ax_snapshot(app) for indexed elements, click(index=...) or click(x=,y=). "
                             "Click/drag take POINTS; screenshot pixels / scale = points.")}})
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
    if method in ("ping",):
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
