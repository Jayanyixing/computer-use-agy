"""Exercise the window backend with synthetic Quartz records and PNGs only."""

import io
import math
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from server import windows


def record(window_id=23, pid=42, x=-420.5, y=30, w=401, h=301, **attrs):
    return {
        "kCGWindowOwnerPID": pid, "kCGWindowNumber": window_id, "kCGWindowLayer": 0,
        "kCGWindowAlpha": 1.0, "kCGWindowIsOnscreen": True,
        "kCGWindowName": " Title ",
        "kCGWindowBounds": {"X": x, "Y": y, "Width": w, "Height": h},
        **attrs,
    }


class WindowTests(unittest.TestCase):
    def setUp(self):
        # Mock the entire native module. A display or cursor call must never
        # reach the window server even if the implementation regresses.
        self.cg = self.enterContext(patch.object(windows, "Quartz", spec_set=[
            "kCGWindowListOptionAll", "kCGWindowListExcludeDesktopElements",
            "kCGNullWindowID", "CGWindowListCopyWindowInfo",
        ]))
        self.cg.kCGWindowListOptionAll = self.cg.kCGNullWindowID = 0
        self.cg.kCGWindowListExcludeDesktopElements = 16
        self.query = self.cg.CGWindowListCopyWindowInfo
        self.query.return_value = [record()]
        self.run = self.enterContext(patch.object(windows.subprocess, "run"))
        self.run.side_effect = self.capture
        self.size = (802, 602)
        self.paths = []

    def capture(self, cmd, **kwargs):
        path = Path(cmd[-1])
        self.paths.append(path)
        self.assertEqual(path.parent.stat().st_mode & 0o077, 0)
        with Image.new("RGBA", self.size, "white") as image:
            image.paste("blue", (0, 0, 60, 60))
            image.save(path, format="PNG")
        return subprocess.CompletedProcess(cmd, 0)

    def tearDown(self):
        for path in self.paths:
            self.assertFalse(path.exists())
            self.assertFalse(path.parent.exists())

    def test_preserve_order_filter_and_explicit_selection(self):
        self.query.return_value = [
            record(9, kCGWindowName=None, kCGWindowIsOnscreen=False),
            record(7, pid=43), record(3, kCGWindowLayer=1),
            record(5, kCGWindowAlpha=0), record(8, kCGWindowAlpha=math.nan),
            record(0), record(-1), record(6, h=0), record(1, w=2),
            record(11, x=math.inf), record(12, w=math.nan), record(20, kCGWindowBounds={}),
            record(),
        ]
        items = windows.list_windows(42)
        self.assertEqual([w["id"] for w in items], [9, 23])
        self.assertEqual(items[0]["name"], "")
        self.assertFalse(items[0]["onscreen"])
        self.assertEqual(windows.select_window(42, 23)["name"], "Title")
        with self.assertRaisesRegex(RuntimeError, "list_windows"):
            windows.capture_window(42)
        with self.assertRaisesRegex(RuntimeError, "list_windows"):
            windows.capture_window(42, 7)
        self.run.assert_not_called()

    def test_no_windows_or_server_unavailable(self):
        self.query.return_value = []
        self.assertEqual(windows.list_windows(42), [])
        with self.assertRaisesRegex(RuntimeError, "list_windows"):
            windows.capture_window(42)
        self.query.return_value = None
        with self.assertRaises(RuntimeError):
            windows.capture_window(42)
        self.run.assert_not_called()

    def test_only_the_selected_window_with_independent_coordinate_scales(self):
        self.query.return_value = [record(8), record()]
        png, meta = windows.capture_window(42, 23, max_width=200)
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(self.run.call_args.args[0][:-1], [
            "/usr/sbin/screencapture", "-x", "-a", "-o", "-l", "23", "-t", "png",
        ])
        self.assertEqual(self.query.call_count, 2)
        with Image.open(io.BytesIO(png)) as image:
            self.assertEqual((image.format, image.mode, image.size), ("PNG", "RGB", (200, 150)))
            self.assertEqual(image.getpixel((0, 0)), (0, 0, 255))
        self.assertEqual((meta["pixel_width"], meta["pixel_height"]), self.size)
        self.assertEqual((meta["point_width"], meta["point_height"]), (401, 301))
        self.assertEqual((meta["returned_width"], meta["returned_height"]), (200, 150))
        self.assertEqual(meta["capture_mode"], "background_window")
        self.assertEqual(meta["capture_backend"], "screencapture")
        self.assertEqual(meta["window_name"], "Title")
        self.assertEqual(meta["window_id"], 23)
        self.assertEqual(meta["window_origin"], [-420.5, 30])
        self.assertEqual(meta["scale"], 2)
        self.assertAlmostEqual(meta["coord_scale_from_image"], 401 / 200)
        self.assertNotEqual(meta["coord_scale_x"], meta["coord_scale_y"])
        self.assertEqual(windows.image_point(meta, 0, 0), (-420.5, 30.0))
        self.assertEqual(windows.image_point(meta, 100, 75), (-220.0, 180.5))
        self.assertNotIn("warning", meta)

    def test_thumbnail_never_activates_and_does_not_upscale(self):
        self.query.return_value = [record(w=140, h=169)]
        self.size = (140, 169)
        _, meta = windows.capture_window(42, max_width=600)
        self.assertEqual(meta["returned_width"], 140)
        self.assertTrue(meta["possible_thumbnail"])
        self.assertIn("thumbnail", meta["warning"])
        self.assertEqual(self.run.call_count, 1)

    def test_defaults_to_points_and_rejects_invalid_coordinates(self):
        _, meta = windows.capture_window(42)
        self.assertEqual((meta["returned_width"], meta["returned_height"]), (401, 301))
        for point in [(-1, 20), (401, 0), (0, 301), (0, -1), (math.inf, 0),
                      (1, math.nan), (True, 2), (3, "2")]:
            with self.subTest(point=point), self.assertRaises(ValueError):
                windows.image_point(meta, *point)
        for bad in [{"returned_width": 0}, {"point_height": math.nan},
                    {"window_origin": [0, math.inf]}, {"window_origin": []}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                windows.image_point({**meta, **bad}, 0, 0)

    def test_invalid_arguments_cannot_start_capture(self):
        for arg in ["pid", "window_id", "max_width"]:
            for value in [0, -1, 1.5, True, "12", 2**64]:
                with self.subTest(arg=arg, value=value), self.assertRaises(ValueError):
                    windows.capture_window(**{"pid": 42, arg: value})
        self.run.assert_not_called()

    def test_stale_target_is_discarded_before_opening_pixels(self):
        for after in [[], [record(pid=99)], [record(7)], [record(x=0)], [record(h=302)]]:
            self.query.side_effect = [[record()], after]
            with self.subTest(after=after), patch.object(Image, "open") as decode:
                with self.assertRaisesRegex(RuntimeError, "list_windows"):
                    windows.capture_window(42)
                decode.assert_not_called()

    def test_capture_errors_do_not_fall_back(self):
        for failure in [subprocess.TimeoutExpired("cmd", 15), OSError("failure"), 1, 0]:
            def fail(cmd, failure=failure, **kwargs):
                path = Path(cmd[-1])
                self.paths.append(path)
                path.write_bytes(b"invalid")
                if isinstance(failure, Exception):
                    raise failure
                return subprocess.CompletedProcess(cmd, failure)

            self.run.reset_mock()
            self.run.side_effect = fail
            with self.subTest(failure=failure), self.assertRaisesRegex(RuntimeError, "capture"):
                windows.capture_window(42)
            self.assertEqual(self.run.call_count, 1)

    def test_reject_oversized_window_file_and_pixels(self):
        self.query.return_value = [record(w=10000, h=9000)]
        with self.assertRaisesRegex(RuntimeError, "too large"):
            windows.capture_window(42)
        self.run.assert_not_called()
        self.query.return_value = [record()]
        with patch.object(windows, "_MAX_FILE_BYTES", 20), patch.object(Image, "open") as decode:
            with self.assertRaisesRegex(RuntimeError, "too large"):
                windows.capture_window(42)
            decode.assert_not_called()
        with patch.object(windows, "_MAX_SOURCE_PIXELS", 200000), self.assertRaisesRegex(RuntimeError, "too large"):
            windows.capture_window(42)

    def test_rounding_cannot_exceed_return_budget(self):
        self.size = (100, 100)
        with patch.object(windows, "_MAX_RETURN_PIXELS", 35):
            _, meta = windows.capture_window(42)
        self.assertLessEqual(meta["returned_width"] * meta["returned_height"], 35)

    def test_fully_transparent_capture_is_an_error(self):
        for mode in ["RGBA", "LA"]:
            def transparent(cmd, mode=mode, **kwargs):
                path = Path(cmd[-1])
                self.paths.append(path)
                with Image.new(mode, (100, 100)) as image:
                    image.save(path, format="PNG")
                return subprocess.CompletedProcess(cmd, 0)

            self.run.side_effect = transparent
            with self.subTest(mode=mode), self.assertRaisesRegex(RuntimeError, "transparent"):
                windows.capture_window(42)

    def test_clear_hidden_color_and_surface_blank_warning(self):
        def blank(cmd, **kwargs):
            path = Path(cmd[-1])
            self.paths.append(path)
            with Image.new("RGBA", (100, 100), "black") as image:
                image.putpixel((10, 10), (255, 0, 0, 0))
                image.save(path, format="PNG")
            return subprocess.CompletedProcess(cmd, 0)

        self.run.side_effect = blank
        png, meta = windows.capture_window(42)
        self.assertIn("Screen Recording", meta["warning"])
        with Image.open(io.BytesIO(png)) as image:
            self.assertEqual(image.getpixel((10, 10)), (0, 0, 0))
