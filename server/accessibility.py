"""Window-bound macOS Accessibility operations shared by the skill and MCP."""

import hashlib
import json
import math
import re
import time
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

import ApplicationServices as AX
from AppKit import NSRunningApplication, NSWorkspace

if __package__:
    from . import windows
else:
    import windows


TEXT_ROLES = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"}
ACTION_ROLES = TEXT_ROLES | {
    "AXButton", "AXLink", "AXCheckBox", "AXRadioButton", "AXSlider", "AXStepper",
    "AXScrollArea", "AXPopUpButton", "AXMenuButton", "AXMenuItem", "AXTabGroup",
    "AXDisclosureTriangle", "AXRow", "AXSwitch", "AXCell", "AXColorWell",
}
# A short-lived reference can be checked in a different CLI process. Nothing
# from the user's accessibility tree is serialized to a state file.
REF_LIFETIME = 120
REF_PATTERN = re.compile(r"w([1-9]\d{0,9})\.(\d{1,12})\.([0-9a-f]{20})")
ACTIONS = {
    "press": "AXPress", "increment": "AXIncrement", "decrement": "AXDecrement",
    "show_menu": "AXShowMenu", "confirm": "AXConfirm", "scroll_to_visible": "AXScrollToVisible",
}
WINDOW_FIELDS = ("x", "y", "w", "h")


class NotRunning(RuntimeError):
    """The exact requested app was not found, as distinct from ambiguous."""


class Unverified(RuntimeError):
    """An input may have reached its target. Do not retry automatically."""


def require_ax():
    if not AX.AXIsProcessTrusted():
        raise PermissionError("Accessibility unavailable. Enable it for the host app in macOS, then restart the host.")


def attr(el, name):
    if el is None:
        return None
    err, value = AX.AXUIElementCopyAttributeValue(el, name, None)
    if err == 0:
        return value
    if err == -25200 and name == "AXSubrole" and attr(el, "AXRole") in {"AXButton", "AXCheckBox", "AXGroup"}:
        # Preview does not expose subroles for some toolbar controls.
        return None
    if err == -25200 and name == "AXDescription":
        # TextEdit returns kAXErrorFailure for this optional text-area label.
        return None
    if err in (-25205, -25212):  # kAXErrorAttributeUnsupported, kAXErrorNoValue
        return None
    raise RuntimeError(f"Accessibility read failed ({err}). Refresh the window before continuing.")


def position(el):
    pos, size = attr(el, "AXPosition"), attr(el, "AXSize")
    if pos is None or size is None:
        return None
    ok, p = AX.AXValueGetValue(pos, AX.kAXValueCGPointType, None)
    sized, s = AX.AXValueGetValue(size, AX.kAXValueCGSizeType, None)
    if ok and sized:
        coords = (p.x, p.y, s.width, s.height)
        if all(math.isfinite(v) for v in coords):
            return tuple(round(v, 2) for v in coords)
    return None


def owner(el):
    if el is not None:
        err, pid = AX.AXUIElementGetPid(el, None)
        if not err:
            return int(pid)
    return None


def is_secure(el):
    return (attr(el, "AXSubrole") == "AXSecureTextField"
            or attr(el, "AXRole") == "AXSecureTextField"
            or bool(attr(el, "AXProtectedContent")))


def writable(el, key):
    err, allowed = AX.AXUIElementIsAttributeSettable(el, key, None)
    return not err and bool(allowed)


def action_names(el):
    err, names = AX.AXUIElementCopyActionNames(el, None)
    return set(names or []) if not err else set()


def send_once(call):
    try:
        status = call()
    except Exception as exc:
        raise Unverified("Accessibility action interrupted. Observe before any retry.") from exc
    if status == AX.kAXErrorCannotComplete:
        raise Unverified("Accessibility timed out. The action may have run. Check the result first.")
    if status:
        raise RuntimeError(f"Accessibility rejected this action ({status}). No other input was sent.")


def same_bounds(a, b):
    return bool(a and b and all(abs(x - y) <= 1.5 for x, y in zip(a, b, strict=True)))


def inside(bounds, x, y):
    if not bounds:
        return False
    left, top, width, height = bounds
    return left <= x < left + width and top <= y < top + height


