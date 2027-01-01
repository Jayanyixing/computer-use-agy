#!/usr/bin/env python3
"""Optional, nonactivating single-window monitor for the desktop skill."""

import argparse
import json
import math
import os
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import AppKit as A
import objc
from Foundation import NSData, NSRunLoop, NSRunLoopCommonModes, NSTimer

if __package__:
    from . import accessibility as ax
    from . import automation, panel, sessions
else:
    import accessibility as ax
    import automation
    import panel
    import sessions


WIDTH, INSET, HEADER = 345, 10, 42
ACTIONS = {
    "click": "点击", "drag": "拖动", "move_mouse": "移动", "scroll": "滚动",
    "select_text": "选取", "type_text": "输入", "press_key": "按键", "set_value": "填写", "action": "操作",
}


def image_rect(meta, height):
    """Letterbox in Cocoa points. The source origin for pointer events is top left."""
    w, h = meta["returned_width"], meta["returned_height"]
    scale = min((WIDTH - 2 * INSET) / w, (height - HEADER - INSET) / h)
    return ((WIDTH - w * scale) / 2, (height - HEADER + INSET - h * scale) / 2,
            w * scale, h * scale)


def overlay(action, meta, rect, now):
    idle = ("预览中", None)
    if not isinstance(action, dict) or not isinstance(action.get("tool"), str):
        return idle
    try:
        if not 0 <= now - action["time"] < 5 or action["tool"] not in ACTIONS:
            return idle
        label = ACTIONS[action["tool"]]
        if action.get("point") is None:
            return label, None
        x, y = action["point"]
        if any(isinstance(v, bool) or not math.isfinite(v) for v in (x, y)):
            return idle
        ox, oy = meta["window_origin"]
        u, v = (x - ox) / meta["point_width"], (y - oy) / meta["point_height"]
        if not (0 <= u < 1 and 0 <= v < 1):
            return label, None
        left, bottom, w, h = rect
        return label, (left + w * u, bottom + h * (1 - v))
    except (KeyError, TypeError, ValueError, OverflowError):
        return idle


class Preview:
    """Own the target and at most one in-flight capture. Only the UI thread polls."""

    def __init__(self, pid, wid, lifetime, pool):
        self.pid, self.wid, self.pool = pid, wid, pool
        self.target = A.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if self.target is None or self.target.isTerminated():
            raise RuntimeError("Target unavailable")
        self.identity = ax.stamp(self.target)
        self.control = sessions.control(pid, wid)
        self.deadline = time.monotonic() + lifetime
        self.pending = self.panel = None
        self.next_capture = 0
        self.ready = self.closed = self.stop_failed = False

    def close(self, *_):
        self.closed = True

    def inactive(self):
        return self.closed or time.monotonic() >= self.deadline or self.control.stopped()

    def capture(self):
        """Worker only. Inspect this frame's AX geometry before returning any pixels."""
        with objc.autorelease_pool():
            target = ax.Target(str(self.pid), self.wid)
            if target.identity != self.identity or (target.pid, target.wid) != (self.pid, self.wid):
                raise RuntimeError("Target changed")
            frames, partial = ax.secure_frames(target)
            if partial or self.inactive():
                raise PermissionError("Preview withheld")
            meta, png = automation.capture(target, {"max_width": 650}, public=frames, partial=False)
            if (meta["pid"], meta["window_id"]) != (self.pid, self.wid) or meta.get("privacy_warning"):
                raise RuntimeError("Unexpected or incomplete capture")
            return png, meta

    def stop(self):
        try:
            self.control.stop()
        except (RuntimeError, OSError, TypeError, ValueError):
            # Keep the failure visible and the button available for a manual retry.
            self.stop_failed = True
            self.panel.canvas.update_action(None)
            self.panel.status.setStringValue_("停止失败")
            return
        self.close()

    def poll(self):
        now = time.monotonic()
        if self.inactive():
            self.close()
            return
        current = A.NSRunningApplication.runningApplicationWithProcessIdentifier_(self.pid)
        if (current is None or self.target.isTerminated() or current.isTerminated()
                or not self.target.isEqual_(current) or ax.stamp(current) != self.identity):
            raise RuntimeError("Target changed")

        if self.pending is not None and self.pending.done():
            png, meta = self.pending.result()
            self.pending = None
            image = A.NSImage.alloc().initWithData_(NSData.dataWithBytes_length_(png, len(png)))
            if image is None or not image.isValid():
                raise RuntimeError("Missing image")
            if self.panel is None:
                self.panel = make_panel(self, meta)
            self.panel.canvas.update_image(image, meta)

        if self.panel is not None:
            if not self.stop_failed:
                self.panel.canvas.update_action(self.control.last_action())
            if not self.ready:
                self.panel.orderFrontRegardless()
                self.panel.displayIfNeeded()
                if not self.panel.isVisible():
                    raise RuntimeError("Panel unavailable")
                report({"ready": True, "pid": os.getpid()})
                self.ready = True

        if not self.closed and self.pending is None and now >= self.next_capture:
            self.next_capture = now + 0.65
            self.pending = self.pool.submit(self.capture)

    def tick(self, timer):
        try:
            self.poll()
        except Exception:  # noqa: BLE001 - the AppKit timer must stop on any capture failure.
            # Never expose a title, path, capture or underlying exception over stdio.
            self.close()
        if self.closed:
            timer.invalidate()
            if self.panel is not None:
                self.panel.orderOut_(None)
            app = A.NSApplication.sharedApplication()
            app.stop_(None)
            # A timer may fire inside nextEvent. Wake only our own event queue.
            wake = A.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                A.NSEventTypeApplicationDefined, (0, 0), 0, 0, 0, None, 0, 0, 0)
            app.postEvent_atStart_(wake, True)


