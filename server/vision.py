"""Redact window pixels before local text recognition or control numbering."""

import io
import math

from PIL import Image, ImageDraw, ImageFont


def _rect(frame):
    if (isinstance(frame, (list, tuple)) and len(frame) == 4
            and all(type(v) in (int, float) and math.isfinite(v) for v in frame)
            and min(frame[2:]) > 0):
        return frame
    return None


def _project(frame, bounds, size):
    """Inverse of windows.image_point, rounded outwards and clipped to the PNG."""
    x, y, w, h = frame
    ox, oy, width, height = bounds
    pw, ph = size
    left = max(0, math.floor((x - ox) * pw / width))
    top = max(0, math.floor((y - oy) * ph / height))
    right = min(pw, math.ceil((x - ox + w) * pw / width))
    bottom = min(ph, math.ceil((y - oy + h) * ph / height))
    if left < right and top < bottom:
        return left, top, right, bottom
    return None


def _recognize(png, size):
    try:
        import Vision
        from Foundation import NSDictionary
    except ImportError as exc:
        raise RuntimeError("Install pyobjc-framework-Vision for local OCR.") from exc

    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setRecognitionLanguages_(["zh-Hans", "en-US"])
    request.setUsesLanguageCorrection_(False)
    # PyObjC's proxy for a Python dict can throw on missing Vision option keys.
    handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(png, NSDictionary.dictionary())
    ok, error = handler.performRequests_error_([request], None)
    if not ok or error is not None:
        raise RuntimeError("Apple Vision could not recognize this window image.")

    width, height = size
    lines = []
    for observation in request.results() or ():
        candidates = observation.topCandidates_(1)
        if not candidates:
            continue
        best = candidates[0]
        score = float(best.confidence())
        text = " ".join(str(best.string()).split())[:180]
        if not text or not 0.5 <= score <= 1:
            continue
        # Vision uses normalized bottom-left coordinates. Return top-left pixels.
        (x, y), (w, h) = observation.boundingBox()
        if not _rect((x, y, w, h)):
            continue
        left, right = max(0, round(x * width)), min(width, round((x + w) * width))
        top, bottom = max(0, round((1 - y - h) * height)), min(height, round((1 - y) * height))
        if left < right and top < bottom:
            lines.append({"text": text, "confidence": round(score, 3),
                          "box": [left, top, right - left, bottom - top]})
        if len(lines) == 100:
            break
    return lines


def _mark(image, controls, masks):
    if __package__:
        from .accessibility import ACTION_ROLES
    else:
        from accessibility import ACTION_ROLES

    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=13)
    occupied = Image.new("1", image.size)
    for box in masks:
        occupied.paste(1, box)
    marked = []
    for node, (left, top, right, bottom) in controls:
        if node.get("role") not in ACTION_ROLES or not node.get("enabled", True):
            continue
        label = str(node["index"])
        x0, y0, x1, y1 = font.getbbox(label)
        w, h = x1 - x0 + 8, y1 - y0 + 6
        if image.width < w or image.height < h:
            continue
        for x, y in ((left, top), (right - w, top), (left, bottom - h), (right - w, bottom - h)):
            x = min(max(0, x), image.width - w)
            y = min(max(0, y), image.height - h)
            box = (x, y, x + w, y + h)
            if occupied.crop(box).getbbox():
                continue
            occupied.paste(1, (x - 1, y - 1, x + w + 1, y + h + 1))
            draw.rounded_rectangle((x, y, x + w - 1, y + h - 1), 4, "#142746", "#ffca45")
            draw.text((x + 4 - x0, y + 3 - y0), label, fill="white", font=font)
            marked.append(node["index"])
            break
        if len(marked) == 100:
            break
    return marked


def _png(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def process(png: bytes, meta: dict, nodes: list[dict], *, marks: bool = False,
            ocr: bool = False) -> tuple[bytes, dict]:
    """Process a capture_window PNG and the public AX nodes for the same window."""
    bounds = _rect((*meta["window_origin"], meta["point_width"], meta["point_height"]))
    size = meta["returned_width"], meta["returned_height"]
    with Image.open(io.BytesIO(png), formats=("PNG",)) as source:
        if not bounds or source.size != size:
            raise ValueError("Invalid or mismatched window screenshot metadata.")
        masks, controls = [], []
        for node in nodes:
            secure = node.get("secure") or node.get("role") == "AXSecureTextField"
            frame = _rect(node.get("frame"))
            if secure and not frame:
                raise PermissionError("Secure control has no valid frame. Screenshot withheld.")
            box = _project(frame, bounds, size) if frame else None
            if not box:
                continue
            if secure:
                # Include the support of the Lanczos filter used during capture.
                left, top, right, bottom = box
                masks.append((max(left - 3, 0), max(top - 3, 0),
                              min(right + 3, size[0]), min(bottom + 3, size[1])))
            elif marks:
                controls.append((node, box))
        info = {"redacted": len(masks)}
        if masks or marks:
            image = source.convert("RGB")
            image.info.clear()
            for box in masks:
                image.paste("black", box)
            if masks:
                png = _png(image)
        if ocr:
            info["ocr"] = _recognize(png, size)
        if marks:
            info["marks"] = _mark(image, controls, masks)
            if info["marks"]:
                png = _png(image)
        return png, info