def application(identifier):
    if not isinstance(identifier, str) or not identifier.strip():
        raise ValueError("Use the exact app name, bundle ID or PID from list_apps.")
    key = identifier.strip().casefold()
    if key.isascii() and key.isdecimal():
        if 0 < int(key) < 2**31:
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(key))
            if app is not None and not app.isTerminated():
                return app
    else:
        matches = [app for app in NSWorkspace.sharedWorkspace().runningApplications()
                   if key in {str(app.localizedName() or "").casefold(),
                              str(app.bundleIdentifier() or "").casefold()}
                   and not app.isTerminated()]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise RuntimeError("Several running apps match. Pass an explicit PID from list_apps.")
    raise NotRunning("No running app matched. Use list_apps for an exact name, bundle ID or PID.")


def front_pid():
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    return int(app.processIdentifier()) if app else None


def running_apps(include_helpers=False):
    front = front_pid()
    apps = []
    for app in NSWorkspace.sharedWorkspace().runningApplications():
        pid = int(app.processIdentifier())
        if app.isTerminated() or pid <= 0 or not app.localizedName():
            continue
        if not include_helpers and app.activationPolicy() != 0 and pid != front:
            continue
        apps.append({"pid": pid, "name": str(app.localizedName()),
                     "bundle": str(app.bundleIdentifier() or ""),
                     "active": pid == front, "hidden": bool(app.isHidden())})
    return sorted(apps, key=lambda a: (not a["active"], a["name"].casefold()))


def stamp(app):
    date = app.launchDate()
    return (int(app.processIdentifier()), str(app.bundleIdentifier() or ""),
            round(float(date.timeIntervalSince1970()), 4) if date else None)


def digest(data):
    return hashlib.blake2s(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(),
                           digest_size=10).hexdigest()


def parse_ref(ref):
    m = REF_PATTERN.fullmatch(ref)
    if not m:
        raise ValueError("Invalid element ref. Use the complete ref from observe.")
    wid, issued = int(m[1]), int(m[2])
    if not 0 <= time.time() - issued <= REF_LIFETIME:
        raise RuntimeError("Expired ref. Observe the target window again.")
    return wid, issued


def has_window_title(el, name):
    if not name:
        return False
    title = str(attr(el, "AXTitle") or "")
    if title == name:
        return True
    # Preview appends the current page to AXTitle. Require the exact file
    # basename from AXDocument as well as the title prefix in this case.
    if title.startswith((name + " – ", name + " — ")):
        uri = urlsplit(str(attr(el, "AXDocument") or ""))
        return uri.scheme == "file" and unquote(uri.path).rsplit("/", 1)[-1] == name
    return False


