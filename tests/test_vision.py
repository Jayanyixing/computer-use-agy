"""Synthetic window images only. Never capture the screen or call native OCR."""

import io
import math
import sys
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageChops

from server import vision

META = {"window_origin": [-40, 25], "point_width": 200, "point_height": 60,
        "returned_width": 100, "returned_height": 120}


def node(index, frame, role="AXButton", **fields):
    return {"index": index, "role": role, "frame": frame, **fields}


def observation(text, score=0.99, box=((0.2, 0.1), (0.4, 0.25))):
    item, best = Mock(), Mock()
    item.topCandidates_.return_value = [best]
    item.boundingBox.return_value = box
    best.string.return_value = text
    best.confidence.return_value = score
    return item


class VisionTests(unittest.TestCase):
    def setUp(self):
        buf = io.BytesIO()
        Image.new("RGB", (100, 120), "white").save(buf, "PNG")
        self.png = buf.getvalue()
        native = Mock()
        self.enterContext(patch.dict(sys.modules, {
            "Vision": native, "Foundation": Mock(),
            "server.accessibility": Mock(ACTION_ROLES={"AXButton"}),
        }))
        self.request = native.VNRecognizeTextRequest.alloc.return_value.init.return_value
        self.handler = native.VNImageRequestHandler.alloc.return_value.initWithData_options_
        self.perform = self.handler.return_value.performRequests_error_
        self.perform.return_value = True, None

    def test_default_masks_outward_with_independent_scales_and_clips(self):
        nodes = [
            node(0, (-19.5, 35.1, 19.7, 5.1), secure=True, enabled=False),
            node(1, (150, 80, 20, 30), "AXSecureTextField"),
            node(2, (180, 0, 20, 10), secure=True),
        ]
        png, info = vision.process(self.png, META, nodes)
        self.assertEqual(info, {"redacted": 2})
        with Image.open(io.BytesIO(png)) as image:
            self.assertIsNone(image.crop((10, 20, 21, 31)).getbbox())
            self.assertIsNone(image.crop((95, 110, 100, 120)).getbbox())
            self.assertEqual(image.getpixel((50, 50)), (255, 255, 255))
        self.handler.assert_not_called()

    def test_invalid_secure_frame_or_stale_capture_never_reaches_ocr(self):
        for frame in (None, [], [0, 0, 2], [0, 0, -1, 1], [0, 0, 1, 0],
                      [math.nan, 0, 2, 1], [0, math.inf, 1, 1], [True, 0, 1, 1]):
            with self.subTest(frame=frame), self.assertRaises(PermissionError):
                vision.process(self.png, META, [node(0, frame, secure=True)], ocr=True)
        with self.assertRaises(ValueError):
            vision.process(self.png, dict(META, returned_height=60), [], ocr=True)
        self.handler.assert_not_called()

    def test_ocr_sees_redaction_before_marks_and_marks_avoid_each_other(self):
        self.request.results.return_value = [observation("设置 Settings")]
        nodes = [
            node(0, (-40, 25, 180, 40)), node(7, (-40, 25, 180, 40)),
            node(8, (-40, 25, 50, 15), secure=True),
            node(9, (70, 25, 20, 30), "AXStaticText"),
            node(10, (70, 25, 20, 30), enabled=False),
            node(11, None), node(12, (200, 80, 20, 20)),
        ]
        png, info = vision.process(self.png, META, nodes, ocr=True, marks=True)
        self.assertEqual(info["marks"], [0, 7])
        self.assertEqual(info["ocr"], [{"text": "设置 Settings", "confidence": 0.99,
                                        "box": [20, 78, 40, 30]}])
        self.request.setRecognitionLanguages_.assert_called_once_with(["zh-Hans", "en-US"])
        with Image.open(io.BytesIO(self.handler.call_args.args[0])) as before, \
                Image.open(io.BytesIO(png)) as after:
            for image in (before, after):
                self.assertIsNone(image.crop((0, 0, 28, 33)).getbbox())
            self.assertEqual(before.crop((30, 0, 100, 120)).getextrema(), ((255, 255),) * 3)
            diff = ImageChops.difference(before, after)
            self.assertIsNotNone(diff.crop((60, 0, 90, 20)).getbbox())
            self.assertIsNotNone(diff.crop((0, 55, 30, 80)).getbbox())

    def test_ocr_clips_filters_and_bounds_output(self):
        absent = Mock()
        absent.topCandidates_.return_value = []
        self.request.results.return_value = [
            absent, observation("low", 0.1), observation("   "), observation("nan", math.nan),
            observation("outside", box=((1.1, 0), (0.2, 0.2))),
            observation(" 中  文 ", 0.5, box=((-0.1, 0.8), (0.4, 0.3))),
        ] + [observation("a" * 500)] * 150
        png, info = vision.process(self.png, META, [], ocr=True)
        self.assertEqual(png, self.png)
        self.assertEqual(len(info["ocr"]), 100)
        self.assertEqual(info["ocr"][0], {"text": "中 文", "confidence": 0.5, "box": [0, 0, 30, 24]})
        self.assertEqual(len(info["ocr"][1]["text"]), 180)

    def test_noop_without_vision_and_explicit_ocr_failure(self):
        with patch.dict(sys.modules, {"Vision": None}):
            self.assertEqual(vision.process(self.png, META, []), (self.png, {"redacted": 0}))
            with self.assertRaisesRegex(RuntimeError, "pyobjc-framework-Vision"):
                vision.process(self.png, META, [], ocr=True)
        self.perform.return_value = False, None
        with self.assertRaisesRegex(RuntimeError, "Apple Vision"):
            vision.process(self.png, META, [], ocr=True)
