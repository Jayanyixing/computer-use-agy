"""Exercise the command boundary with synthetic windows, never the user's desktop."""

import json
import unittest
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from server import accessibility as ax
from server import automation, sessions, target_events, vision

if __package__:
    from .test_accessibility import Element, application
else:
    from test_accessibility import Element, application


def step(tool, **args):
    return {"tool": tool, "args": args}


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.apps = [application()]
        workspace = SimpleNamespace(runningApplications=lambda: self.apps,
                                    URLForApplicationWithBundleIdentifier_=lambda bundle: object())
        for module in (ax, automation):
            self.enterContext(patch.object(module, "NSWorkspace", SimpleNamespace(sharedWorkspace=lambda: workspace)))
        running = SimpleNamespace(runningApplicationWithProcessIdentifier_=lambda pid: next(
            (app for app in self.apps if app.processIdentifier() == pid), None))
        self.enterContext(patch.object(ax, "NSRunningApplication", running))
        self.enterContext(patch.object(ax, "front_pid", return_value=77))
        self.enterContext(patch.object(automation.time, "sleep"))
        self.control = Mock()
        self.control.exclusive.return_value = nullcontext()
        self.enterContext(patch.object(sessions, "control", return_value=self.control))

        self.windows = [{"id": 23, "x": 10, "y": 20, "w": 400, "h": 300, "name": "Draft", "onscreen": True}]
        self.enterContext(patch.object(ax.windows, "list_windows", side_effect=lambda pid: [
            info.copy() for info in self.windows if pid == 42]))
        self.enterContext(patch.object(ax.windows, "Quartz", SimpleNamespace()))
        self.capture = self.enterContext(patch.object(ax.windows, "capture_window"))
        self.launch = self.enterContext(patch.object(automation.subprocess, "run",
                                                     return_value=SimpleNamespace(returncode=0)))
        self.events = SimpleNamespace(
            CGPreflightPostEventAccess=lambda: True, CGPreflightScreenCaptureAccess=lambda: True,
            kCGEventSourceStatePrivate=0, CGEventSourceCreate=Mock(return_value=object()),
            CGEventSourceSetLocalEventsSuppressionInterval=Mock(), CGEventCreateKeyboardEvent=Mock(),
            CGEventSetFlags=Mock(), CGEventPostToPid=Mock(),
        )
        for module in (automation, target_events):
            self.enterContext(patch.object(module, "Quartz", self.events))

        self.window = Element("AXWindow", AXTitle="Draft")
        self.button = Element("AXButton", self.window, AXTitle="Save")
        self.field = Element("AXTextField", self.window, AXTitle="Title", AXValue="old", AXSelectedTextRange=(3, 0))
        self.window.attrs["AXChildren"] = [self.button, self.field]
        self.root = Element("AXApplication", AXWindows=[self.window], AXFocusedWindow=self.window,
                            AXFocusedUIElement=self.field)
        self.read = Mock(side_effect=self.attribute)
        self.write = Mock(side_effect=self.set_text)
        self.press = Mock(return_value=0)
        bridge = SimpleNamespace(
            AXIsProcessTrusted=lambda: True, kAXErrorCannotComplete=-25204,
            kAXErrorAttributeUnsupported=-25205, kAXErrorNoValue=-25212, kAXErrorInvalidUIElement=-25202,
            kAXValueCGPointType=1, kAXValueCGSizeType=2, kAXValueCFRangeType=4,
            AXValueGetValue=lambda value, kind, out: (True, value),
            AXUIElementGetPid=lambda el, out: (0, el.pid),
            AXUIElementCreateApplication=lambda pid: self.root if pid == 42 else None,
            AXUIElementSetMessagingTimeout=lambda el, seconds: 0,
            AXUIElementCopyAttributeValue=self.read,
            AXUIElementIsAttributeSettable=lambda el, name, out: (0, True),
            AXUIElementCopyActionNames=lambda el, out: (0, ["AXPress"]),
            AXUIElementPerformAction=self.press, AXUIElementSetAttributeValue=self.write,
        )
        self.enterContext(patch.object(ax, "AX", bridge))

    @staticmethod
    def attribute(el, key, out):
        return (0, el.attrs[key]) if key in el.attrs else (-25205, None)

    @staticmethod
    def set_text(el, key, text):
        if key == "AXSelectedText":
            start, length = el.attrs["AXSelectedTextRange"]
            old = el.attrs["AXValue"]
            text = old[:start] + text + old[start + length:]
        el.attrs["AXValue"] = text
        return 0

    def command(self, tool, **args):
        return automation.execute(tool, {"app": "Editor", "window_id": 23, **args})[0]

    def ref(self, label):
        result = self.command("observe")
        self.assertTrue(result["ok"], result)
        return next(node["ref"] for node in result["nodes"] if node.get("label") == label)

    def test_ax_only_lists_the_other_stacked_window(self):
        self.windows.append({**self.windows[0], "id": 24, "name": "Other"})
        self.window.attrs["AXTitle"] = "Other"
        result = self.command("click", label="Save")
        self.press.assert_not_called()
        self.assertFalse(result["ok"], result)

    def test_stacked_windows_with_a_unique_title_dispatch_to_the_right_button(self):
        self.windows.append({**self.windows[0], "id": 24, "name": "Other"})
        other = Element("AXWindow", AXTitle="Other")
        other.attrs["AXChildren"] = [Element("AXButton", other, AXTitle="Save")]
        self.root.attrs["AXWindows"].insert(0, other)
        result = self.command("click", label="Save")
        self.assertTrue(result["ok"], result)
        self.press.assert_called_once_with(self.button, "AXPress")

    def test_batch_ref_cannot_follow_a_change_of_document(self):
        ref = self.ref("Save")

        def rename(el, key, value):
            self.window.attrs["AXTitle"] = self.windows[0]["name"] = "Other"
            return self.set_text(el, key, value)

        self.write.side_effect = rename
        result = self.command("batch", steps=[
            step("set_value", label="Title", text="Other"), step("click", ref=ref)])
        self.write.assert_called_once_with(self.field, "AXValue", "Other")
        self.press.assert_not_called()
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["failed_tool"], "click")
        self.assertEqual(result["completed"][0]["status"], "verified")

    def test_selection_drift_invalidates_an_observed_insertion_point(self):
        ref = self.ref("Title")
        plan = self.command("type_text", ref=ref, text="X", dry_run=True)
        self.assertEqual(plan["status"], "planned")
        self.field.attrs["AXSelectedTextRange"] = (0, 3)
        result = self.command("type_text", ref=ref, text="X")
        self.write.assert_not_called()
        self.assertEqual(self.field.attrs["AXValue"], "old")
        self.assertFalse(result["ok"], result)

    def test_selection_changes_during_edit_before_dispatch(self):
        def move_selection(el, key, out):
            answer = self.attribute(el, key, out)
            if el is self.field and key == "AXSelectedTextRange":
                el.attrs[key] = (0, 3)
            return answer

        self.read.side_effect = move_selection
        result = self.command("type_text", label="Title", text="X")
        self.assertEqual(self.field.attrs["AXSelectedTextRange"], (0, 3))
        self.write.assert_not_called()
        self.assertEqual(self.field.attrs["AXValue"], "old")
        self.assertFalse(result["ok"], result)

    def test_stop_during_final_keyboard_target_check_prevents_key_down(self):
        def stop_during_read(el, key, out):
            if key == "AXFocusedUIElement" and self.events.CGEventCreateKeyboardEvent.called:
                self.control.check.side_effect = sessions.Stopped("Stop")
            return self.attribute(el, key, out)

        self.read.side_effect = stop_during_read
        result = self.command("press_key", mode="targeted", key="return")
        self.assertIsInstance(self.control.check.side_effect, sessions.Stopped)
        self.events.CGEventPostToPid.assert_not_called()
        self.assertFalse(result["ok"], result)

    def test_output_node_limit_cannot_remove_a_secure_mask_before_ocr(self):
        self.field.attrs["AXProtectedContent"] = True
        self.field.attrs["AXSize"] = SimpleNamespace(width=50, height=40)
        buffer = BytesIO()
        Image.new("RGB", (400, 300), "red").save(buffer, format="PNG")
        self.capture.return_value = buffer.getvalue(), {
            "pid": 42, "window_id": 23, "window_origin": [10, 20], "point_width": 400,
            "point_height": 300, "returned_width": 400, "returned_height": 300,
        }
        with patch.object(vision, "_recognize", return_value=[]) as recognize:
            result, png = automation.execute("observe", {"app": "Editor", "window_id": 23,
                                                         "max_nodes": 1, "ocr": True})
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["nodes"]), 1)
        self.assertTrue(result["truncated"])
        recognize.assert_called_once()
        for data in (recognize.call_args.args[0], png):
            with Image.open(BytesIO(data)) as image:
                self.assertEqual(image.getpixel((5, 5)), (0, 0, 0))
                self.assertEqual(image.getpixel((100, 100)), (255, 0, 0))
        self.assertEqual(result["image"]["redacted"], 1)

    def test_wait_does_not_verify_when_stopped_during_scan(self):
        def stop(*args):
            self.control.check.side_effect = sessions.Stopped("Stop")
            return [], False

        with patch.object(ax, "scan", side_effect=stop) as scan:
            result = self.command("wait_for", state="absent", label="Save", timeout_ms=50)
        scan.assert_called_once()
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"], "stopped")

    def test_wait_does_not_verify_when_window_disappears_during_scan(self):
        def close(*args):
            self.windows.clear()
            return [], False

        with patch.object(ax, "scan", side_effect=close) as scan:
            result = self.command("wait_for", state="absent", label="Save", timeout_ms=50)
        scan.assert_called_once()
        self.assertFalse(result["ok"], result)

    def fail_children_read(self, group):
        def invalid(el, key, out):
            if el is group and key == "AXChildren":
                return ax.AX.kAXErrorInvalidUIElement, None
            return self.attribute(el, key, out)

        self.read.side_effect = invalid

    def test_failed_children_read_cannot_prove_absence(self):
        self.fail_children_read(self.window)
        result = self.command("wait_for", label="Save", state="absent", timeout_ms=50)
        self.read.assert_any_call(self.window, "AXChildren", None)
        self.assertFalse(result["ok"], result)

    def test_failed_children_read_cannot_prove_unique_selector(self):
        group = Element("AXGroup", self.window)
        group.attrs["AXChildren"] = [Element("AXButton", self.window, AXTitle="Save")]
        self.window.attrs["AXChildren"].append(group)
        self.fail_children_read(group)
        result = self.command("click", label="Save")
        self.read.assert_any_call(group, "AXChildren", None)
        self.press.assert_not_called()
        self.assertFalse(result["ok"], result)

    def test_ambiguous_running_bundle_does_not_launch(self):
        self.apps.append(application(44))
        result, _ = automation.execute("open_app", {"bundle": "org.demo.editor"})
        self.launch.assert_not_called()
        self.assertFalse(result["ok"], result)

    def test_elapsed_time_cannot_verify_a_click_before_return(self):
        result = self.command("batch", steps=[
            step("click", label="Save"), step("wait", ms=100),
            step("press_key", mode="targeted", key="return")])
        self.press.assert_called_once_with(self.button, "AXPress")
        self.events.CGEventPostToPid.assert_not_called()
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["failed_tool"], "press_key")
        self.assertEqual(result["failed_step"], 2)
        self.assertIn("wait_for", result["message"])

    def test_verified_click_allows_the_next_input(self):
        def save(*args):
            self.button.attrs["AXTitle"] = "Saved"
            return 0

        self.press.side_effect = save
        result = self.command("batch", steps=[
            step("click", label="Save"), step("wait_for", label="Saved", timeout_ms=50),
            step("set_value", label="Title", text="new")])
        self.assertTrue(result["ok"], result)
        self.assertEqual([r["status"] for r in result["completed"]], ["dispatched", "verified", "verified"])
        self.press.assert_called_once_with(self.button, "AXPress")
        self.write.assert_called_once_with(self.field, "AXValue", "new")

    def test_document_change_behind_same_title_invalidates_ref(self):
        self.window.attrs["AXDocument"] = "file:///private/sample1/Draft"
        ref = self.ref("Title")
        self.window.attrs["AXDocument"] = "file:///private/sample2/Draft"
        result = self.command("set_value", ref=ref, text="new")
        self.assertFalse(result["ok"])
        self.assertNotIn("/private/", json.dumps(result))
        self.write.assert_not_called()

    def test_takeover_invalidates_past_background_reference(self):
        ref = self.ref("Save")
        with patch.object(ax, "front_pid", return_value=42):
            result = self.command("click", ref=ref)
        self.press.assert_not_called()
        self.assertFalse(result["ok"])

    def test_text_query_counts_utf16_and_issues_a_fresh_reference(self):
        self.field.attrs["AXValue"] = "a" * 300 + "🌏 目标 🌏 目标"
        self.field.attrs["AXSelectedTextRange"] = (0, 0)
        self.enterContext(patch.object(ax.AX, "AXValueCreate", lambda _, value: value, create=True))
        item = next(n for n in self.command("observe")["nodes"] if n.get("label") == "Title")
        self.assertTrue(item["value_truncated"])
        self.assertEqual(len(item["value"]), 240)
        self.assertFalse(self.command("select_text", ref=item["ref"], query="目标")["ok"])
        self.write.assert_not_called()
        self.write.side_effect = lambda el, key, value: el.attrs.update({key: value}) or 0
        selected = self.command("select_text", ref=item["ref"], query="目标", occurrence=1)
        self.assertTrue(selected["ok"], selected)
        self.assertEqual(selected["selection_utf16"], (309, 2))
        self.assertNotEqual(selected["ref"], item["ref"])
        self.assertFalse(self.command("type_text", ref=selected["ref"], text="X", expected_selection="other")["ok"])
        self.write.assert_called_once()