class Target:
    """Pin both the process instance and its exact window for one operation."""

    def __init__(self, app, window_id=None):
        self.app = application(app)
        self.identity = stamp(self.app)
        self.pid = self.identity[0]
        self.front_at_start = front_pid()
        self._document = None
        self.window = windows.select_window(self.pid, window_id)
        self.wid = self.window["id"]
        self.bounds = tuple(self.window[k] for k in WINDOW_FIELDS)
        self.staged = False
        self.root = AX.AXUIElementCreateApplication(self.pid)
        AX.AXUIElementSetMessagingTimeout(self.root, 1.5)
        self._ax_window = None
        self.before_input = None

    def metadata(self):
        return {"app": str(self.app.localizedName() or ""), "pid": self.pid, "window_id": self.wid}

    def check(self):
        if self.app.isTerminated() or stamp(application(str(self.pid))) != self.identity:
            raise RuntimeError("Target app exited or restarted. Observe again.")
        live = windows.select_window(self.pid, self.wid)
        if any(live[k] != self.window[k] for k in (*WINDOW_FIELDS, "name", "onscreen")):
            raise RuntimeError("Window title, geometry or visibility changed. Observe again.")
        if self._ax_window is not None and (
                attr(self._ax_window, "AXTitle") != self._ax_title
                or str(attr(self._ax_window, "AXDocument") or "") != self._document
                or not same_bounds(position(self._ax_window), self.bounds)):
            raise RuntimeError("Accessibility window changed. Observe again.")

    @property
    def ax_window(self):
        if self._ax_window is not None:
            return self._ax_window
        require_ax()
        candidates = list(attr(self.root, "AXWindows") or [])
        # Public AX does not guarantee AXWindowNumber. Geometry must identify a
        # unique AX window. A title may disambiguate equal-sized stacked windows.
        matches = [w for w in candidates if owner(w) == self.pid and same_bounds(position(w), self.bounds)]
        cg_windows = windows.list_windows(self.pid)
        peers = [w for w in cg_windows if same_bounds(tuple(w[k] for k in WINDOW_FIELDS), self.bounds)]
        name = self.window["name"]
        if not matches and self.window.get("possible_thumbnail") and self.window["onscreen"] and name:
            # Stage Manager publishes a tiny transformed CG frame. Only a unique
            # title in BOTH views of this process can identify its full AX frame.
            titled = [w for w in candidates if owner(w) == self.pid and has_window_title(w, name)]
            if len(titled) == 1 and sum(w["name"] == name for w in cg_windows) == 1:
                logical = position(titled[0])
                if (logical and logical[2] > self.bounds[2] and logical[3] > self.bounds[3]
                        and not attr(titled[0], "AXMinimized")):
                    self.bounds, self.staged, matches = logical, True, titled
        if len(peers) > 1 or len(matches) > 1:
            # A hidden sibling may be present only in Window Server, not AX.
            if not name or sum(w["name"] == name for w in peers) != 1:
                raise RuntimeError("Ambiguous overlapping windows. Separate them and observe again.")
            matches = [w for w in matches if has_window_title(w, name)]
        if len(matches) != 1 or not any(w["id"] == self.wid for w in peers):
            raise RuntimeError("Cannot uniquely map this window to Accessibility. Refresh list_windows or use screenshot.")
        self._ax_title = attr(matches[0], "AXTitle")
        self._document = str(attr(matches[0], "AXDocument") or "")
        self._ax_window = matches[0]
        return self._ax_window

    def check_element(self, el):
        if owner(el) != self.pid:
            raise RuntimeError("Element no longer belongs to the target process. Observe again.")
        window = el if attr(el, "AXRole") == "AXWindow" else attr(el, "AXWindow")
        if window is None or window != self.ax_window or not same_bounds(position(window), self.bounds):
            raise RuntimeError("Element no longer belongs to this window. Observe again.")
        if is_secure(el):
            raise PermissionError("Secure control. Let the user enter sensitive information directly.")
        if attr(el, "AXEnabled") is not None and not attr(el, "AXEnabled"):
            raise RuntimeError("Control is disabled. Observe again.")

    def hit(self, x, y):
        require_ax()
        if not inside(self.bounds, x, y):
            raise ValueError("Point is outside the target window.")
        err, el = AX.AXUIElementCopyElementAtPosition(self.root, x, y, None)
        if not err and el is not None and inside(position(el), x, y):
            self.check_element(el)
            if not self.staged or attr(el, "AXRole") not in {"AXWindow", "AXMenuBar", "AXApplication"}:
                return el
        if self.staged:
            # In a Stage Manager strip the system can hit its menu bar instead
            # of the actual document. Use only one unambiguous branch of the
            # verified AX window's logical layout. Do not post any event here.
            nodes, partial = tree(self)
            hits = [n for n in nodes if (n.role in ACTION_ROLES or n.secure)
                    and inside(n.frame, x, y)]
            if not partial and hits:
                deepest = max(hits, key=lambda n: len(n.path))
                if all(deepest.path[:len(n.path)] == n.path for n in hits):
                    self.check_element(deepest.el)
                    return deepest.el
        raise RuntimeError("No reliable Accessibility hit at this point. Observe the window.")

    def check_key_window(self):
        require_ax()
        focused = attr(self.root, "AXFocusedWindow")
        widget = attr(self.root, "AXFocusedUIElement")
        if focused is None or focused != self.ax_window or widget is None:
            raise RuntimeError("Cannot verify the app's keyboard target. Use a named AX control.")
        self.check_element(widget)
        return widget

    def token(self, issued, data):
        key = digest((self.identity, self.wid, self.bounds, self.window["name"], self._document,
                      self.front_at_start == self.pid, issued, data))
        return f"w{self.wid}.{issued}.{key}"