class AGYPreviewPanel(A.NSPanel):
    def canBecomeKeyWindow(self):
        return False

    def canBecomeMainWindow(self):
        return False

    def stopPreview_(self, sender):
        self.preview.stop()

    def closePreview_(self, sender):
        self.preview.close()


class AGYPreviewButton(A.NSButton):
    def acceptsFirstMouse_(self, event):
        return True


def rounded(rect, radius, color):
    path = A.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, radius, radius)
    color.setFill()
    path.fill()
    return path


def draw_pointer(point, rect):
    x, y = point
    left, bottom, width, _ = rect
    dx = -1 if x > left + width - 17 else 1
    dy = 1 if y < bottom + 20 else -1
    blue = A.NSColor.systemBlueColor()
    rounded(A.NSMakeRect(x - 10, y - 10, 20, 20), 10, blue.colorWithAlphaComponent_(0.28))
    path = A.NSBezierPath.bezierPath()
    path.moveToPoint_(point)
    for a, b in [(1, 16), (5, 12), (8, 19), (12, 17), (9, 11), (15, 11)]:
        path.lineToPoint_((x + a * dx, y + b * dy))
    path.closePath()
    path.setLineJoinStyle_(A.NSLineJoinStyleRound)
    for color, weight in [(A.NSColor.blackColor().colorWithAlphaComponent_(0.4), 4.5),
                          (A.NSColor.whiteColor(), 3)]:
        color.setStroke()
        path.setLineWidth_(weight)
        path.stroke()
    blue.setFill()
    path.fill()


class AGYPreviewView(A.NSView):
    def acceptsFirstMouse_(self, event):
        return True

    def mouseDownCanMoveWindow(self):
        return True

    @objc.python_method
    def update_image(self, image, meta):
        self.image, self.meta = image, meta
        self.rect = image_rect(meta, self.bounds().size.height)
        self.setNeedsDisplay_(True)

    @objc.python_method
    def update_action(self, action):
        status, point = overlay(action, self.meta, self.rect, time.time())
        if self.window().status.stringValue() != status:
            self.window().status.setStringValue_(status)
        if point != self.pointer:
            self.pointer = point
            self.setNeedsDisplay_(True)

    def drawRect_(self, dirty):
        height = self.bounds().size.height
        panel = rounded(A.NSInsetRect(self.bounds(), 0.5, 0.5), 16, A.NSColor.windowBackgroundColor())
        A.NSColor.separatorColor().setStroke()
        panel.stroke()
        rounded(A.NSMakeRect(16, height - 25, 8, 8), 4, A.NSColor.systemGreenColor())
        rounded(A.NSMakeRect(235, height - 33, 64, 24), 12,
                A.NSColor.systemRedColor().colorWithAlphaComponent_(0.11))
        aperture = A.NSMakeRect(INSET, INSET, WIDTH - 2 * INSET, height - HEADER - INSET)
        A.NSGraphicsContext.saveGraphicsState()
        try:
            rounded(aperture, 9, A.NSColor.controlBackgroundColor()).addClip()
            if self.image is not None:
                self.image.drawInRect_(A.NSMakeRect(*self.rect))
                if self.pointer is not None:
                    draw_pointer(self.pointer, self.rect)
        finally:
            A.NSGraphicsContext.restoreGraphicsState()


