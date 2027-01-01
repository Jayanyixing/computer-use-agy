#!/usr/bin/env python3
"""Opt-in real TextEdit test. Run on an unlocked Mac with a quiet desktop.

Use the project Python with Accessibility and targeted event access. The default
skill CLI can be replaced with --entry. No screenshots or global input are used.
"""

import argparse
import json
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import ApplicationServices as AX
from AppKit import NSRunningApplication, NSWorkspace, NSWorkspaceOpenConfiguration
from Foundation import NSURL
from macos_monitor import watch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server import accessibility as ax
from server import windows

BUNDLE = "com.apple.TextEdit"
SOURCE = "FIRST BACKGROUND TEST    ALPHA BRAVO CHARLIE DELTA\n" + "\n".join(
    f"Line {i:03d}     This is a disposable UTF-8 document. 临时文档" for i in range(1, 160))
INSERT = "后台完成🌏"
EDITED = SOURCE[:25] + INSERT + SOURCE[30:]


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def report(step, **data):
    print("TextEdit", json.dumps({"step": step, **data}, ensure_ascii=False), flush=True)


def wait_for(predicate, message, timeout=2):
    deadline = time.monotonic() + timeout
    while not predicate():
        check(time.monotonic() < deadline, message)
        time.sleep(.04)


def call(entry, command, *, rejected=None, **options):
    raw = subprocess.run([str(entry), command, "--stdin"], input=json.dumps(options),
                         capture_output=True, text=True, check=False, timeout=35)
    try:
        result = json.loads(raw.stdout)
    except ValueError:
        raise AssertionError(f"{command}: no JSON receipt (exit {raw.returncode})") from None
    if rejected:
        check(raw.returncode == 1 and result.get("ok") is False
              and rejected in result.get("message", "").lower(),
              f"{command}: expected rejection for {rejected}, got {result.get('error')}")
    else:
        check(raw.returncode == 0 and result.get("ok") is True,
              f"{command}: {result.get('error')} {result.get('message', '')}")
    return result


def instances():
    return {int(app.processIdentifier()) for app in
            NSRunningApplication.runningApplicationsWithBundleIdentifier_(BUNDLE)}


def launch(path):
    before = instances()
    config = NSWorkspaceOpenConfiguration.configuration()
    config.setActivates_(False)
    config.setAddsToRecentItems_(False)
    config.setCreatesNewApplicationInstance_(True)
    config.setAllowsRunningApplicationSubstitution_(False)
    config.setPromptsUserIfNeeded_(False)
    config.setArguments_(["-ApplePersistenceIgnoreState", "YES"])
    ready = threading.Event()
    reply = []

    def completed(app, error):
        reply.append((app, error))
        ready.set()

    NSWorkspace.sharedWorkspace().openURLs_withApplicationAtURL_configuration_completionHandler_(
        [NSURL.fileURLWithPath_(str(path))], NSURL.fileURLWithPath_("/System/Applications/TextEdit.app"),
        config, completed)
    check(ready.wait(10), "TextEdit launch timed out.")
    app, error = reply[0]
    check(app and not error and app.bundleIdentifier() == BUNDLE, "No separate TextEdit instance.")
    pid = int(app.processIdentifier())
    check(pid > 1 and pid not in before and app.launchDate(), "Refusing a pre-existing instance.")
    wait_for(lambda: instances() - before == {pid}, "Cannot identify a unique new TextEdit process.")
    return app


def document_matches(win, path):
    value = ax.attr(win, "AXDocument")
    if value:
        name = str(value)
        if name.startswith("file:"):
            url = NSURL.URLWithString_(name)
            if not url or not url.isFileURL():
                return False
            name = str(url.path())
        return Path(name).is_absolute() and Path(name).resolve() == path
    # A random 128-bit file stem plus an exact full-content check below.
    return str(ax.attr(win, "AXTitle") or "").startswith(path.stem)


