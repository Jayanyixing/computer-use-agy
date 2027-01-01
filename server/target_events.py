"""Explicit process-local input. The caller owns window identity and focus checks."""
import math
import time
from dataclasses import dataclass

import Quartz
from AppKit import NSEvent
from Foundation import NSProcessInfo

# Match the existing tool's physical key names. Never infer Shift or a layout.
MODS = {
    "cmd": Quartz.kCGEventFlagMaskCommand, "command": Quartz.kCGEventFlagMaskCommand,
    "shift": Quartz.kCGEventFlagMaskShift,
    "alt": Quartz.kCGEventFlagMaskAlternate, "opt": Quartz.kCGEventFlagMaskAlternate,
    "option": Quartz.kCGEventFlagMaskAlternate,
    "ctrl": Quartz.kCGEventFlagMaskControl, "control": Quartz.kCGEventFlagMaskControl,
    "fn": Quartz.kCGEventFlagMaskSecondaryFn,
}
KEYS = {
    "return": 36, "enter": 36, "ret": 36, "tab": 48, "space": 49,
    "delete": 51, "backspace": 51, "del": 51, "bs": 51, "escape": 53, "esc": 53,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121, "forwarddelete": 117,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "-": 27, "minus": 27, "=": 24, "equal": 24,
    "[": 33, "]": 30, "\\": 42, ";": 41, "'": 39,
    ",": 43, ".": 47, "/": 44, "`": 50,
    "a": 0, "b": 11, "c": 8, "d": 2, "e": 14, "f": 3, "g": 5, "h": 4, "i": 34,
    "j": 38, "k": 40, "l": 37, "m": 46, "n": 45, "o": 31, "p": 35, "q": 12,
    "r": 15, "s": 1, "t": 17, "u": 32, "v": 9, "w": 13, "x": 7, "y": 16, "z": 6,
    "0": 29, "1": 18, "2": 19, "3": 20, "4": 21, "5": 23, "6": 22, "7": 26,
    "8": 28, "9": 25,
}
_BUTTONS = {
    "left": (Quartz.kCGMouseButtonLeft, Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp),
    "right": (Quartz.kCGMouseButtonRight, Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp),
    "middle": (Quartz.kCGMouseButtonCenter, Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp),
}
_DIRECTIONS = {
    "up": (1, 0), "down": (-1, 0), "left": (0, -1), "right": (0, 1),
    "u": (1, 0), "d": (-1, 0), "l": (0, -1), "r": (0, 1),
}
_WINDOW_FIELDS = (
    Quartz.kCGMouseEventWindowUnderMousePointer,
    Quartz.kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent,
)


def _integer(value, name, limit):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= limit:
        raise ValueError(f"{name} must be an integer in 1..{limit}")
    return value


def _number(value, name):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            if math.isfinite(value):
                return float(value)
        except OverflowError:
            pass
    raise ValueError(f"{name} must be an explicit finite number in screen points")


def _choice(value, name, options):
    if not isinstance(value, str) or value.lower() not in options:
        raise ValueError(f"unknown {name}: {value!r}")
    return options[value.lower()]


@dataclass(frozen=True)
class _Action:
    points: tuple[tuple[float, float], ...] = ()
    count: int = 1
    button: tuple[int, int, int] = _BUTTONS["left"]
    wheel: tuple[int, int] = (0, 0)
    key: int | None = None
    flags: int = 0


def _prepare(tool, args, bounds):
    if tool not in ("click", "drag", "move_mouse", "scroll", "press_key"):
        raise ValueError(f"unsupported targeted event: {tool!r}")
    if not isinstance(args, dict):
        raise TypeError("event arguments must be an object")
    if not isinstance(bounds, (tuple, list)) or len(bounds) != 4:
        raise ValueError("window bounds must be (x, y, width, height)")
    left, top, width, height = (_number(n, "window bounds") for n in bounds)
    right, bottom = left + width, top + height
    if not (left < right < math.inf and top < bottom < math.inf):
        raise ValueError("window bounds must have a positive finite size")

    mods = args.get("modifiers", [])
    if not isinstance(mods, list):
        raise TypeError("modifiers must be an array of key names")
    flags = 0
    for mod in mods:
        flags |= _choice(mod, "modifier", MODS)
    if tool == "press_key":
        code = _choice(args.get("key"), "key", KEYS)
        return _Action(key=code, flags=flags, count=_integer(args.get("times", 1), "times", 20))
    if mods and tool not in {"click", "drag"}:
        raise ValueError("This pointer event does not support modifiers.")

    def point(x, y):
        if not (left <= x < right and top <= y < bottom):
            raise ValueError(f"point ({x}, {y}) outside target window")
        return x, y

    def coord(name):
        return _number(args.get(name), name)

    if tool == "drag":
        start = point(coord("x1"), coord("y1"))
        end = point(coord("x2"), coord("y2"))
        x, y = start
        dx, dy = end[0] - x, end[1] - y
        steps = tuple(point(x + dx * (i / 18), y + dy * (i / 18)) for i in range(1, 18))
        return _Action(points=(start, *steps, end), flags=flags)

    points = (point(coord("x"), coord("y")),)
    if tool == "click":
        button = _choice(args.get("button", "left"), "button", _BUTTONS)
        return _Action(points, count=_integer(args.get("count", 1), "count", 3), button=button, flags=flags)
    if tool == "scroll":
        dy, dx = _choice(args.get("direction"), "scroll direction", _DIRECTIONS)
        amount = _integer(args.get("amount", 6), "amount", 100)
        return _Action(points, wheel=(dy * amount, dx * amount))
    return _Action(points)