def make_panel(preview, meta):
    height = HEADER + INSET + min(236, max(120, round(
        (WIDTH - 2 * INSET) * meta["returned_height"] / meta["returned_width"])))
    screen = A.NSScreen.mainScreen().visibleFrame()
    frame = A.NSMakeRect(A.NSMaxX(screen) - WIDTH - 20, A.NSMinY(screen) + 20, WIDTH, height)
    panel = AGYPreviewPanel.alloc().initWithContentRect_styleMask_backing_defer_(
        frame, A.NSWindowStyleMaskNonactivatingPanel | A.NSWindowStyleMaskBorderless,
        A.NSBackingStoreBuffered, False)
    panel.preview = preview
    panel.setTitle_("后台预览")
    panel.setRestorable_(False)
    panel.setReleasedWhenClosed_(False)
    panel.setOpaque_(False)
    panel.setBackgroundColor_(A.NSColor.clearColor())
    panel.setHasShadow_(True)
    panel.setHidesOnDeactivate_(False)
    panel.setMovableByWindowBackground_(True)
    panel.setBecomesKeyOnlyIfNeeded_(True)
    panel.setFloatingPanel_(True)
    panel.setLevel_(A.NSFloatingWindowLevel)
    panel.setCollectionBehavior_(A.NSWindowCollectionBehaviorIgnoresCycle |
                                 A.NSWindowCollectionBehaviorMoveToActiveSpace |
                                 A.NSWindowCollectionBehaviorFullScreenAuxiliary)
    view = AGYPreviewView.alloc().initWithFrame_(A.NSMakeRect(0, 0, WIDTH, height))
    view.image = view.pointer = None
    panel.canvas = view
    panel.setContentView_(view)

    def label(title, x, width, font, color):
        field = A.NSTextField.labelWithString_(title)
        field.setFrame_(A.NSMakeRect(x, height - 31, width, 19))
        field.setFont_(font)
        field.setTextColor_(color)
        field.setLineBreakMode_(A.NSLineBreakByTruncatingTail)
        view.addSubview_(field)
        return field

    label(str(preview.target.localizedName() or "应用"), 30, 138,
          A.NSFont.systemFontOfSize_weight_(13, A.NSFontWeightSemibold), A.NSColor.labelColor())
    panel.status = label("预览中", 170, 58, A.NSFont.systemFontOfSize_(12),
                         A.NSColor.secondaryLabelColor())
    panel.status.setAlignment_(A.NSTextAlignmentCenter)

    def button(title, action, x, width, color, hint):
        control = AGYPreviewButton.alloc().initWithFrame_(A.NSMakeRect(x, height - 34, width, 26))
        control.setTitle_(title)
        control.setFont_(A.NSFont.systemFontOfSize_weight_(12, A.NSFontWeightMedium))
        control.setBordered_(False)
        control.setContentTintColor_(color)
        control.setRefusesFirstResponder_(True)
        control.setTarget_(panel)
        control.setAction_(action)
        control.setToolTip_(hint)
        control.setAccessibilityLabel_(hint)
        view.addSubview_(control)
        return control

    button("停止", "stopPreview:", 235, 64, A.NSColor.systemRedColor(), "停止操作并关闭预览")
    close = button("×", "closePreview:", 307, 26, A.NSColor.secondaryLabelColor(), "仅关闭预览")
    if hasattr(A.NSImage, "imageWithSystemSymbolName_accessibilityDescription_"):
        symbol = A.NSImage.imageWithSystemSymbolName_accessibilityDescription_("xmark", "关闭")
        if symbol is not None:
            close.setImage_(symbol)
            close.setImagePosition_(A.NSImageOnly)
    return panel


def report(body):
    print(json.dumps(body, ensure_ascii=False), flush=True)
    if __name__ == "__main__":
        sys.stdout.close()


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("Invalid preview options")


def parse(argv):
    parser = Arguments(add_help=False, allow_abbrev=False)
    parser.add_argument("--pid", required=True, type=int)
    parser.add_argument("--window-id", required=True, type=int)
    parser.add_argument("--lifetime", default=90, type=int)
    args = parser.parse_args(argv)
    if not (0 < args.pid <= 0x7FFFFFFF and 0 < args.window_id <= 0xFFFFFFFF
            and 1 <= args.lifetime <= 600):
        parser.error("out of range")
    return args


def main(argv=None):
    preview = None
    try:
        args = parse(argv)
        if not ax.AX.AXIsProcessTrusted() or not automation.Quartz.CGPreflightScreenCaptureAccess():
            raise PermissionError("Preview requires Accessibility and Screen Recording.")
        # On shutdown hide immediately, then let any in-progress capture clean up.
        with ThreadPoolExecutor(max_workers=1) as pool:
            preview = Preview(args.pid, args.window_id, args.lifetime, pool)
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(sig, preview.close)
            def start():
                timer = NSTimer.timerWithTimeInterval_repeats_block_(0.1, True, preview.tick)
                NSRunLoop.mainRunLoop().addTimer_forMode_(timer, NSRunLoopCommonModes)

            panel.run_accessory(start)
    except (RuntimeError, OSError, TypeError, ValueError, objc.error):
        if preview is not None and preview.ready:
            return 1
    if preview is None or not preview.ready:
        report({"ready": False, "error": "预览未启动，请检查窗口、停止状态、辅助功能和屏幕录制权限。"})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
