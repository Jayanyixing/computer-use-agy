"""One independent window, using AX geometry even while Stage Manager scales it."""

import io
import math
import time
from threading import Event

import Quartz
from PIL import Image

if __package__:
    from . import windows
else:
    import windows


_TIMEOUT = 10.0


def _kit():
    try:
        import ScreenCaptureKit as sc
    except ImportError as exc:
        raise RuntimeError("Install pyobjc-framework-ScreenCaptureKit for window capture.") from exc
    if not hasattr(sc, "SCScreenshotManager"):
        raise RuntimeError("Independent window capture requires macOS 14 or later.")
    return sc


def _request(deadline, method, *args):
    """All callbacks for this capture share one deadline. Never pump UI events."""
    done = Event()
    result = []

    def complete(value, error):
        result.append((value, error))
        done.set()

    if time.monotonic() >= deadline:
        raise TimeoutError("ScreenCaptureKit window capture timed out.")
    method(*args, complete)
    if not done.wait(max(0, deadline - time.monotonic())) or time.monotonic() > deadline:
        raise TimeoutError("ScreenCaptureKit window capture timed out.")
    value, error = result[0]
    if error is not None or value is None:
        code = error.code() if error is not None else "no result"
        raise RuntimeError(f"ScreenCaptureKit failed ({code}). Check Screen Recording permission and window availability.")
    return value


def _window(sc, deadline, pid, wid):
    # Stage Manager may report the actual window off screen. Never select by title.
    content = _request(
        deadline, sc.SCShareableContent.getShareableContentExcludingDesktopWindows_onScreenWindowsOnly_completionHandler_,
        True, False,
    )
    matches = [win for win in content.windows() if win.windowID() == wid]
    if len(matches) == 1:
        win = matches[0]
        owner = win.owningApplication()
        if owner is not None and owner.processID() == pid and win.windowLayer() == 0:
            return win
    raise RuntimeError("No unique matching ScreenCaptureKit window. Refresh list_windows.")


def _pixels(frame, size):
    """Normalize any Quartz byte order and color space without a temporary file."""
    actual = Quartz.CGImageGetWidth(frame), Quartz.CGImageGetHeight(frame)
    if actual != size:
        raise RuntimeError(f"Unexpected window capture size {actual}, expected {size}.")
    width, height = size
    data = bytearray(width * height * 4)
    context = Quartz.CGBitmapContextCreate(
        data, width, height, 8, width * 4,
        Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceSRGB),
        Quartz.kCGImageAlphaPremultipliedLast | Quartz.kCGBitmapByteOrder32Big,
    )
    if context is None:
        raise RuntimeError("Could not allocate a window capture bitmap.")
    Quartz.CGContextDrawImage(context, ((0, 0), size), frame)
    with Image.frombuffer("RGBA", size, data, "raw", "RGBA", 0, 1) as rgba:
        box = rgba.getbbox(alpha_only=True)
        if not box or box[2] - box[0] < width - 4 or box[3] - box[1] < height - 4:
            raise RuntimeError("Window capture is transparent or padded. Cannot map image coordinates.")
        # Quartz already composited the premultiplied channels onto transparent black.
        image = rgba.convert("RGB")
    if all(lo == hi for lo, hi in image.getextrema()):
        raise RuntimeError("Solid window capture. Check Screen Recording permission.")
    return image


def capture(pid: int, window_id: int, bounds: tuple[float, float, float, float],
            max_width: int | None = None) -> tuple[bytes, dict]:
    """Capture native pixels from one SCWindow. Never fall back to display capture."""
    pid = windows._integer(pid, "pid", 0x7FFFFFFF)
    window_id = windows._integer(window_id, "window_id", 0xFFFFFFFF)
    if max_width is not None:
        max_width = windows._integer(max_width, "max_width", windows._MAX_RETURN_SIDE)
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
        raise ValueError("Expected AX window bounds (x, y, width, height).")
    x, y, w, h = map(windows._number, bounds)
    if min(w, h) <= 2:
        raise ValueError("Invalid AX window size.")
    windows._check_size(w, h)
    if not Quartz.CGPreflightScreenCaptureAccess():
        raise PermissionError("Screen Recording permission required for window capture.")

    sc = _kit()
    deadline = time.monotonic() + _TIMEOUT
    win = _window(sc, deadline, pid, window_id)
    original = win.frame(), bool(win.isOnScreen())
    content_filter = sc.SCContentFilter.alloc().initWithDesktopIndependentWindow_(win)
    if content_filter is None:
        raise RuntimeError("Could not isolate the selected window.")
    scale = windows._number(content_filter.pointPixelScale())
    if not 1 <= scale <= 4:
        raise RuntimeError("Invalid ScreenCaptureKit pixel scale.")
    pw, ph = round(w * scale), round(h * scale)
    windows._check_size(pw, ph)
    config = sc.SCStreamConfiguration.alloc().init()
    config.setWidth_(pw)
    config.setHeight_(ph)
    config.setShowsCursor_(False)
    config.setIgnoreShadowsSingleWindow_(True)
    config.setIgnoreGlobalClipSingleWindow_(True)
    config.setCaptureResolution_(sc.SCCaptureResolutionBest)
    config.setScalesToFit_(False)  # Never enlarge a Stage Manager thumbnail.
    config.setShouldBeOpaque_(False)
    # backgroundColor is assign, so a temporary CGColor could dangle in the callback.
    config.setBackgroundColor_(Quartz.CGColorGetConstantColor(Quartz.kCGColorClear))
    if hasattr(config, "setIncludeChildWindows_"):  # macOS 14.2+
        config.setIncludeChildWindows_(False)

    frame = _request(deadline, sc.SCScreenshotManager.captureImageWithFilter_configuration_completionHandler_,
                     content_filter, config)
    current = _window(sc, deadline, pid, window_id)
    if original != (current.frame(), bool(current.isOnScreen())):
        raise RuntimeError("Window changed during capture. Refresh list_windows.")

    with _pixels(frame, (pw, ph)) as image:
        factor = min(1, (max_width or pw) / pw, windows._MAX_RETURN_SIDE / max(pw, ph),
                     math.sqrt(windows._MAX_RETURN_PIXELS / (pw * ph)))
        if factor < 1:
            width = max(1, round(pw * factor))
            height = min(max(1, round(ph * factor)), windows._MAX_RETURN_PIXELS // width)
            image.thumbnail((width, height), Image.Resampling.LANCZOS)
        rw, rh = image.size
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")

    sx, sy = w / rw, h / rh
    meta = {
        "pid": pid, "window_id": window_id, "window_origin": [x, y],
        "onscreen": original[1], "possible_thumbnail": False,
        "pixel_width": pw, "pixel_height": ph, "point_width": w, "point_height": h,
        "scale": pw / w, "scale_y": ph / h,
        "returned_width": rw, "returned_height": rh,
        "coord_scale_from_image": sx, "coord_scale_x": sx, "coord_scale_y": sy,
        "coord_space": f"screen_x = {x} + img_x * {sx}, screen_y = {y} + img_y * {sy}",
        "capture_mode": "background_window", "capture_backend": "screencapturekit",
    }
    name = str(current.title() or "").strip()
    if name:
        meta["window_name"] = name
    return buffer.getvalue(), meta
