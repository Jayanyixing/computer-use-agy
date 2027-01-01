"""Exercise process/window binding and AX operations against a synthetic tree."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from server import accessibility as ax


def application(pid=42, name="Editor", launch=100):
    return SimpleNamespace(
        processIdentifier=lambda: pid, localizedName=lambda: name,
        bundleIdentifier=lambda: "org.demo." + name.lower(),
        launchDate=lambda: SimpleNamespace(timeIntervalSince1970=lambda: launch),
        isTerminated=lambda: False,
    )


class Element:
    """Keep identity equality even for two identical controls or windows."""

    def __init__(self, role, window=None, pid=42, **attrs):
        self.pid = pid
        self.attrs = dict(AXRole=role, AXWindow=window, AXChildren=[],
                          AXPosition=SimpleNamespace(x=10, y=20),
                          AXSize=SimpleNamespace(width=400, height=300), **attrs)


class AccessibilityTests(unittest.TestCase):
    def setUp(self):
        self.app = application()
        self.apps = [self.app, application(43, "EditorHelper")]
        workspace = SimpleNamespace(runningApplications=lambda: self.apps, frontmostApplication=lambda: self.apps[1])
        running = SimpleNamespace(runningApplicationWithProcessIdentifier_=lambda pid: next(
            (a for a in self.apps if a.processIdentifier() == pid), None))
        self.enterContext(patch.object(ax, "NSWorkspace", SimpleNamespace(sharedWorkspace=lambda: workspace)))
        self.enterContext(patch.object(ax, "NSRunningApplication", running))
        self.enterContext(patch.object(ax, "Quartz", SimpleNamespace(), create=True))
        self.info = {"id": 23, "x": 10, "y": 20, "w": 400, "h": 300, "name": "Draft", "onscreen": True}
        self.enterContext(patch.object(ax.windows, "list_windows",
                                       side_effect=lambda pid: [self.info.copy()] if pid == 42 else []))
        self.enterContext(patch.object(ax.windows, "Quartz", SimpleNamespace()))
        self.clock = self.enterContext(patch.object(ax, "time"))
        self.clock.time.return_value = 1000
        self.clock.monotonic.return_value = 0

        self.window = Element("AXWindow", AXTitle="Draft")
        self.field = Element("AXTextField", self.window, AXTitle="Title", AXValue="old")
        self.button = Element("AXButton", self.window, AXTitle="Save")
        self.window.attrs["AXChildren"] = [self.field, self.button]
        self.root = Element("AXApplication", AXWindows=[self.window],
                            AXFocusedWindow=self.window, AXFocusedUIElement=self.field)
        self.copy = Mock(side_effect=self.read)
        self.write = Mock(return_value=0)
        self.press = Mock(return_value=0)
        self.native = SimpleNamespace(
            AXIsProcessTrusted=lambda: True, kAXErrorCannotComplete=-25204,
            kAXValueCGPointType=1, kAXValueCGSizeType=2, kAXValueCFRangeType=4,
            AXValueGetValue=lambda value, kind, out: (True, value),
            AXUIElementGetPid=lambda el, out: (0, el.pid),
            AXUIElementCreateApplication=lambda pid: self.root if pid == 42 else None,
            AXUIElementSetMessagingTimeout=lambda el, seconds: 0,
            AXUIElementCopyAttributeValue=self.copy,
            AXUIElementIsAttributeSettable=lambda el, name, out: (0, True),
            AXUIElementCopyActionNames=lambda el, out: (0, ["AXPress"]),
            AXUIElementPerformAction=self.press, AXUIElementSetAttributeValue=self.write,
            AXUIElementCopyElementAtPosition=Mock(return_value=(0, self.button)),
        )
        self.enterContext(patch.object(ax, "AX", self.native))
        self.target = ax.Target("Editor", 23)

    def read(self, el, key, out):
        return (0, el.attrs[key]) if key in el.attrs else (-25205, None)

    def test_exact_process_only_and_duplicate_names_require_pid(self):
        for key in ("Editor", "org.demo.editor", "42"):
            self.assertIs(ax.application(key), self.app)
        for key in ("Edit", "org.demo", "99"):
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                ax.application(key)
        self.apps.append(application(44))
        with self.assertRaises(RuntimeError):
            ax.application("Editor")
        self.assertIs(ax.application("44"), self.apps[-1])

    def test_revalidate_before_dispatch(self):
        button = ax.resolve(self.target, {"label": "Save"})
        for change in ({"x": 40}, {"h": 299}, {"onscreen": False}):
            with patch.dict(self.info, change), self.assertRaises(RuntimeError):
                ax.perform(self.target, button, {}, "AXPress")
        self.apps[0] = application(launch=101)
        with self.assertRaises(RuntimeError):
            ax.perform(self.target, button, {}, "AXPress")
        self.press.assert_not_called()

    def test_identical_windows_cannot_be_disambiguated_by_order(self):
        self.root.attrs["AXWindows"].append(Element("AXWindow", AXTitle="Draft"))
        with self.assertRaises(RuntimeError):
            ax.scan(self.target, {})

    def test_denied_access_cannot_query_the_tree_or_hit_test(self):
        self.native.AXIsProcessTrusted = lambda: False
        with self.assertRaises(PermissionError):
            ax.scan(self.target, {})
        with self.assertRaises(PermissionError):
            self.target.hit(10, 20)
        self.copy.assert_not_called()
        self.native.AXUIElementCopyElementAtPosition.assert_not_called()

    def test_pending_edit_fails_if_control_changes_after_resolution(self):
        field = ax.resolve(self.target, {"label": "Title"})
        for attrs in ({"AXEnabled": False}, {"AXValue": "user edit"},
                      {"AXWindow": Element("AXWindow")}, {"AXProtectedContent": True}):
            with (self.subTest(attrs=attrs), patch.dict(self.field.attrs, attrs),
                  self.assertRaises((RuntimeError, PermissionError))):
                ax.text_edit(self.target, field, {"text": "new"}, insert=False)
        self.field.pid = 43
        with self.assertRaises(RuntimeError):
            ax.text_edit(self.target, field, {"text": "new"}, insert=False)
        self.write.assert_not_called()

    def test_reject_foreign_hit_and_foreign_keyboard_focus(self):
        other = Element("AXWindow", AXTitle="Other")
        for el in (Element("AXButton", self.window, pid=43), Element("AXButton", other)):
            self.native.AXUIElementCopyElementAtPosition.return_value = (0, el)
            self.root.attrs["AXFocusedUIElement"] = el
            with self.assertRaises(RuntimeError):
                self.target.hit(40, 30)
            with self.assertRaises(RuntimeError):
                self.target.check_key_window()
        self.press.assert_not_called()

    def test_scan_skips_foreign_process_or_window_before_reading_values(self):
        for foreign in (Element("AXTextField", self.window, pid=43, AXValue="other process"),
                        Element("AXTextField", Element("AXWindow"), AXValue="other window")):
            with self.subTest(origin=foreign.attrs["AXValue"]):
                self.window.attrs["AXChildren"] = [self.button, foreign]
                self.copy.reset_mock()
                nodes, partial = ax.scan(self.target, {})
                self.assertTrue(partial)
                self.assertIn(self.button, [node.el for node in nodes])
                self.assertNotIn(foreign, [node.el for node in nodes])
                for call in self.copy.call_args_list:
                    el, key, _ = call.args
                    if el is foreign:
                        self.assertNotIn(key, {"AXValue", "AXChildren"})

    def test_hit_must_be_inside_window_and_control(self):
        for point in [(410, 20), (10, 320), (9, 20)]:
            with self.assertRaises(ValueError):
                self.target.hit(*point)
        self.native.AXUIElementCopyElementAtPosition.assert_not_called()
        self.button.attrs["AXPosition"].x = 30
        with self.assertRaises(RuntimeError):
            self.target.hit(10, 20)
        self.assertIs(self.target.hit(30, 20), self.button)

    def test_duplicate_and_incomplete_matches_are_not_unique(self):
        duplicate = Element("AXButton", self.window, AXTitle="Save")
        self.window.attrs["AXChildren"].append(duplicate)
        for extra in ({}, {"max_nodes": 3}):
            with self.assertRaises(RuntimeError):
                ax.resolve(self.target, {"label": "Save", **extra})
        second = ax.resolve(self.target, {"label": "Save", "match_index": 1})
        self.assertIs(second.el, duplicate)
        with self.assertRaises(ValueError):
            ax.resolve(self.target, {"label": "Save", "match_index": 2})

    def test_refs_expire_and_do_not_follow_changed_values_or_windows(self):
        field = ax.resolve(self.target, {"label": "Title"})
        ref = field.public(self.target, 1000, 1)["ref"]
        self.assertIs(ax.resolve(self.target, {"ref": ref}).el, self.field)
        with patch.dict(self.field.attrs, AXValue="changed"), self.assertRaises(RuntimeError):
            ax.resolve(self.target, {"ref": ref})
        with patch.dict(self.info, id=24), self.assertRaises(RuntimeError):
            ax.resolve(ax.Target("Editor", 24), {"ref": ref})
        self.clock.time.return_value += ax.REF_LIFETIME + 1
        with self.assertRaises(RuntimeError):
            ax.resolve(self.target, {"ref": ref})

    def test_protected_controls_are_never_read_descended_into_or_written(self):
        for flag in ({"AXSubrole": "AXSecureTextField"}, {"AXProtectedContent": True},
                     {"AXRole": "AXSecureTextField"}):
            child = Element("AXStaticText", self.window, AXValue="secret")
            with self.subTest(flag=flag), patch.dict(self.field.attrs, flag, AXChildren=[child]):
                self.copy.reset_mock()
                field = ax.resolve(self.target, {"label": "Title"})
                public = field.public(self.target, 1000, 1)
                self.assertTrue(public["secure"])
                self.assertNotIn("value", public)
                self.assertNotIn("ref", public)
                with self.assertRaises(PermissionError):
                    ax.text_edit(self.target, field, {"text": "new"}, insert=False)
                with self.assertRaises(PermissionError):
                    self.target.check_key_window()
                for call in self.copy.call_args_list:
                    el, key, _ = call.args
                    self.assertIsNot(el, child)
                    if el is self.field:
                        self.assertNotIn(key, {"AXValue", "AXSelectedText", "AXChildren"})
        self.write.assert_not_called()

    def test_dry_run_does_not_send_actions_or_edits(self):
        button = ax.resolve(self.target, {"label": "Save"})
        field = ax.resolve(self.target, {"label": "Title"})
        plan = ax.perform(self.target, button, {"dry_run": True}, "AXPress")
        edit = ax.text_edit(self.target, field, {"dry_run": True, "text": "new"}, insert=False)
        self.assertEqual((plan["status"], edit["status"]), ("planned", "planned"))
        self.press.assert_not_called()
        self.write.assert_not_called()

    def test_failed_last_minute_guard_blocks_all_input_methods(self):
        button = ax.resolve(self.target, {"label": "Save"})
        field = ax.resolve(self.target, {"label": "Title"})
        area, _ = self.scroll_area(.5)
        self.target.before_input = Mock(side_effect=RuntimeError("focus changed"))
        with self.assertRaisesRegex(RuntimeError, "focus changed"):
            ax.perform(self.target, button, {}, "AXPress")
        with self.assertRaisesRegex(RuntimeError, "focus changed"):
            ax.text_edit(self.target, field, {"text": "new"}, insert=False)
        with self.assertRaisesRegex(RuntimeError, "focus changed"):
            ax.scroll(self.target, area, {"direction": "down"})
        self.press.assert_not_called()
        self.write.assert_not_called()

    def test_press_timeout_or_interruption_never_retries(self):
        button = ax.resolve(self.target, {"label": "Save"})
        for outcome in (self.native.kAXErrorCannotComplete, OSError("lost connection")):
            self.press.reset_mock()
            self.press.side_effect = [outcome]
            with self.assertRaises(ax.Unverified):
                ax.perform(self.target, button, {}, "AXPress")
            self.press.assert_called_once_with(self.button, "AXPress")
        self.write.assert_not_called()

    def test_only_supported_action_is_dispatched_and_success_is_not_assumed(self):
        button = ax.resolve(self.target, {"label": "Save"})
        with self.assertRaises(RuntimeError):
            ax.perform(self.target, button, {}, "AXShowMenu")
        self.press.assert_not_called()
        outcome = ax.perform(self.target, button, {}, "AXPress")
        self.assertEqual(outcome["status"], "dispatched")
        self.press.assert_called_once_with(self.button, "AXPress")

    def test_write_rejection_is_distinct_from_uncertain_delivery(self):
        field = ax.resolve(self.target, {"label": "Title"})
        self.native.AXUIElementIsAttributeSettable = lambda el, key, out: (0, False)
        with self.assertRaises(RuntimeError):
            ax.text_edit(self.target, field, {"text": "new"}, insert=False)
        self.write.assert_not_called()
        self.native.AXUIElementIsAttributeSettable = lambda el, key, out: (0, True)
        self.write.return_value = -25205
        with self.assertRaises(RuntimeError) as rejection:
            ax.text_edit(self.target, field, {"text": "new"}, insert=False)
        self.assertNotIsInstance(rejection.exception, ax.Unverified)
        self.write.assert_called_once_with(self.field, "AXValue", "new")
        self.press.assert_not_called()

    def test_text_timeout_or_mismatched_readback_is_unverified(self):
        field = ax.resolve(self.target, {"label": "Title"})
        for outcome in (self.native.kAXErrorCannotComplete, 0):
            self.write.reset_mock()
            self.write.return_value = outcome
            with self.subTest(outcome=outcome), self.assertRaises(ax.Unverified):
                ax.text_edit(self.target, field, {"text": "OLD"}, insert=False)
            self.write.assert_called_once_with(self.field, "AXValue", "OLD")

    def test_text_readback_failure_after_send_is_unverified(self):
        field = ax.resolve(self.target, {"label": "Title"})
        self.write.side_effect = self.fail_readback
        with self.assertRaises(ax.Unverified):
            ax.text_edit(self.target, field, {"text": "new"}, insert=False)
        self.write.assert_called_once_with(self.field, "AXValue", "new")

    def fail_readback(self, changed, key, value):
        def read(el, attr, out):
            if el is changed and attr == "AXValue":
                return self.native.kAXErrorCannotComplete, None
            return self.read(el, attr, out)
        self.copy.side_effect = read
        return 0

    def test_insert_and_replace_use_utf16_offsets_and_verify_whole_text(self):
        # PyObjC returns a (location, length) tuple in UTF-16 code units.
        for span, expected in [((3, 0), "A🙂新B"), ((1, 2), "A新B"), ((3, 1), "A🙂新")]:
            with self.subTest(span=span):
                self.field.attrs.update(AXValue="A🙂B", AXSelectedTextRange=span)
                self.write.reset_mock()
                self.write.side_effect = lambda el, key, value, expected=expected: el.attrs.update(AXValue=expected) or 0
                field = ax.resolve(self.target, {"label": "Title"})
                result = ax.text_edit(self.target, field, {"text": "新"}, insert=True)
                self.assertEqual(result["status"], "verified")
                self.write.assert_called_once_with(self.field, "AXSelectedText", "新")

    def test_missing_invalid_or_split_surrogate_selection_never_writes(self):
        for span in [None, (-1, 0), (1, -1), (4, 1), (2, 0), (1, 1)]:
            self.field.attrs.update(AXValue="A🙂B", AXSelectedTextRange=span)
            field = ax.resolve(self.target, {"label": "Title"})
            with self.subTest(span=span):
                with self.assertRaises((RuntimeError, ValueError)) as caught:
                    ax.text_edit(self.target, field, {"text": "新"}, insert=True)
                self.assertNotIsInstance(caught.exception, UnicodeDecodeError)
        self.write.assert_not_called()

    def scroll_area(self, start):
        bar = Element("AXScrollBar", self.window, AXValue=start)
        area = Element("AXScrollArea", self.window, AXVerticalScrollBar=bar)
        self.window.attrs["AXChildren"] = [self.field, self.button, area]
        return ax.resolve(self.target, {"role": "ScrollArea"}), bar

    def test_scroll_boundary_or_unreadable_value_never_writes(self):
        for direction, start in [("down", 1), ("up", 0), ("down", None), ("up", 1.1),
                                 ("down", float("nan")), ("down", False), ("up", True)]:
            area, _ = self.scroll_area(start)
            with self.subTest(start=start), self.assertRaises(RuntimeError):
                ax.scroll(self.target, area, {"direction": direction})
        self.write.assert_not_called()
        self.press.assert_not_called()

    def test_scroll_clamps_and_reports_observed_position(self):
        area, bar = self.scroll_area(.95)
        self.write.side_effect = lambda el, key, value: el.attrs.update(AXValue=.99) or 0
        result = ax.scroll(self.target, area, {"direction": "down", "amount": 20})
        self.write.assert_called_once_with(bar, "AXValue", 1.0)
        self.assertEqual((result["status"], result["fraction"]), ("verified", .99))

    def test_scroll_unchanged_reversed_or_out_of_range_is_unverified(self):
        for actual in (.5, .4, 1.5, float("nan"), True):
            area, bar = self.scroll_area(.5)
            self.write.reset_mock()
            self.write.side_effect = lambda el, key, value, actual=actual: el.attrs.update(AXValue=actual) or 0
            with self.subTest(actual=actual), self.assertRaises(ax.Unverified):
                ax.scroll(self.target, area, {"direction": "down", "amount": 25})
            self.write.assert_called_once_with(bar, "AXValue", .75)
        self.press.assert_not_called()

    def test_scroll_readback_failure_after_send_is_unverified(self):
        area, bar = self.scroll_area(.5)
        self.write.side_effect = self.fail_readback
        with self.assertRaises(ax.Unverified):
            ax.scroll(self.target, area, {"direction": "up", "amount": 25})
        self.write.assert_called_once_with(bar, "AXValue", .25)
