"""Only synthetic windows and in-memory test patterns. No screen access."""

import io
import math
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import Quartz
from PIL import Image

from server import screenkit, windows

BOUNDS = (-350.5, 71, 656, 422)
NATIVE = (1312, 844)


def window(wid=23, pid=42, frame=((9, 27), (102, 117)), layer=0):
    owner = None if pid is None else SimpleNamespace(processID=lambda: pid)
    return SimpleNamespace(windowID=lambda: wid, owningApplication=lambda: owner,
                           windowLayer=lambda: layer, isOnScreen=lambda: False,
                           frame=lambda: frame, title=lambda: " Test ")


def synthetic(size=NATIVE, fill="white", pattern=True):
    with Image.new("RGBA", size, fill) as image:
        if pattern:
            image.paste("red", (0, 0, 32, 16))
            image.putpixel((0, 0), (0, 255, 0, 0))
        buf = io.BytesIO()
        image.save(buf, format="PNG")
    source = Quartz.CGImageSourceCreateWithData(buf.getvalue(), None)
    return Quartz.CGImageSourceCreateImageAtIndex(source, 0, None)


class ScreenKitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.frame = synthetic()

    def setUp(self):
        self.allowed = self.enterContext(patch.object(Quartz, "CGPreflightScreenCaptureAccess", return_value=True))
        self.win = window()
        self.items = [window(7), self.win]
        self.listing = Mock(side_effect=lambda exclude, visible, done:
                            done(SimpleNamespace(windows=lambda: self.items), None))
        self.shot = Mock(side_effect=lambda filt, cfg, done: done(self.frame, None))
        self.filt = Mock(spec_set=["pointPixelScale"])
        self.filt.pointPixelScale.return_value = 2
        self.init = Mock(return_value=self.filt)
        self.config = Mock(spec_set=[
            "setWidth_", "setHeight_", "setShowsCursor_", "setIgnoreShadowsSingleWindow_",
            "setIgnoreGlobalClipSingleWindow_", "setScalesToFit_", "setShouldBeOpaque_",
            "setCaptureResolution_", "setBackgroundColor_", "setIncludeChildWindows_",
        ])
        self.sc = SimpleNamespace(
            SCShareableContent=SimpleNamespace(
                getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_=self.listing),
            SCContentFilter=SimpleNamespace(alloc=lambda: SimpleNamespace(initWithDesktopIndependentWindow_=self.init)),
            SCStreamConfiguration=SimpleNamespace(alloc=lambda: SimpleNamespace(init=lambda: self.config)),
            SCScreenshotManager=SimpleNamespace(captureImageWithFilter_configuration_completionHandler_=self.shot),
            SCCaptureResolutionBest=1,
        )
        self.enterContext(patch.dict(sys.modules, {"ScreenCaptureKit": self.sc}))
        self.enterContext(patch.object(windows, "capture_window", side_effect=AssertionError("fallback")))

    def test_independent_window_in_native_pixels_with_ax_mapping(self):
        png, meta = screenkit.capture(42, 23, BOUNDS)
        self.assertEqual([call.args[:2] for call in self.listing.call_args_list], [(True, False)] * 2)
        self.init.assert_called_once_with(self.win)
        self.shot.assert_called_once()
        self.assertEqual(self.shot.call_args.args[:2], (self.filt, self.config))
        self.config.setWidth_.assert_called_once_with(1312)
        self.config.setHeight_.assert_called_once_with(844)
        self.config.setShowsCursor_.assert_called_once_with(False)
        self.config.setIncludeChildWindows_.assert_called_once_with(False)
        self.config.setIgnoreShadowsSingleWindow_.assert_called_once_with(True)
        self.config.setIgnoreGlobalClipSingleWindow_.assert_called_once_with(True)
        self.config.setScalesToFit_.assert_called_once_with(False)
        self.config.setCaptureResolution_.assert_called_once_with(1)
        self.assertEqual(Quartz.CGColorGetAlpha(self.config.setBackgroundColor_.call_args.args[0]), 0)
        with Image.open(io.BytesIO(png)) as image:
            self.assertEqual((image.format, image.mode, image.size), ("PNG", "RGB", NATIVE))
            self.assertEqual(image.getpixel((0, 0)), (0, 0, 0))
            self.assertEqual(image.getpixel((3, 5)), (255, 0, 0))
            self.assertEqual(image.getpixel((3, 843)), (255, 255, 255))
        self.assertEqual((meta["pid"], meta["window_id"], meta["window_name"]), (42, 23, "Test"))
        self.assertEqual(meta["capture_backend"], "screencapturekit")
        self.assertEqual(meta["capture_mode"], "background_window")
        self.assertFalse(meta["onscreen"])
        self.assertFalse(meta["possible_thumbnail"])
        self.assertEqual((meta["pixel_width"], meta["pixel_height"]), NATIVE)
        self.assertEqual((meta["scale"], meta["scale_y"]), (2, 2))
        self.assertEqual((meta["point_width"], meta["point_height"]), BOUNDS[2:])
        self.assertEqual((meta["coord_scale_x"], meta["coord_scale_y"]), (.5, .5))
        self.assertEqual(windows.image_point(meta, 656, 422), (-22.5, 282))

    def test_resize_independent_scales_and_pixel_budget(self):
        del self.config.setIncludeChildWindows_  # macOS 14.0
        png, meta = screenkit.capture(42, 23, BOUNDS, max_width=199)
        with Image.open(io.BytesIO(png)) as image:
            self.assertEqual(image.size, (199, 128))
        self.assertEqual((meta["returned_width"], meta["returned_height"]), (199, 128))
        self.assertEqual(meta["coord_scale_from_image"], 656 / 199)
        self.assertEqual(meta["coord_scale_x"], 656 / 199)
        self.assertEqual(meta["coord_scale_y"], 422 / 128)
        self.assertEqual(windows.image_point(meta, 99.5, 64), (-22.5, 282))
        with patch.object(windows, "_MAX_RETURN_PIXELS", 1100):
            _, small = screenkit.capture(42, 23, BOUNDS)
        self.assertLessEqual(small["returned_width"] * small["returned_height"], 1100)

    def test_missing_permissions_or_framework_no_capture(self):
        self.allowed.return_value = False
        with self.assertRaises(PermissionError):
            screenkit.capture(42, 23, BOUNDS)
        self.allowed.return_value = True
        for module in (None, SimpleNamespace()):
            with patch.dict(sys.modules, {"ScreenCaptureKit": module}), self.assertRaises(RuntimeError):
                screenkit.capture(42, 23, BOUNDS)
        self.listing.assert_not_called()
        self.shot.assert_not_called()

    def test_bad_arguments_or_scales_fail_before_capture(self):
        for args in ((True, 23, BOUNDS), (42, 0, BOUNDS), (42, 23, BOUNDS, False),
                     (42, 23, (0, 0, 10)), (42, 23, (0, 0, -10, 50)), (42, 23, (math.inf, 0, 4, 4))):
            with self.subTest(args=args), self.assertRaises(ValueError):
                screenkit.capture(*args)
        self.listing.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "too large"):
            screenkit.capture(42, 23, (0, 0, 4000, 3000))
        for value in (0, 50, math.nan):
            self.filt.pointPixelScale.return_value = value
            with self.subTest(value=value), self.assertRaises((ValueError, RuntimeError)):
                screenkit.capture(42, 23, BOUNDS)
        self.shot.assert_not_called()

    def test_identity_layer_and_uniqueness_required(self):
        for items in ([], [window(9)], [window(pid=91)], [window(pid=None)], [window(layer=2)],
                      [window(), window(pid=83)]):
            self.items = items
            with self.subTest(items=items), self.assertRaisesRegex(RuntimeError, "list_windows"):
                screenkit.capture(42, 23, BOUNDS)
        self.init.assert_not_called()
        self.shot.assert_not_called()

    def test_recycled_or_changed_window_discarded_before_decoding(self):
        for after in ([], [window(pid=3)], [window(frame=((32, 9), (102, 117)))]):
            sequence = iter([SimpleNamespace(windows=lambda: [self.win]), SimpleNamespace(windows=lambda after=after: after)])
            self.listing.side_effect = lambda _a, _b, done, seq=sequence: done(next(seq), None)
            with patch.object(screenkit, "_pixels") as read, self.assertRaisesRegex(RuntimeError, "list_windows"):
                screenkit.capture(42, 23, BOUNDS)
            read.assert_not_called()

    def test_invalid_or_padded_frames_rejected(self):
        for frame in (synthetic((102, 117)), synthetic(fill="black", pattern=False),
                      synthetic(fill=(0, 0, 0, 0)), synthetic(fill=(0, 0, 0, 0), pattern=False)):
            self.frame = frame
            with self.assertRaisesRegex(RuntimeError, "capture"):
                screenkit.capture(42, 23, BOUNDS)

    def test_no_result_error_even_with_frame_and_timeout(self):
        for frame, error in ((None, None), (self.frame, SimpleNamespace(code=lambda: -3801))):
            self.shot.side_effect = lambda _a, _b, done, f=frame, err=error: done(f, err)
            with self.assertRaisesRegex(RuntimeError, "ScreenCaptureKit failed"):
                screenkit.capture(42, 23, BOUNDS)
        self.shot.side_effect = lambda *_: None
        with patch.object(screenkit, "_TIMEOUT", .01), self.assertRaises(TimeoutError):
            screenkit.capture(42, 23, BOUNDS)
        self.assertEqual(self.shot.call_count, 3)