@dataclass
class Node:
    el: object
    path: tuple
    role: str
    label: str
    value: str | None
    identifier: str
    frame: tuple | None
    secure: bool
    enabled: bool
    selection: tuple | None = None

    @classmethod
    def read(cls, el, path, role=None):
        role = str(role or attr(el, "AXRole") or "")
        secure = role == "AXSecureTextField" or attr(el, "AXSubrole") == "AXSecureTextField"
        secure = secure or bool(attr(el, "AXProtectedContent"))
        # Never query the value or children of a protected field.
        raw = None if secure else attr(el, "AXValue")
        val = str(raw) if isinstance(raw, (int, float, str)) else None
        parts = (str(attr(el, k) or "").strip() for k in ("AXTitle", "AXDescription"))
        label = " ".join(dict.fromkeys(s for s in parts if s))
        if not label and role in TEXT_ROLES and not secure:
            label = str(attr(el, "AXPlaceholderValue") or "")
        enabled = attr(el, "AXEnabled")
        selection = None
        if role in TEXT_ROLES and not secure:
            span = attr(el, "AXSelectedTextRange")
            if span is not None:
                ok, raw_range = AX.AXValueGetValue(span, AX.kAXValueCFRangeType, None)
                if ok:
                    selection = tuple(raw_range)
        return cls(el, path, role, label, val, str(attr(el, "AXIdentifier") or ""),
                   position(el), secure, enabled is None or bool(enabled), selection)

    def signature(self):
        return (self.path, self.role, self.identifier, self.label, self.value,
                self.frame, self.secure, self.enabled, self.selection)

    def ref(self, target, issued):
        return target.token(issued, self.signature())

    def public(self, target, issued, index):
        item = {"index": index, "role": self.role}
        if self.label:
            item["label"] = self.label[:180]
        if self.identifier:
            item["identifier"] = self.identifier[:180]
        if self.frame:
            item["frame"] = self.frame
        if self.selection is not None and not self.secure:
            item["selection_utf16"] = self.selection
        if self.secure:
            item["secure"] = True
        else:
            if self.value not in ("", None):
                item["value"] = self.value[:240]
                if len(self.value) > 240:
                    item["value_truncated"] = True
                    item["characters"] = len(self.value)
            if self.enabled:
                item["ref"] = self.ref(target, issued)
        if not self.enabled:
            item["enabled"] = False
        return item

    def matches(self, args):
        exact = args.get("exact", True)
        if "role" in args:
            q = args["role"].casefold()
            if self.role.casefold() not in (q, "ax" + q):
                return False
        if "identifier" in args and self.identifier != args["identifier"]:
            return False
        for key, value in (("label", self.label or self.value), ("value", self.value)):
            if key not in args:
                continue
            if value is None:
                return False
            query = args[key]
            # Text used to verify an edit must match its original case.
            if key == "label":
                query, value = query.casefold(), value.casefold()
            if not (value == query if exact else query in value):
                return False
        return True


def tree(target, max_nodes=400, max_depth=35, include_menu=False):
    """Bound both traversal and output. Incomplete trees cannot prove uniqueness."""
    require_ax()
    nodes = []
    truncated = False
    pending = [(target.ax_window, ())]
    if include_menu:
        menu = attr(target.root, "AXMenuBar")
        if menu is not None:
            pending.insert(0, (menu, (-1,)))
    start = time.monotonic()
    visited = 0
    while pending:
        if len(nodes) >= max_nodes or visited >= max_nodes * 8 + 80 or time.monotonic() - start > 8:
            truncated = True
            break
        el, path = pending.pop()
        visited += 1
        if owner(el) != target.pid:
            truncated = True
            continue
        if path and path[0] != -1:
            element_window = attr(el, "AXWindow")
            if element_window is not None and element_window != target.ax_window:
                truncated = True
                continue
        role = str(attr(el, "AXRole") or "")
        if not role:
            truncated = True
            continue
        if role == "AXMenuBar" and not include_menu:
            continue
        node = Node.read(el, path, role)
        hidden = node.frame and min(node.frame[2:]) <= 0
        if node.secure or (not hidden and (role in ACTION_ROLES or role == "AXWindow"
                                           or node.label or node.value is not None)):
            nodes.append(node)
        if node.secure:
            continue
        kids = attr(el, "AXChildren") or ()
        if not kids:
            continue
        if len(path) >= max_depth:
            truncated = True
            continue
        stop = min(len(kids), max_nodes * 2 + 64)
        if stop < len(kids):
            truncated = True
        pending.extend((kids[i], path + (i,)) for i in range(stop - 1, -1, -1))
    return nodes, truncated


