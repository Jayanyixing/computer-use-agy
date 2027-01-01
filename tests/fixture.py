#!/usr/bin/env python3
"""Isolated AppKit target for background accessibility integration checks.

Run with the project's macOS Python and read newline-delimited JSON on stdout:

    python tests/fixture.py --lifetime 120

The first event is ``ready`` and later ``state`` events describe changes to
this process's own controls. The window is ordered behind existing windows.
The process exits automatically or can be terminated by its test runner.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

import objc
from AppKit import (
    NSApplication,
    NSBackingStoreBuffered,
    NSBezelStyleRounded,
    NSButton,
    NSButtonTypeMomentaryPushIn,
    NSButtonTypeSwitch,
    NSControlStateValueOn,
    NSMakeRect,
    NSPanel,
    NSScrollView,
    NSSecureTextField,
    NSTextField,
    NSView,
    NSWindowCollectionBehaviorIgnoresCycle,
    NSWindowStyleMaskClosable,
    NSWindowStyleMaskNonactivatingPanel,
    NSWindowStyleMaskTitled,
)
from Foundation import NSObject, NSTimer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.panel import run_accessory


class FixturePanel(NSPanel):
    def canBecomeKeyWindow(self):
        return False

    def canBecomeMainWindow(self):
        return False


def identify(control, label, identifier):
    control.setAccessibilityLabel_(label)
    control.setAccessibilityIdentifier_(identifier)
    return control


def label(parent, title, x, y, width=360):
    control = NSTextField.labelWithString_(title)
    control.setFrame_(NSMakeRect(x, y, width, 22))
    parent.addSubview_(control)
    return control


class FixtureDocumentView(NSView):
    def isFlipped(self):
        return True


class FixtureController(NSObject):
    @objc.python_method
    def build(self, lifetime):
        self.start = time.monotonic()
        self.lifetime = lifetime
        self.clicks = 0
        self.previous_state = None

        style = (NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                 NSWindowStyleMaskNonactivatingPanel)
        self.window = FixturePanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(80, 80, 430, 392), style, NSBackingStoreBuffered, False,
        )
        self.window.setTitle_("Background AX Fixture")
        self.window.setAccessibilityIdentifier_("fixture.window")
        self.window.setHidesOnDeactivate_(False)
        self.window.setFloatingPanel_(False)
        self.window.setBecomesKeyOnlyIfNeeded_(True)
        self.window.setCollectionBehavior_(NSWindowCollectionBehaviorIgnoresCycle)
        self.window.setReleasedWhenClosed_(False)
        self.window.setDelegate_(self)
        content = self.window.contentView()

        label(content, "Text input", 20, 350)
        self.text = identify(NSTextField.alloc().initWithFrame_(
            NSMakeRect(20, 320, 390, 26)), "Fixture Text", "fixture.text")
        self.text.setStringValue_("initial")
        content.addSubview_(self.text)

        self.button = identify(NSButton.alloc().initWithFrame_(
            NSMakeRect(20, 280, 175, 30)), "Fixture Button", "fixture.button")
        self.button.setTitle_("Fixture Button")
        self.button.setButtonType_(NSButtonTypeMomentaryPushIn)
        self.button.setBezelStyle_(NSBezelStyleRounded)
        self.button.setTarget_(self)
        self.button.setAction_("pressButton:")
        content.addSubview_(self.button)

        self.status = identify(label(content, "Ready", 205, 283, 200),
                               "Fixture Status", "fixture.status")

        self.checkbox = identify(NSButton.alloc().initWithFrame_(
            NSMakeRect(20, 248, 390, 24)), "Fixture Checkbox", "fixture.checkbox")
        self.checkbox.setTitle_("Fixture Checkbox")
        self.checkbox.setButtonType_(NSButtonTypeSwitch)
        self.checkbox.setTarget_(self)
        self.checkbox.setAction_("changeCheckbox:")
        content.addSubview_(self.checkbox)

        label(content, "Secure input", 20, 216)
        self.secure = identify(NSSecureTextField.alloc().initWithFrame_(
            NSMakeRect(20, 188, 390, 26)), "Fixture Secure", "fixture.secure")
        self.secure.setStringValue_("")
        content.addSubview_(self.secure)

        self.scroll = identify(NSScrollView.alloc().initWithFrame_(
            NSMakeRect(20, 20, 390, 145)), "Fixture Scroll", "fixture.scroll")
        self.scroll.setHasVerticalScroller_(True)
        self.scroll.setAutohidesScrollers_(False)
        self.document = FixtureDocumentView.alloc().initWithFrame_(
            NSMakeRect(0, 0, 360, 640))
        for row in range(15):
            label(self.document, f"Fixture Scroll Row {row + 1:02}", 10, 10 + row * 40)
        self.scroll.setDocumentView_(self.document)
        content.addSubview_(self.scroll)

        # Ordering a nonactivating panel behind other windows leaves the
        # existing foreground application and its first responder alone.
        self.window.orderBack_(None)
        self.timer = NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            0.1, self, "poll:", None, True,
        )

    def pressButton_(self, sender):
        self.clicks += 1
        self.status.setStringValue_(f"Clicked {self.clicks}")
        self.publish_state()

    def changeCheckbox_(self, sender):
        self.publish_state()

    def poll_(self, timer):
        self.publish_state()
        if time.monotonic() - self.start >= self.lifetime:
            self.exit_fixture("timeout")

    def windowWillClose_(self, notification):
        self.exit_fixture("closed")

    @objc.python_method
    def state(self):
        return {
            "text": str(self.text.stringValue()),
            "clicks": self.clicks,
            "status": str(self.status.stringValue()),
            "checked": self.checkbox.state() == NSControlStateValueOn,
            # Never expose the secure field's contents, even in this fixture.
            "secure_empty": not bool(self.secure.stringValue()),
            "scroll_y": round(float(self.scroll.contentView().bounds().origin.y), 2),
        }

    @objc.python_method
    def publish_state(self):
        window_id = int(self.window.windowNumber())
        if window_id <= 0:
            return  # Window server registration may take one run-loop turn.
        state = self.state()
        if state != self.previous_state:
            self.emit("ready" if self.previous_state is None else "state", state)
            self.previous_state = state

    @objc.python_method
    def emit(self, event, state, **extra):
        print(json.dumps({
            "event": event,
            "pid": os.getpid(),
            "window_id": int(self.window.windowNumber()),
            "state": state,
            **extra,
        }), flush=True)

    @objc.python_method
    def exit_fixture(self, reason):
        self.timer.invalidate()
        self.emit("exit", self.state(), reason=reason)
        NSApplication.sharedApplication().terminate_(None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lifetime", type=float, default=120,
                        help="automatic exit after 1–300 seconds")
    args = parser.parse_args()
    if not 1 <= args.lifetime <= 300:
        parser.error("--lifetime must be within 1–300 seconds")

    controller = FixtureController.alloc().init()
    run_accessory(lambda: controller.build(args.lifetime))


if __name__ == "__main__":
    main()