class Document:
    """Pin the new instance, its only document and the expected contents."""

    def __init__(self, path, app):
        self.path = path
        self.app = app
        self.pid = int(app.processIdentifier())
        self.identity = ax.stamp(app)
        self.root = AX.AXUIElementCreateApplication(self.pid)
        self.win = self.wid = self.field = None

    def identify(self):
        check(not self.app.isTerminated() and ax.stamp(ax.application(str(self.pid))) == self.identity,
              "Test process exited or changed.")
        wins = list(ax.attr(self.root, "AXWindows") or ())
        if not wins:
            return False
        check(len(wins) == 1 and ax.owner(wins[0]) == self.pid, "Unexpected TextEdit windows.")
        win = wins[0]
        if not document_matches(win, self.path):
            return False
        check(not ax.attr(win, "AXSheets") and len(ax.attr(win, "AXTabs") or ()) <= 1,
              "An unexpected sheet or tab appeared.")
        records = windows.list_windows(self.pid)
        named = [item for item in records if item["name"]]
        candidates = named or records
        if len(candidates) != 1 or (named and not named[0]["name"].startswith(self.path.stem)):
            return False
        wid = candidates[0]["id"]
        if self.win is not None:
            check(self.win == win and self.wid == wid, "Test window identity changed.")
        self.win, self.wid = win, wid
        return True

    def wait_until_ready(self, timeout=8):
        # Workspace completion can precede TextEdit's AX server by several ticks.
        # Retry only read-only discovery, never a command or a failed input guard.
        deadline = time.monotonic() + timeout
        last_error = None
        while time.monotonic() < deadline:
            try:
                if self.attach():
                    return
            except RuntimeError as exc:
                if "(-25204)" not in str(exc):  # kAXErrorCannotComplete during launch
                    raise
                last_error = exc
                if self.win is None:
                    self.root = AX.AXUIElementCreateApplication(self.pid)
            time.sleep(.1)
        raise AssertionError("Unique TextEdit document not ready.") from last_error

    def attach(self):
        if not self.identify():
            return False
        pending = [self.win]
        fields, areas = [], []
        for _ in range(500):
            if not pending:
                break
            el = pending.pop()
            check(ax.owner(el) == self.pid, "Unexpected control owner.")
            role = ax.attr(el, "AXRole")
            if role == "AXTextArea":
                fields.append(el)
            elif role == "AXScrollArea":
                areas.append(el)
            pending.extend(ax.attr(el, "AXChildren") or ())
        if pending or len(fields) != 1 or len(areas) != 1:
            return False
        if ax.attr(fields[0], "AXValue") != SOURCE:
            return False
        self.field, self.area = fields[0], areas[0]
        return True

    def guard(self):
        check(self.identify() and self.field is not None and ax.attr(self.field, "AXWindow") == self.win,
              "Cannot confirm sole disposable document.")
        check(ax.attr(self.field, "AXValue") in (SOURCE, EDITED), "Unexpected document contents.")
        check(ax.front_pid() not in (None, self.pid), "Test document is not in the background.")

    def close(self):
        if not self.app.isTerminated():
            if self.field is None:
                # Initialization failed. Only close if a fresh read now proves
                # the original, untouched sample is the sole document.
                self.wait_until_ready(timeout=2)
            self.guard()
            # A dirty NSDocument can activate the app to display a save dialog.
            # Discard only this isolated, re-identified, entirely synthetic instance.
            err, dirty = AX.AXUIElementCopyAttributeValue(self.win, "AXEdited", None)
            discard = bool(err or dirty is None or dirty)
            self.guard()
            sent = self.app.forceTerminate() if discard else self.app.terminate()
            check(sent, "The isolated TextEdit instance declined termination.")
            wait_for(self.app.isTerminated, "TextEdit did not exit.", timeout=5)
            report("closed", discarded_temporary_changes=discard)
        self.path.unlink(missing_ok=True)
        self.path.parent.rmdir()

    def point(self, index):
        span = AX.AXValueCreate(AX.kAXValueCFRangeType, (index, 1))
        err, value = AX.AXUIElementCopyParameterizedAttributeValue(self.field, "AXBoundsForRange", span, None)
        check(not err and value is not None, "TextEdit did not return character bounds.")
        ok, rect = AX.AXValueGetValue(value, AX.kAXValueCGRectType, None)
        check(ok and rect.size.width > 0 and rect.size.height > 0, "Invalid character bounds.")
        return rect.origin.x + .2 * rect.size.width, rect.origin.y + .5 * rect.size.height

    def selection(self):
        span = ax.attr(self.field, "AXSelectedTextRange")
        check(span is not None, "TextEdit selection unavailable.")
        ok, value = AX.AXValueGetValue(span, AX.kAXValueCFRangeType, None)
        check(ok, "TextEdit selection unreadable.")
        return tuple(value), str(ax.attr(self.field, "AXSelectedText") or "")

    def scroll_state(self):
        bar = ax.attr(self.area, "AXVerticalScrollBar")
        frame = ax.position(self.field)
        check(bar is not None and ax.owner(bar) == self.pid and frame, "Missing scroll evidence.")
        return float(ax.attr(bar, "AXValue")), frame[1]