def secure_frames(target):
    """Inspect only protection flags and bounds, independent of output limits."""
    pending = [target.ax_window]
    regions = []
    started = time.monotonic()
    for _ in range(5000):
        if not pending:
            return regions, False
        if time.monotonic() - started > 5:
            break
        el = pending.pop()
        if owner(el) != target.pid:
            break
        window = attr(el, "AXWindow")
        if window is not None and window != target.ax_window:
            break
        if is_secure(el):
            regions.append({"secure": True, "frame": position(el)})
            continue
        children = attr(el, "AXChildren") or ()
        if len(children) + len(pending) > 5000:
            break
        pending.extend(reversed(children))
    return regions, True


def scan(target, args):
    return tree(target, args.get("max_nodes", 400), args.get("max_depth", 35),
                args.get("include_menu", False))


def resolve(target, args):
    if "x" in args:
        return Node.read(target.hit(args["x"], args["y"]), ())
    if "ref" in args:
        wid, issued = parse_ref(args["ref"])
        if wid != target.wid:
            raise RuntimeError("Reference belongs to a different window.")
    nodes, partial = scan(target, args)
    if "ref" in args:
        matches = [n for n in nodes if n.ref(target, issued) == args["ref"]]
        if len(matches) != 1:
            raise RuntimeError("Stale or missing ref. Observe again with the same scan limits.")
        return matches[0]
    matches = [n for n in nodes if n.matches(args)]
    if not matches:
        raise RuntimeError("No matching control. Refresh observe or increase max_nodes.")
    if "match_index" in args:
        if args["match_index"] >= len(matches):
            raise ValueError("match_index out of range.")
        return matches[args["match_index"]]
    if len(matches) != 1 or partial:
        raise RuntimeError("Ambiguous or incomplete match. Observe and use a specific ref.")
    return matches[0]


def checked_node(target, node):
    target.check()
    target.check_element(node.el)
    if node.signature() != Node.read(node.el, node.path).signature():
        raise RuntimeError("Control changed during resolution. Observe again.")
    if target.before_input:
        target.before_input()


def text_index(el, point):
    """Translate a screen point using the app's own text layout, including zoom."""
    location = AX.AXValueCreate(AX.kAXValueCGPointType, point)
    err, span = AX.AXUIElementCopyParameterizedAttributeValue(el, "AXRangeForPosition", location, None)
    if err or span is None:
        raise RuntimeError("This control cannot map points to text. Observe again.")
    ok, raw = AX.AXValueGetValue(span, AX.kAXValueCFRangeType, None)
    if not ok or raw[0] < 0:
        raise RuntimeError("The point is not in selectable text.")
    return int(raw[0])


def select_text(target, node, args, start, end=None):
    """A caret click or one continuous drag inside a text control, verified via AX."""
    if node.secure or node.role not in TEXT_ROLES or not writable(node.el, "AXSelectedTextRange"):
        raise RuntimeError("Choose a selectable, non-secure text control.")
    if end is not None and target.hit(*end) != node.el:
        raise ValueError("A text drag must stay inside one control.")
    first = text_index(node.el, start)
    last = first if end is None else text_index(node.el, end)
    if first == last and end is not None:
        raise ValueError("The drag would select no text. Check the endpoints.")
    return apply_selection(target, node, args, (min(first, last), abs(last - first)))


