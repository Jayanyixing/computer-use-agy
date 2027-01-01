"""Run an opt-in Mac test under a main-thread, read-only desktop monitor."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import ApplicationServices as AX
import objc
import Quartz
from AppKit import NSWorkspace, NSWorkspaceDidActivateApplicationNotification
from CoreFoundation import (
    CFEqual,
    CFRunLoopAddSource,
    CFRunLoopGetCurrent,
    CFRunLoopRemoveSource,
    kCFRunLoopDefaultMode,
)
from Foundation import NSDate, NSOperationQueue, NSRunLoop


class MonitorUnavailable(AssertionError):
    """No complete desktop observation was possible."""


def _front_pid(workspace):
    app = workspace.frontmostApplication()
    return int(app.processIdentifier()) if app else None


def _pointer():
    event = Quartz.CGEventCreate(None)
    if event is not None:
        point = Quartz.CGEventGetLocation(event)
        return point.x, point.y


NO_VALUE = object()


def _focus(root, key):
    # Never read a title, a text value or any of the original app's controls.
    if root is not None:
        err, ref = AX.AXUIElementCopyAttributeValue(root, key, None)
        if err == AX.kAXErrorNoValue:
            return NO_VALUE
        if not err:
            return ref


def watch(run):
    """Run run() on a worker. Print aggregate counts even on test failure.

    Require a quiet desktop for this measurement. Changes include independent
    user actions. No actual PIDs, coordinates or focus references are logged.
    """
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Call watch() on the main thread.")
    workspace = NSWorkspace.sharedWorkspace()
    center = workspace.notificationCenter()
    keys = ("foreground", "pointer", "focused_window", "focused_element", "window_focused")
    valid = dict.fromkeys(keys, 0)
    missing = dict.fromkeys(keys, 0)
    previous = {}
    notifications = {"AXFocusedWindowChanged": None, "AXFocusedUIElementChanged": None}
    stats = {"samples": 0, "activation_notifications": 0, "valid": valid, "unavailable": missing,
             "ax_notifications": notifications, "no_focused_element_samples": 0,
             "no_focused_window_samples": 0, "window_focused_true": 0, "window_focused_false": 0,
             "max_gap_ms": 0, **{key + "_changes": 0 for key in keys}}
    last = None

    def activation(_note):
        stats["activation_notifications"] += 1

    @objc.callbackFor(AX.AXObserverCreate)
    def focus_changed(_observer, _element, name, _context):
        if notifications.get(name) is not None:
            notifications[name] += 1

    def sample():
        nonlocal last
        now = time.monotonic()
        if last is not None:
            stats["max_gap_ms"] = max(stats["max_gap_ms"], round(1000 * (now - last), 1))
        last = now
        stats["samples"] += 1
        front, pointer = _front_pid(workspace), _pointer()
        win = _focus(root, "AXFocusedWindow")
        element = _focus(root, "AXFocusedUIElement")
        flag = _focus(win, "AXFocused") if win is not NO_VALUE else None
        if flag is NO_VALUE:
            flag = None
        if flag is not None:
            flag = bool(flag)
            stats["window_focused_true" if flag else "window_focused_false"] += 1
        values = (front, pointer, win, element, flag)
        for key, value in zip(keys, values, strict=True):
            if value is None:
                missing[key] += 1
                continue
            if value is NO_VALUE:
                stats[f"no_{key}_samples"] += 1
            else:
                valid[key] += 1
            if key in previous:
                old = previous[key]
                if old is NO_VALUE or value is NO_VALUE:
                    same = old is value
                else:
                    same = CFEqual(old, value) if key.startswith("focused_") else old == value
                stats[key + "_changes"] += int(not same)
            previous[key] = value

    def worker():
        with objc.autorelease_pool():
            return run()

    observer = center.addObserverForName_object_queue_usingBlock_(
        NSWorkspaceDidActivateApplicationNotification, None, NSOperationQueue.mainQueue(), activation)
    source = None
    try:
        pid = _front_pid(workspace)
        root = AX.AXUIElementCreateApplication(pid) if pid and AX.AXIsProcessTrusted() else None
        if root is not None:
            AX.AXUIElementSetMessagingTimeout(root, .08)
            err, listener = AX.AXObserverCreate(pid, focus_changed, None)
            if not err and listener is not None:
                source = AX.AXObserverGetRunLoopSource(listener)
                CFRunLoopAddSource(CFRunLoopGetCurrent(), source, kCFRunLoopDefaultMode)
                for name in notifications:
                    code = AX.AXObserverAddNotification(listener, root, name, None)
                    if code:
                        stats.setdefault("subscription_errors", {})[name] = code
                    else:
                        notifications[name] = 0
            else:
                stats["observer_error"] = err
        sample()
        if not pid or previous.get("foreground") != pid or "pointer" not in previous:
            raise MonitorUnavailable("Could not establish a stable foreground and pointer baseline.")
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(worker)
            # Keep pumping through cleanup and late activation notifications.
            drain_until = None
            while drain_until is None or time.monotonic() < drain_until:
                with objc.autorelease_pool():
                    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(.01))
                    sample()
                if drain_until is None and job.done():
                    drain_until = time.monotonic() + .2
            result = job.result()
    finally:
        center.removeObserver_(observer)
        if source is not None:
            CFRunLoopRemoveSource(CFRunLoopGetCurrent(), source, kCFRunLoopDefaultMode)
            for name, count in notifications.items():
                if count is not None:
                    AX.AXObserverRemoveNotification(listener, root, name)
        incomplete = [key for key in keys if valid[key] <= 10 or missing[key]]
        # Some apps report kAXErrorNoValue for the entire run. A stable empty
        # state is observable but cannot establish that a focused control stayed put.
        required = set(incomplete) - {"window_focused"}
        if stats["no_focused_element_samples"] == stats["samples"]:
            required.discard("focused_element")
        changed = (stats["activation_notifications"] or any(notifications.values())
                   or any(stats[key + "_changes"] for key in keys))
        stats["unverified"] = incomplete
        stats["status"] = ("failed" if changed else "unverified" if required
                           else "partial" if incomplete else "verified")
        print("observation", json.dumps(stats), flush=True)
    if changed:
        raise AssertionError("Activation, pointer, foreground or focus changed during the run.")
    if required:
        raise MonitorUnavailable("Incomplete desktop observation: " + ", ".join(incomplete))
    return result
