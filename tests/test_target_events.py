"""No live event source, PID delivery, or accessibility permissions required."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import Quartz

from server import target_events

POINT = {"x": -10.5, "y": 25}
DRAG = {"x1": -20, "y1": 20, "x2": 16, "y2": 56}
TARGET = {"pid": 123, "window_id": 451, "bounds": (-20.0, 20.0, 40.0, 40.0)}


class TargetEventsTest(unittest.TestCase):
    def setUp(self):
        # Only expose the intended transport. A global fallback cannot reach Quartz.
        self.calls = []
        self.source = object()
        self.check = Mock(side_effect=lambda: self.calls.append("check"))
        self.q = SimpleNamespace(
            kCGEventSourceStatePrivate=Quartz.kCGEventSourceStatePrivate,
            kCGMouseEventClickState=Quartz.kCGMouseEventClickState,
            kCGEventLeftMouseDragged=Quartz.kCGEventLeftMouseDragged,
            kCGScrollEventUnitLine=Quartz.kCGScrollEventUnitLine,
            kCGEventMouseMoved=Quartz.kCGEventMouseMoved,
            CGEventSourceCreate=Mock(return_value=self.source),
            CGEventSourceSetLocalEventsSuppressionInterval=Mock(),
            CGEventCreateMouseEvent=Mock(side_effect=self.event),
            CGEventCreateKeyboardEvent=Mock(side_effect=self.event),
            CGEventCreateScrollWheelEvent2=Mock(side_effect=self.event),
            CGEventSetIntegerValueField=lambda e, field, value: e.update({field: value}),
            CGEventGetIntegerValueField=lambda e, field: e.get(field, 0),
            CGEventSetLocation=lambda e, point: e.update(location=point),
            CGEventSetFlags=lambda e, flags: e.update(flags=flags),
            CGEventPostToPid=Mock(side_effect=lambda pid, event: self.calls.append((pid, event))),
        )
        def encode(source, kind, point, button, wid, bounds, clicks, number):
            self.assertEqual((wid, bounds), (TARGET["window_id"], TARGET["bounds"]))
            return self.q.CGEventCreateMouseEvent(source, kind, point, button)

        self.enterContext(patch.object(target_events, "_window_event", side_effect=encode))
        self.enterContext(patch.object(target_events, "Quartz", self.q))
        self.enterContext(patch.object(target_events.time, "sleep"))

    def event(self, source, *args):
        self.assertIs(source, self.source)
        return {"args": args}

    def post(self, tool, args, **override):
        return target_events.post_to_window(tool, args, check=self.check, **(TARGET | override))

    def events(self, count, *, pointer=True, expected_flags=0):
        self.q.CGEventSourceCreate.assert_called_once_with(Quartz.kCGEventSourceStatePrivate)
        self.q.CGEventSourceSetLocalEventsSuppressionInterval.assert_called_once_with(self.source, 0.0)
        self.assertEqual(self.calls[::2], ["check"] * count)
        self.assertEqual(len(self.calls), count * 2)
        events = []
        for pid, event in self.calls[1::2]:
            self.assertEqual(pid, TARGET["pid"])
            if pointer:
                self.assertEqual((event[91], event[92]), (451, 451))
                self.assertEqual(event["flags"], expected_flags)
            events.append(event)
        return events

    def test_click_uses_explicit_button_and_click_state_on_both_edges(self):
        result = self.post("click", POINT | {"button": "middle", "count": 2})
        self.assertIn("posted", result)
        self.assertIn("unverified", result)
        events = self.events(4)
        self.assertEqual([e["args"] for e in events], [
            (kind, (-10.5, 25.0), Quartz.kCGMouseButtonCenter)
            for kind in [Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp] * 2
        ])
        self.assertEqual([e[Quartz.kCGMouseEventClickState] for e in events], [1, 1, 2, 2])

    def test_move_includes_top_left_boundary(self):
        self.post("move_mouse", {"x": -20, "y": 20})
        self.assertEqual(self.events(1)[0]["args"][:2], (Quartz.kCGEventMouseMoved, (-20, 20)))

    def test_scroll_sets_both_window_fields_location_and_signed_wheel_axis(self):
        self.post("scroll", POINT | {"direction": "left", "amount": 5})
        event, = self.events(1)
        self.assertEqual(event["args"], (Quartz.kCGScrollEventUnitLine, 2, 0, -5, 0))
        self.assertEqual(event["location"], (-10.5, 25.0))

    def test_ignored_or_changed_window_field_blocks_post(self):
        for tool, args, field, hint in [
            ("scroll", POINT | {"direction": "down"}, 91, "AX scroll"),
            ("click", POINT, 92, "target window"),
        ]:
            with self.subTest(tool=tool):
                self.q.CGEventGetIntegerValueField = lambda e, f, field=field: 0 if f == field else e[f]
                with self.assertRaisesRegex(RuntimeError, hint):
                    self.post(tool, args)
                self.q.CGEventPostToPid.assert_not_called()

    def test_drag_checks_and_binds_each_position(self):
        self.post("drag", DRAG)
        events = self.events(20)
        self.assertEqual(events[0]["args"], (Quartz.kCGEventLeftMouseDown, (-20, 20), 0))
        for i, event in enumerate(events[1:-1], 1):
            self.assertEqual(event["args"], (Quartz.kCGEventLeftMouseDragged, (-20 + 2*i, 20 + 2*i), 0))
        self.assertEqual(events[-1]["args"], (Quartz.kCGEventLeftMouseUp, (16, 56), 0))

    def test_interrupted_drag_rechecks_and_releases_at_last_safe_point(self):
        create = self.q.CGEventCreateMouseEvent

        def fail_third(*args):
            return None if create.call_count == 3 else self.event(*args)

        create.side_effect = fail_third
        with self.assertRaisesRegex(RuntimeError, "create targeted drag"):
            self.post("drag", DRAG)
        self.assertEqual(self.events(3)[-1]["args"], (Quartz.kCGEventLeftMouseUp, (-18, 22), 0))

    def test_drag_cleanup_does_not_swallow_a_failed_recheck(self):
        failure = RuntimeError("window replaced")
        self.check.side_effect = [None, failure]
        self.q.CGEventCreateMouseEvent.side_effect = [{}, None, {}]
        with self.assertRaises(RuntimeError) as caught:
            self.post("drag", DRAG)
        self.assertIs(caught.exception, failure)
        self.q.CGEventPostToPid.assert_called_once()

    def test_target_loss_forbids_cleanup_or_next_keystroke(self):
        for tool, args in [("drag", DRAG), ("press_key", {"key": "tab", "times": 2}), ("click", POINT)]:
            with self.subTest(tool=tool):
                failure = RuntimeError("focus changed")
                self.check.side_effect = [None, failure]
                self.q.CGEventPostToPid.reset_mock()
                with self.assertRaises(RuntimeError) as caught:
                    self.post(tool, args)
                self.assertIs(caught.exception, failure)
                self.q.CGEventPostToPid.assert_called_once()

    def test_pointer_modifiers_are_opt_in_and_apply_through_release(self):
        self.post("drag", DRAG | {"modifiers": ["cmd"]})
        self.assertEqual([e["flags"] for e in self.events(20, expected_flags=Quartz.kCGEventFlagMaskCommand)], [Quartz.kCGEventFlagMaskCommand] * 20)

    def test_key_flags_are_explicit_on_down_and_up(self):
        self.post("press_key", {"key": "A", "modifiers": ["cmd", "option"], "times": 2})
        events = self.events(4, pointer=False)
        self.assertEqual([e["args"] for e in events], [(0, True), (0, False)] * 2)
        for event in events:
            self.assertEqual(event["flags"], Quartz.kCGEventFlagMaskCommand | Quartz.kCGEventFlagMaskAlternate)
            self.assertNotIn(91, event)
            self.assertNotIn(92, event)

    def test_unmodified_key_always_clears_flags(self):
        self.post("press_key", {"key": "return"})
        self.assertEqual([e["flags"] for e in self.events(2, pointer=False)], [0, 0])

    def test_dry_run_and_post_both_reject_unsafe_arguments_before_source_creation(self):
        target_events.validate_event("drag", DRAG, TARGET["bounds"])
        for tool, args in [
            ("type_text", {"text": "x"}), ("click", {"index": 2}), ("scroll", {"direction": "up"}),
            ("scroll", POINT | {"direction": "other"}), ("scroll", POINT | {"direction": "up", "amount": 101}),
            ("move_mouse", {"x": 20, "y": 25}), ("click", {"x": -20.1, "y": 25}),
            ("drag", DRAG | {"y2": 60}), ("drag", DRAG | {"x1": 20}), ("drag", POINT),
            ("click", POINT | {"button": "unknown"}), ("click", POINT | {"modifiers": ["cmdd"]}),
            ("press_key", {"key": "x", "modifiers": ["cmdd"]}), ("press_key", {"key": "?"}),
            ("press_key", {"key": "x", "modifiers": "cmd"}), ("press_key", {"key": "x", "times": 21}),
            *(("click", POINT | {"count": n}) for n in [True, -1, 0, 1.0, 4, "1"]),
            *(("click", POINT | {"x": x}) for x in [True, None, "0", float("inf"), float("nan"), 10**500]),
        ]:
            with self.subTest(tool=tool, args=args):
                error = TypeError if isinstance(args.get("modifiers"), str) else ValueError
                with self.assertRaises(error):
                    target_events.validate_event(tool, args, TARGET["bounds"])
                with self.assertRaises(error):
                    self.post(tool, args)
        self.q.CGEventSourceCreate.assert_not_called()

    def test_invalid_target_fails_closed(self):
        for override in [
            {"pid": 0}, {"pid": True}, {"pid": 2**31}, {"window_id": -1}, {"window_id": 2**32},
            {"bounds": None}, {"bounds": (0, 1, 3)}, {"bounds": (0, 0, 4, 0)},
            {"bounds": (0, 0, float("nan"), 4)}, {"bounds": (1e308, 0, 1e308, 4)},
        ]:
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.post("press_key", {"key": "tab"}, **override)
        self.q.CGEventSourceCreate.assert_not_called()

    def test_private_source_and_first_check_are_required(self):
        self.check.side_effect = None
        self.check.return_value = False
        with self.assertRaisesRegex(RuntimeError, "validation failed"):
            self.post("click", POINT)
        self.q.CGEventSourceCreate.return_value = None
        with self.assertRaisesRegex(RuntimeError, "private event source"):
            self.post("click", POINT)
        self.q.CGEventPostToPid.assert_not_called()