def select_match(target, node, args):
    if node.secure or node.role not in TEXT_ROLES or node.value is None:
        raise ValueError("Choose a readable, non-secure text field.")
    if not writable(node.el, "AXSelectedTextRange"):
        raise RuntimeError("This field does not support text selection.")
    query = args["query"]
    start = -1
    for _ in range(args.get("occurrence", 0) + 1):
        start = node.value.find(query, start + 1)
        if start == -1:
            raise RuntimeError("Requested text occurrence not found. Observe again.")
    if "occurrence" not in args and node.value.find(query, start + 1) != -1:
        raise RuntimeError("The query occurs more than once. Specify a zero-based occurrence.")
    span = (len(node.value[:start].encode("utf-16-le")) // 2, len(query.encode("utf-16-le")) // 2)
    return apply_selection(target, node, args, span)


def apply_selection(target, node, args, span):
    if node.value is not None and sum(span) > len(node.value.encode("utf-16-le")) // 2:
        raise RuntimeError("The position exceeds the current text.")
    value = AX.AXValueCreate(AX.kAXValueCFRangeType, span)
    checked_node(target, node)
    result = {"method": "AXSelectedTextRange", "selection_utf16": span}
    if args.get("dry_run"):
        return {"status": "planned", **result}
    send_once(lambda: AX.AXUIElementSetAttributeValue(node.el, "AXSelectedTextRange", value))
    try:
        for delay in (0, .05, .12):
            if delay:
                time.sleep(delay)
            live = Node.read(node.el, node.path)
            if not live.secure and live.selection == span and live.value == node.value:
                if "query" in args:
                    result["ref"] = live.ref(target, int(time.time()))
                return {"status": "verified", **result}
    except Exception as exc:
        raise Unverified("The selection may have changed. Readback failed.") from exc
    raise Unverified("The requested selection was not verified. Observe the window.")


def text_edit(target, node, args, *, insert):
    if node.secure:
        raise PermissionError("Secure control. Ask the user to enter sensitive data directly.")
    if node.role not in TEXT_ROLES:
        raise ValueError("Select an editable text control.")
    key = "AXSelectedText" if insert else "AXValue"
    if not writable(node.el, key):
        raise RuntimeError(f"{key} is not writable. No keyboard fallback was attempted.")
    text = args["text"]
    expected = text
    if insert:
        if node.selection is None or node.value is None:
            raise RuntimeError("No verifiable text selection. Use set_value for a complete replacement.")
        raw = node.value.encode("utf-16-le")
        location, length = node.selection
        if location < 0 or length < 0 or 2 * (location + length) > len(raw):
            raise RuntimeError("Invalid insertion range. Observe the field again.")
        try:
            if "expected_selection" in args:
                selected = raw[2 * location:2 * (location + length)].decode("utf-16-le")
                if selected != args["expected_selection"]:
                    raise RuntimeError("The selected text does not match. Inspect the selection before typing.")
            expected = (raw[:2 * location].decode("utf-16-le") + text
                        + raw[2 * (location + length):].decode("utf-16-le"))
        except UnicodeDecodeError as exc:
            raise ValueError("Insertion would split a UTF-16 character. Observe again.") from exc
    checked_node(target, node)
    if args.get("dry_run"):
        return {"status": "planned", "method": key, "characters": len(text)}
    send_once(lambda: AX.AXUIElementSetAttributeValue(node.el, key, text))
    for delay in (0, .05, .12):
        if delay:
            time.sleep(delay)
        try:
            if is_secure(node.el):
                break
            actual = attr(node.el, "AXValue")
        except Exception as exc:
            raise Unverified("Text may have changed. Accessibility readback failed.") from exc
        if actual == expected:
            return {"status": "verified", "method": key, "characters": len(text)}
    raise Unverified("Text was submitted but readback did not match. Inspect the field before continuing.")


def perform(target, node, args, action):
    if action not in action_names(node.el):
        raise RuntimeError(f"The selected control does not offer {action}. No event fallback.")
    checked_node(target, node)
    if args.get("dry_run"):
        return {"status": "planned", "method": action}
    send_once(lambda: AX.AXUIElementPerformAction(node.el, action))
    return {"status": "dispatched", "method": action, "verify": "Check wait_for or observe before repeating."}


def scroll(target, node, args):
    direction = args["direction"]
    vertical = direction in ("up", "down")
    delta = args.get("amount", 20) / 100 * (1 if direction in ("down", "right") else -1)
    el = node.el
    for _ in range(15):
        if el is None or attr(el, "AXRole") == "AXWindow":
            break
        if attr(el, "AXRole") == "AXScrollArea":
            target.check_element(el)
            bar = attr(el, "AXVerticalScrollBar" if vertical else "AXHorizontalScrollBar")
            if bar is not None and writable(bar, "AXValue"):
                target.check_element(bar)
                start = attr(bar, "AXValue")
                if isinstance(start, bool) or not isinstance(start, (int, float)) or not 0 <= start <= 1:
                    raise RuntimeError("Scroll bar has no readable normalized value.")
                end = min(1.0, max(0.0, start + delta))
                if end == start:
                    raise RuntimeError("Already at the scroll boundary.")
                checked_node(target, node)
                if args.get("dry_run"):
                    return {"status": "planned", "method": "AXScrollBar"}
                send_once(lambda bar=bar, end=end: AX.AXUIElementSetAttributeValue(bar, "AXValue", end))
                for delay in (.04, .12):
                    time.sleep(delay)
                    try:
                        actual = attr(bar, "AXValue")
                    except Exception as exc:
                        raise Unverified("Scroll sent. Accessibility readback failed.") from exc
                    if (not isinstance(actual, bool) and isinstance(actual, (int, float)) and 0 <= actual <= 1
                            and (actual - start) * delta > 0):
                        return {"status": "verified", "method": "AXScrollBar", "fraction": round(actual, 4)}
                raise Unverified("Scroll readback did not change in the expected direction. Inspect the window.")
            action = f"AXScroll{direction.title()}ByPage"
            if "amount" not in args and action in action_names(el):
                return perform(target, Node.read(el, ()), args, action)
        el = attr(el, "AXParent")
    raise RuntimeError("No suitable scroll area. Observe and choose an AXScrollArea by ref.")


def drag(target, args):
    """Resolve a single drag against either a scroll thumb or selectable text."""
    start, end = (args["x1"], args["y1"]), (args["x2"], args["y2"])
    nodes, partial = scan(target, {})
    thumbs = [node for node in nodes if node.role == "AXValueIndicator"
              and inside(node.frame, *start) and attr(attr(node.el, "AXParent"), "AXRole") == "AXScrollBar"]
    if not thumbs:
        node = Node.read(target.hit(*start), ())
        return select_text(target, node, args, start, end)
    if len(thumbs) != 1 or partial:
        raise RuntimeError("Ambiguous scroll thumb. Observe the window again.")
    thumb = thumbs[0]
    bar = attr(thumb.el, "AXParent")
    target.check_element(bar)
    frame = position(bar)
    orientation = attr(bar, "AXOrientation")
    if orientation not in ("AXVerticalOrientation", "AXHorizontalOrientation") or not frame:
        raise RuntimeError("The scroll bar has no reliable orientation.")
    axis = 1 if orientation == "AXVerticalOrientation" else 0
    travel = frame[axis + 2] - thumb.frame[axis + 2]
    delta = end[axis] - start[axis]
    before = attr(bar, "AXValue")
    if (not writable(bar, "AXValue") or not isinstance(before, (float, int))
            or isinstance(before, bool) or not 0 <= before <= 1 or travel <= 0 or not delta):
        raise RuntimeError("Cannot move this scroll thumb in the requested direction.")
    value = min(1., max(0., before + delta / travel))
    if value == before:
        raise RuntimeError("The selected scroll thumb is already at its boundary.")
    checked_node(target, thumb)
    if args.get("dry_run"):
        return {"status": "planned", "method": "AXScrollBar", "fraction": round(value, 4)}
    send_once(lambda: AX.AXUIElementSetAttributeValue(bar, "AXValue", value))
    try:
        for delay in (.04, .1, .2):
            time.sleep(delay)
            after, moved = attr(bar, "AXValue"), position(thumb.el)
            if (isinstance(after, (float, int)) and not isinstance(after, bool) and 0 <= after <= 1
                    and (after - before) * delta > 0 and moved and (moved[axis] - thumb.frame[axis]) * delta > 0):
                return {"status": "verified", "method": "AXScrollBar", "fraction": round(after, 4),
                        "thumb_delta": round(moved[axis] - thumb.frame[axis], 2)}
    except Exception as exc:
        raise Unverified("Scroll thumb may have moved. Readback failed.") from exc
    raise Unverified("The scroll thumb's actual movement could not be verified. Observe again.")
