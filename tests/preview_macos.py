#!/usr/bin/env python3
"""Opt-in interaction test on Preview.app with a private six-page PDF.

Run on an unlocked, quiet desktop. Uses the actual Antigravity CLI wrapper.
Only a newly launched instance and this test's own temporary PDF are eligible.
"""

import argparse
import json
import re
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from AppKit import NSRunningApplication, NSWorkspace, NSWorkspaceOpenConfiguration
from Foundation import NSURL
from macos_monitor import watch
from PIL import Image, ImageDraw, ImageFont
from textedit_macos import call, check, document_matches, wait_for

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server import accessibility as ax
from server import windows

BUNDLE = "com.apple.Preview"


def make_pdf(path):
    pages = [Image.new("RGB", (860, 1112), "white") for _ in range(6)]
    for i, image in enumerate(pages, 1):
        ImageDraw.Draw(image).text((100, 100), f"Page {i}", fill="black", font=ImageFont.load_default(size=85))
    pages[0].save(path, "PDF", save_all=True, append_images=pages[1:], resolution=120)


def launch(path):
    before = {int(app.processIdentifier()) for app in
              NSRunningApplication.runningApplicationsWithBundleIdentifier_(BUNDLE)}
    cfg = NSWorkspaceOpenConfiguration.configuration()
    cfg.setActivates_(False)
    cfg.setAddsToRecentItems_(False)
    cfg.setCreatesNewApplicationInstance_(True)
    cfg.setAllowsRunningApplicationSubstitution_(False)
    cfg.setPromptsUserIfNeeded_(False)
    cfg.setArguments_(["-ApplePersistenceIgnoreState", "YES"])
    ready, reply = threading.Event(), []

    def finish(app, error):
        reply.append((app, error))
        ready.set()

    NSWorkspace.sharedWorkspace().openURLs_withApplicationAtURL_configuration_completionHandler_(
        [NSURL.fileURLWithPath_(str(path))], NSURL.fileURLWithPath_("/System/Applications/Preview.app"),
        cfg, finish)
    check(ready.wait(10), "Preview launch timed out.")
    app, error = reply[0]
    check(app and not error and app.bundleIdentifier() == BUNDLE, "No separate Preview instance.")
    pid = int(app.processIdentifier())
    check(pid > 1 and pid not in before and app.launchDate(), "Refusing a pre-existing instance.")
    return app


def state(target):
    nodes, partial = ax.scan(target, {})
    check(not partial, "Incomplete Preview window.")
    title = str(ax.attr(target.ax_window, "AXTitle") or "")
    current = re.search(r"(\d+)\s*(?:/|of)\s*6\b", title)
    check(current, "Expected a six-page PDF with a readable current page.")
    bars = [n for n in nodes if n.role == "AXValueIndicator" and n.frame
            and n.frame[3] > n.frame[2] and ax.attr(ax.attr(n.el, "AXParent"), "AXRole") == "AXScrollBar"]
    check(bars, "Preview exposes no vertical scroll thumb.")
    thumb = max(bars, key=lambda n: n.frame[0])
    bar = ax.attr(thumb.el, "AXParent")
    areas = [n for n in nodes if n.role == "AXScrollArea" and ax.attr(n.el, "AXVerticalScrollBar") == bar]
    check(len(areas) == 1, "Main document scroller is ambiguous.")
    groups = [n for n in nodes if n.role == "AXGroup" and n.frame and n.frame[3] > target.bounds[3]]
    check(groups, "No measurable PDF layout.")
    document = max(groups, key=lambda n: n.frame[2] * n.frame[3])
    return int(current[1]), thumb, areas[0], document.frame, nodes


def run(entry):
    path = Path(tempfile.mkdtemp(prefix="agy-preview-")).resolve() / f"AgySample{uuid.uuid4().hex}.pdf"
    make_pdf(path)
    app = launch(path)
    identity = ax.stamp(app)
    pid, wid = identity[0], None
    original = None

    def identify():
        nonlocal wid, original
        check(not app.isTerminated() and ax.stamp(ax.application(str(pid))) == identity, "Test process changed.")
        records = [w for w in windows.list_windows(pid) if w["name"]]
        if len(records) != 1 or records[0]["name"] != path.name:
            return False
        root = ax.AX.AXUIElementCreateApplication(pid)
        wins = list(ax.attr(root, "AXWindows") or [])
        if len(wins) != 1 or not document_matches(wins[0], path):
            return False
        if original is not None and (wins[0] != original or wid != records[0]["id"]):
            return False
        if ax.attr(wins[0], "AXSheets") or len(ax.attr(wins[0], "AXTabs") or []) > 1:
            return False
        wid, original = records[0]["id"], wins[0]
        return True

    def fresh():
        time.sleep(.45)
        check(identify() and ax.front_pid() not in (None, pid), "Test document changed or came forward.")
        return ax.Target(str(pid), wid)

    def invoke(tool, **args):
        check(identify() and ax.front_pid() not in (None, pid), "Refusing unverified target.")
        result = call(entry, tool, app=str(pid), window_id=wid, **args)
        check(result["pid"] == pid and result["window_id"] == wid, "Wrong CLI target.")
        return result

    try:
        wait_for(identify, "No unique disposable Preview window.", timeout=8)
        target = fresh()
        page0, _, _, before, nodes = state(target)
        buttons = [n for n in nodes if n.role == "AXButton" and n.label in ("放大", "Zoom In") and n.frame]
        check(len(buttons) == 1, "Expected an English or Chinese Zoom In button.")
        x, y, width, height = buttons[0].frame
        invoke("click", x=x + width/2, y=y + height/2, mode="targeted", modifiers=["cmd"])
        target = fresh()
        page1, thumb, area, zoomed, _ = state(target)
        check(page0 == page1 == 1 and zoomed[2] > before[2] and zoomed[3] > before[3],
              "The actual PDF did not zoom in.")
        x, y, width, height = thumb.frame
        travel = area.frame[3] - height
        distance = round(travel * .312, 1)
        receipt = invoke("drag", x1=x + width/2, y1=y + height/2, x2=x + width/2, y2=y + height/2 + distance)
        target = fresh()
        page2, moved, area, dragged, _ = state(target)
        shift = moved.frame[1] - y
        check(receipt["status"] == "verified" and abs(shift - distance) < max(8, .1 * distance)
              and dragged[1] < zoomed[1] and page2 > page1, "The thumb and page did not move as intended.")
        invoke("scroll", ref=area.ref(target, int(time.time())), direction="down", amount=22)
        page3, after, _, scrolled, _ = state(fresh())
        check(page3 > page2 and scrolled[1] < dragged[1] and after.frame[1] > moved.frame[1],
              "Page, thumb and content did not all advance.")
        print("Preview", json.dumps({"staged": target.staged, "pdf_width": [before[2], zoomed[2]],
                                     "thumb_delta": shift, "pages": [page1, page2, page3],
                                     "content_y": [zoomed[1], dragged[1], scrolled[1]]}), flush=True)
    finally:
        if not app.isTerminated():
            check(identify(), "Will not close an instance containing unrelated windows.")
            check(app.terminate(), "Preview refused termination.")
            wait_for(app.isTerminated, "Test process did not exit.", timeout=5)
        path.unlink(missing_ok=True)
        path.parent.rmdir()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--entry", type=Path, default=ROOT / "skills/computer-use/scripts/desktop")
    entry = parser.parse_args().entry.resolve(strict=True)
    watch(lambda: run(entry))
