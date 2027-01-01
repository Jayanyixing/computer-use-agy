"""Use no live application, controls, events or pixels in the preview tests."""

import contextlib
import io
import json
import math
import os
import unittest
from concurrent.futures import Future
from unittest.mock import Mock, patch

from PIL import Image

from server import preview
from server.accessibility import secure_frames

META = {
    "pid": 42, "window_id": 23, "window_origin": (-400, 30),
    "point_width": 800, "point_height": 480,
    "returned_width": 650, "returned_height": 390,
}
ARGS = ["--pid", "42", "--window-id", "23"]


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.cocoa = self.enterContext(patch.object(preview, "A"))
        self.running = self.cocoa.NSRunningApplication.runningApplicationWithProcessIdentifier_
        self.app = self.running.return_value
        self.app.processIdentifier.return_value = 42
        self.app.launchDate.return_value.timeIntervalSince1970.return_value = 123.4
        self.app.isTerminated.return_value = False
        self.app.isEqual_.return_value = True
        self.control = self.enterContext(patch.object(preview.sessions, "control")).return_value
        self.control.stopped.return_value = False
        permissions = self.enterContext(patch.object(preview.automation, "Quartz"))
        permissions.CGPreflightScreenCaptureAccess.return_value = True
        self.grab = self.enterContext(patch.object(preview.automation.windows, "capture_window"))
        self.target = self.enterContext(patch.object(preview.ax, "Target"))
        self.secure = self.enterContext(patch.object(preview.ax, "secure_frames"))
        self.secure.return_value = [], False
        self.clock = self.enterContext(patch.object(preview.time, "monotonic", return_value=10))
        self.make_panel = self.enterContext(patch.object(preview, "make_panel"))
        self.panel = self.make_panel.return_value
        self.pool = Mock()
        self.frame = self.pool.submit.return_value = Future()
        self.preview = preview.Preview(42, 23, 90, self.pool)
        self.target.return_value.identity = self.preview.identity
        self.target.return_value.pid, self.target.return_value.wid = 42, 23
        self.stdout = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def test_cli_requires_explicit_ids_and_bounded_lifetime(self):
        self.assertEqual(preview.parse(ARGS).lifetime, 90)
        for seconds in [1, 600]:
            self.assertEqual(preview.parse(ARGS + ["--lifetime", str(seconds)]).lifetime, seconds)
        for bad in [[], ARGS[:2], ARGS[2:], ARGS + ["--lifetime", "0"],
                    ARGS + ["--lifetime", "601"], ["--pid", "-2", "--window-id", "5"],
                    ["--pid", "42", "--window-id", "4294967296"], ARGS + ["--private"]]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                preview.parse(bad)
        self.assertEqual(preview.main(["--pid", "secret"]), 1)
        self.assertNotIn("secret", self.stdout.getvalue())
        self.assertFalse(json.loads(self.stdout.getvalue())["ready"])
        self.cocoa.NSApplication.sharedApplication.assert_not_called()

    def test_pointer_uses_both_axes_in_letterboxed_negative_origin_window(self):
        rect = preview.image_rect(META, 288)
        self.assertEqual(rect, (10.0, 30.5, 325.0, 195.0))
        action = {"time": 10, "tool": "click", "point": [-200, 150]}
        self.assertEqual(preview.overlay(action, META, rect, 11), ("点击", (91.25, 176.75)))
        portrait = dict(META, returned_width=300, returned_height=600)
        self.assertEqual(preview.image_rect(portrait, 288), (113.5, 10.0, 118.0, 236.0))
        for point in [[400, 30], [-400, 510], [-401, 0], [math.nan, 0], ["x", 2], None]:
            self.assertIsNone(preview.overlay(dict(action, point=point), META, rect, 11)[1])
        for now in [9, 15]:
            self.assertEqual(preview.overlay(action, META, rect, now), ("预览中", None))
        self.assertEqual(preview.overlay(dict(action, tool="secret"), META, rect, 11),
                         ("预览中", None))

    def fake_capture(self):
        data = io.BytesIO()
        Image.new("RGB", (650, 390), "white").save(data, "PNG")
        self.grab.return_value = data.getvalue(), dict(META)
        return data.getvalue()

    def test_capture_is_bound_to_the_requested_window(self):
        frame = self.fake_capture()
        self.assertEqual(self.preview.capture()[0], frame)
        self.target.assert_called_once_with("42", 23)
        self.secure.assert_called_once_with(self.target.return_value)
        self.grab.assert_called_once_with(42, 23, 650)
        for key in ["pid", "window_id"]:
            self.grab.return_value = frame, {**META, key: 90}
            with self.assertRaises(RuntimeError):
                self.preview.capture()

    def test_each_frame_masks_current_secure_regions_before_display(self):
        self.fake_capture()
        self.secure.side_effect = secure_frames
        self.target.return_value.ax_window = "window"
        tree = {
            "window": {"AXRole": "AXWindow", "AXChildren": ["password"]},
            "password": {"AXWindow": "window", "AXRole": "AXTextField",
                         "AXSubrole": "AXSecureTextField"},
        }

        def attribute(el, name):
            self.assertNotEqual(name, "AXValue")
            self.assertNotEqual((el, name), ("password", "AXChildren"))
            return tree[el].get(name)

        self.enterContext(patch.object(preview.ax, "owner", return_value=42))
        self.enterContext(patch.object(preview.ax, "attr", side_effect=attribute))
        position = self.enterContext(patch.object(preview.ax, "position"))
        for frame, inside, outside in [
            ((-40, 250, 80, 40), (325, 195), (60, 35)),
            ((-370, 50, 80, 40), (60, 35), (325, 195)),
        ]:
            position.return_value = frame
            png, meta = self.preview.capture()
            self.assertEqual(meta["redacted"], 1)
            with Image.open(io.BytesIO(png)) as image:
                self.assertEqual(image.getpixel(inside), (0, 0, 0))
                self.assertEqual(image.getpixel(outside), (255, 255, 255))
        self.assertEqual(self.secure.call_count, 2)

    def test_incomplete_or_unavailable_accessibility_never_grabs_an_image(self):
        self.secure.return_value = [], True
        with self.assertRaises(PermissionError):
            self.preview.capture()
        self.secure.side_effect = PermissionError("AX unavailable")
        with self.assertRaises(PermissionError):
            self.preview.capture()
        self.grab.assert_not_called()

    def test_unlocatable_secure_region_withholds_frame(self):
        self.fake_capture()
        self.secure.return_value = [{"secure": True, "frame": None}], False
        with self.assertRaises(PermissionError):
            self.preview.capture()
        self.make_panel.assert_not_called()

    def test_recycled_pid_or_stop_during_ax_scan_prevents_capture(self):
        self.target.return_value.identity = (42, "other", 234.5)
        with self.assertRaises(RuntimeError):
            self.preview.capture()
        self.secure.assert_not_called()
        self.target.return_value.identity = self.preview.identity
        self.control.stopped.return_value = True
        with self.assertRaises(PermissionError):
            self.preview.capture()
        self.grab.assert_not_called()

    def test_busy_capture_does_not_queue_or_block_and_ready_is_sent_once(self):
        self.preview.poll()
        self.clock.return_value += 1
        self.preview.poll()
        self.pool.submit.assert_called_once_with(self.preview.capture)
        self.make_panel.assert_not_called()
        self.assertFalse(self.stdout.getvalue())
        self.frame.set_result((b"frame", META))
        self.pool.submit.return_value = Future()
        self.preview.poll()
        self.preview.poll()
        self.assertEqual(self.pool.submit.call_count, 2)
        self.panel.orderFrontRegardless.assert_called_once()
        self.panel.displayIfNeeded.assert_called_once()
        self.assertEqual(json.loads(self.stdout.getvalue()), {"ready": True, "pid": os.getpid()})
        self.assertEqual(len(self.stdout.getvalue().splitlines()), 1)
        self.assertFalse(preview.AGYPreviewPanel.canBecomeKeyWindow(None))
        self.assertFalse(preview.AGYPreviewPanel.canBecomeMainWindow(None))

    def test_recycled_pid_rejects_even_completed_frame(self):
        self.preview.poll()
        self.frame.set_result((b"secret", META))
        self.app.launchDate.return_value.timeIntervalSince1970.return_value = 99
        self.preview.tick(Mock())
        self.assertTrue(self.preview.closed)
        self.make_panel.assert_not_called()
        self.assertFalse(self.stdout.getvalue())

    def test_startup_exception_is_sanitized(self):
        self.running.side_effect = RuntimeError("secret path")
        self.assertEqual(preview.main(ARGS), 1)
        self.assertNotIn("secret", self.stdout.getvalue())
        self.assertFalse(json.loads(self.stdout.getvalue())["ready"])
        self.grab.assert_not_called()

    def test_invisible_window_never_reports_ready(self):
        self.preview.poll()
        self.frame.set_result((b"frame", META))
        self.panel.isVisible.return_value = False
        self.preview.tick(Mock())
        self.assertTrue(self.preview.closed)
        self.assertFalse(self.preview.ready)
        self.assertFalse(self.stdout.getvalue())

    def test_lost_window_closes_without_retry_or_disclosing_errors(self):
        self.preview.poll()
        self.frame.set_exception(RuntimeError("secret path"))
        self.preview.panel = self.panel
        timer = Mock()
        self.preview.tick(timer)
        self.panel.orderOut_.assert_called_once_with(None)
        timer.invalidate.assert_called_once()
        self.pool.submit.assert_called_once()
        self.control.stop.assert_not_called()
        self.assertFalse(self.stdout.getvalue())

    def test_external_stop_or_timeout_discards_pending_pixels(self):
        for stopped in [False, True]:
            self.clock.return_value = 10
            self.control.stopped.return_value = False
            p = preview.Preview(42, 23, 1, self.pool)
            self.pool.submit.return_value = Future()
            p.poll()
            self.pool.submit.return_value.set_result((b"frame", META))
            self.control.stopped.return_value = stopped
            self.clock.return_value += 0.5 if stopped else 1
            p.poll()
            self.assertTrue(p.closed)
        self.make_panel.assert_not_called()
        self.control.stop.assert_not_called()

    def test_close_only_dismisses_and_stop_also_sets_control(self):
        self.preview.close()
        self.preview.poll()
        self.control.stop.assert_not_called()
        self.pool.submit.assert_not_called()
        p = preview.Preview(42, 23, 1, self.pool)
        p.stop()
        self.assertTrue(p.closed)
        self.control.stop.assert_called_once()

    def test_failed_stop_stays_visible_until_manual_retry(self):
        self.preview.panel = self.panel
        self.preview.ready = True
        self.control.stop.side_effect = OSError("secret")
        self.preview.stop()
        self.preview.poll()
        self.assertFalse(self.preview.closed)
        self.panel.status.setStringValue_.assert_called_once_with("停止失败")
        self.panel.canvas.update_action.assert_called_once_with(None)
        self.control.stop.assert_called_once()
        self.control.stop.side_effect = None
        self.preview.stop()
        self.assertTrue(self.preview.closed)
        self.assertFalse(self.stdout.getvalue())