def exercise(entry, doc):
    def invoke(command, *, method=None, rejected=None, **args):
        doc.guard()
        receipt = call(entry, command, app=str(doc.pid), window_id=doc.wid, rejected=rejected, **args)
        if not rejected:
            check(receipt["pid"] == doc.pid and receipt["window_id"] == doc.wid, "Wrong CLI target.")
            if method:
                check(receipt["method"] == method, f"Unexpected {command} method.")
        return receipt

    def expect_selection(step, start, text=""):
        expected = ((start, len(text)), text)
        wait_for(lambda: doc.selection() == expected, f"{step}: incorrect actual selection.")
        check(ax.attr(doc.field, "AXValue") == SOURCE, "Selection changed the document.")
        span, selected = doc.selection()
        check((span, selected) == expected, "Selection changed during readback.")
        report(step, selection_utf16=span, selected=selected)

    def click(index):
        x, y = doc.point(index)
        invoke("click", method="AXSelectedTextRange", x=x, y=y)
        expect_selection("AX click", index)

    def drag(start, end, targeted=False):
        x1, y1 = doc.point(start)
        x2, y2 = doc.point(end)
        options = {"mode": "targeted", "modifiers": ["cmd"]} if targeted else {}
        invoke("drag", method="pid_event" if targeted else "AXSelectedTextRange",
               x1=x1, y1=y1, x2=x2, y2=y2, **options)
        expect_selection("PID cmd-drag" if targeted else "AX drag", start, SOURCE[start:end])

    view = invoke("observe")
    fields = [node for node in view["nodes"] if node["role"] == "AXTextArea"]
    check(len(fields) == 1 and fields[0].get("ref"), "No unique edit reference.")
    before = doc.selection()
    check(before[0] != (6, 0), "Initial caret already at the intended destination.")
    report("isolated document", new_instance=True, initial_selection_utf16=before[0])
    click(6)
    original_scroll = doc.scroll_state()
    invoke("type_text", ref=fields[0]["ref"], text="STALE", rejected="stale")
    expect_selection("stale reference rejected", 6)
    x, y, _, _ = ax.position(doc.win)
    invoke("click", x=x - 1, y=y + 30, mode="targeted", rejected="outside")
    expect_selection("out-of-bounds rejected", 6)
    check(doc.scroll_state() == original_scroll, "Rejected commands changed scrolling.")
    drag(6, 16)
    click(1)
    drag(25, 30, targeted=True)
    invoke("type_text", role="AXTextArea", expected_selection="BRAVO", text="wrong", rejected="selected text")
    expect_selection("wrong selection rejected", 25, "ALPHA")
    # The same command should also work beyond the first 240 characters exposed
    # by observe. Return to ALPHA using a verified full-document query.
    tail = invoke("select_text", role="AXTextArea", query="Line 007", method="AXSelectedTextRange")
    check(tail["selection_utf16"][0] > 240 and doc.selection()[1] == "Line 007",
          "Full-document search did not find the expected text.")
    report("full document search", outside_preview=True)
    back = invoke("select_text", role="AXTextArea", query="ALPHA", method="AXSelectedTextRange")
    expect_selection("query selection", 25, "ALPHA")
    invoke("type_text", method="AXSelectedText", ref=back["ref"], expected_selection="ALPHA", text=INSERT)
    wait_for(lambda: ax.attr(doc.field, "AXValue") == EDITED, "Full document readback failed.")
    report("AX insert", replacement=INSERT, full_text_matches=True)
    fraction, top = doc.scroll_state()
    invoke("scroll", method="AXScrollBar", role="AXScrollArea", direction="down", amount=25)
    after, new_top = doc.scroll_state()
    check(after > fraction and new_top < top, "Both scroll bar and actual text must move.")
    check(ax.attr(doc.field, "AXValue") == EDITED, "Scroll changed text.")
    report("AX scroll", fraction=[fraction, after], text_y_delta=new_top - top)


def run(entry):
    status = call(entry, "status")
    check(status["accessibility"] and status["targeted_events"] and status["global_input"] is False,
          "Check desktop CLI permissions and input configuration.")
    path = Path(tempfile.mkdtemp(prefix="agy-textedit-")).resolve() / f"AgySample{uuid.uuid4().hex}.txt"
    path.write_text(SOURCE, encoding="utf-8")
    doc = Document(path, launch(path))
    try:
        doc.wait_until_ready()
        exercise(entry, doc)
    finally:
        doc.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entry", type=Path, default=ROOT / "skills/computer-use/scripts/desktop")
    entry = parser.parse_args().entry.resolve(strict=True)
    watch(lambda: run(entry))
    report("actions verified")