def validate_event(tool, args, bounds) -> None:
    """Run the same checks as posting without creating an event source."""
    _prepare(tool, args, bounds)


def _window_event(source, kind, point, button, window_id, bounds, clicks, number):
    # CGEventCreateMouseEvent + fields 91/92 alone reaches NSApplication with
    # windowNumber == 0. Use a real NSEvent carrying the recipient's window ID.
    # The sender owns no such NSWindow: its bridge flips Y against the primary
    # display. Encode top-left *window* coordinates for the receiving AppKit.
    x, y = point[0] - bounds[0], point[1] - bounds[1]
    height = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID()).size.height
    location = (x, height - y)
    pressed = kind in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventOtherMouseDown,
                       Quartz.kCGEventRightMouseDown, Quartz.kCGEventLeftMouseDragged)
    ns = NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
        kind, location, 0, NSProcessInfo.processInfo().systemUptime(), window_id,
        None, number, clicks, 1.0 if pressed else 0.0)
    if ns is None or ns.windowNumber() != window_id or ns.CGEvent() is None:
        raise RuntimeError("AppKit could not construct a window-bound event.")
    event = Quartz.CGEventCreateCopy(ns.CGEvent())
    Quartz.CGEventSetSource(event, source)
    Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventButtonNumber, button)
    # CGEventSetLocation would erase the embedded window-local position.
    encoded = Quartz.CGEventGetLocation(event)
    if abs(encoded.x - x) > .5 or abs(encoded.y - y) > .5:
        raise RuntimeError("AppKit could not preserve the window-local point.")
    return event


def post_to_window(tool, args, *, pid, window_id, bounds, check) -> str:
    """Post to a checked PID. Only the receiving app can confirm the effect."""
    _integer(pid, "pid", 2**31 - 1)
    _integer(window_id, "window_id", 2**32 - 1)
    action = _prepare(tool, args, bounds)
    source = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStatePrivate)
    if source is None:
        raise RuntimeError("could not create a private event source")
    Quartz.CGEventSourceSetLocalEventsSuppressionInterval(source, 0.0)
    button, down, up = action.button
    last_drag_point = None

    def send(event, clicks=0):
        nonlocal last_drag_point
        if event is None:
            raise RuntimeError(f"could not create targeted {tool} event")
        Quartz.CGEventSetFlags(event, action.flags)
        if action.points:
            if tool == "scroll":
                Quartz.CGEventSetLocation(event, action.points[0])
            # Some Quartz event types silently discard the window fields.
            for field in _WINDOW_FIELDS:
                Quartz.CGEventSetIntegerValueField(event, field, window_id)
            if any(Quartz.CGEventGetIntegerValueField(event, f) != window_id for f in _WINDOW_FIELDS):
                suggestion = " Use the default AX scroll instead." if tool == "scroll" else ""
                raise RuntimeError(f"Quartz could not bind {tool} to the target window.{suggestion}")
            if clicks:
                Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, clicks)
        try:
            if check() is False:
                raise RuntimeError("target validation failed")
        except BaseException:
            # A failed identity/focus check forbids even a cleanup mouse-up.
            last_drag_point = None
            raise
        Quartz.CGEventPostToPid(pid, event)

    number = int(time.monotonic() * 1000) % 32000 + 1

    def mouse(kind, point, clicks=0):
        send(_window_event(source, kind, point, button, window_id, bounds, clicks, number), clicks)

    if tool == "press_key":
        for i in range(action.count):
            if i:
                time.sleep(0.03)
            send(Quartz.CGEventCreateKeyboardEvent(source, action.key, True))
            time.sleep(0.02)
            send(Quartz.CGEventCreateKeyboardEvent(source, action.key, False))
    elif tool == "click":
        for i in range(1, action.count + 1):
            if i > 1:
                time.sleep(0.05)
            mouse(down, action.points[0], i)
            time.sleep(0.02)
            mouse(up, action.points[0], i)
    elif tool == "drag":
        mouse(down, action.points[0], 1)
        last_drag_point = action.points[0]
        try:
            for point in action.points[1:]:
                time.sleep(0.012)
                mouse(Quartz.kCGEventLeftMouseDragged, point)
                last_drag_point = point
        except BaseException:
            if last_drag_point is not None:
                mouse(up, last_drag_point, 1)
            raise
        mouse(up, last_drag_point, 1)
    elif tool == "scroll":
        send(Quartz.CGEventCreateScrollWheelEvent2(
            source, Quartz.kCGScrollEventUnitLine, 2, *action.wheel, 0
        ))
    else:
        mouse(Quartz.kCGEventMouseMoved, action.points[0])
    return f"posted {tool} pid={pid} window_id={window_id} (effect unverified)"
