"""Read-only, process-scoped window discovery and single-window capture."""

import io
import math
import subprocess
import tempfile
from pathlib import Path

import Quartz
from PIL import Image

# Check the file and PNG header before decoding a potentially large Retina image.
_MAX_FILE_BYTES = 128 * 1024 * 1024
_MAX_SOURCE_SIDE = 16384
_MAX_SOURCE_PIXELS = 24 * 1024 * 1024
_MAX_RETURN_SIDE = 8192
_MAX_RETURN_PIXELS = 8 * 1024 * 1024


def _integer(value, name, maximum):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise ValueError(f"{name} must be an integer from 1 to {maximum}")
    return int(value)


def _number(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise TypeError("expected a finite number")
    try:
        if math.isfinite(value):
            return float(value)
    except OverflowError:
        pass
    raise ValueError("expected a finite number")


def list_windows(pid: int) -> list[dict]:
    """Return normal windows in Window Server order, including offscreen windows."""
    pid = _integer(pid, "pid", 0x7FFFFFFF)
    records = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionAll | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    )
    if records is None:
        raise RuntimeError("Window Server unavailable. Check the macOS login session.")

    result = []
    for info in records:
        try:
            if info.get("kCGWindowOwnerPID") != pid or info.get("kCGWindowLayer") != 0:
                continue
            if not 0 < _number(info.get("kCGWindowAlpha", 1)) <= 1:
                continue
            wid = _integer(info.get("kCGWindowNumber"), "window_id", 0xFFFFFFFF)
            bounds = info.get("kCGWindowBounds")
            x, y, w, h = (_number(bounds.get(k)) for k in ("X", "Y", "Width", "Height"))
            if w <= 2 or h <= 2:
                continue
        except (AttributeError, ValueError, TypeError):
            continue  # An incomplete Window Server record is not a target.
        result.append({
            "id": wid, "name": str(info.get("kCGWindowName") or "").strip(),
            "onscreen": bool(info.get("kCGWindowIsOnscreen")),
            "x": x, "y": y, "w": w, "h": h,
            "possible_thumbnail": w < 260 or h < 220,
        })
    return result


def select_window(pid: int, window_id: int | None = None) -> dict:
    """Never infer intent from window size, title, or which Space is current."""
    if window_id is not None:
        window_id = _integer(window_id, "window_id", 0xFFFFFFFF)
    candidates = list_windows(pid)
    if window_id is not None:
        candidates = [w for w in candidates if w["id"] == window_id]
    if len(candidates) != 1:
        reason = "Multiple windows" if candidates else "No matching window"
        raise RuntimeError(
            f"{reason} for pid {pid}. Use list_windows and pass a current window_id."
        )
    return candidates[0]


def _check_size(w, h):
    if max(w, h) > _MAX_SOURCE_SIDE or w * h > _MAX_SOURCE_PIXELS:
        raise RuntimeError("Window too large for capture. Resize it and retry.")


def _read_window(pid, window):
    wid = window["id"]
    _check_size(window["w"], window["h"])
    try:
        with tempfile.TemporaryDirectory(prefix="cua-sc-") as directory:
            path = Path(directory) / "window.png"
            # No shadow (-o), attached windows (-a), interactive or display mode.
            result = subprocess.run(
                ["/usr/sbin/screencapture", "-x", "-a", "-o", "-l", str(wid),
                 "-t", "png", str(path)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                timeout=15,
            )
            size = path.stat().st_size if path.is_file() else 0
            if result.returncode or not size:
                raise RuntimeError(
                    f"Window capture failed for window_id {wid}. Check Screen Recording "
                    "permission and use list_windows to confirm the window is available."
                )
            # Discard stale results before reading any pixels, including recycled IDs.
            current = select_window(pid, wid)
            if any(current[k] != window[k] for k in ("x", "y", "w", "h", "onscreen")):
                raise RuntimeError("Window changed during capture. Refresh list_windows and retry.")
            if size > _MAX_FILE_BYTES:
                raise RuntimeError("Window capture file too large. Resize the window and retry.")
            with Image.open(path, formats=("PNG",)) as source:
                _check_size(*source.size)
                if source.has_transparency_data:
                    rgba = source if source.mode == "RGBA" else source.convert("RGBA")
                    if not rgba.getbbox(alpha_only=True):
                        raise RuntimeError(
                            "Window capture is transparent. Check Screen Recording permission."
                        )
                    # Do not expose RGB bytes hidden in transparent pixels.
                    image = Image.new("RGB", source.size)
                    image.paste(rgba, mask=rgba)
                    return image
                image = source.convert("RGB")
                image.info.clear()
                return image
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Window capture timed out. Refresh list_windows and retry.") from exc
    except (OSError, Image.DecompressionBombError, ValueError) as exc:
        raise RuntimeError("Window capture failed to create or decode a valid PNG.") from exc


def capture_window(pid: int, window_id: int | None = None,
                   max_width: int | None = None) -> tuple[bytes, dict]:
    """Capture only this window. No activation, input events or display fallback."""
    if max_width is not None:
        max_width = _integer(max_width, "max_width", _MAX_RETURN_SIDE)
    window = select_window(pid, window_id)
    w, h = window["w"], window["h"]
    with _read_window(pid, window) as image:
        pw, ph = image.size
        target = max_width or round(w)
        factor = min(1, target / pw, _MAX_RETURN_SIDE / max(pw, ph),
                     math.sqrt(_MAX_RETURN_PIXELS / (pw * ph)))
        if factor < 1:
            # Rounding both dimensions upwards can cross the pixel budget.
            width = max(1, round(pw * factor))
            height = min(max(1, round(ph * factor)), _MAX_RETURN_PIXELS // width)
            image.thumbnail((width, height), Image.Resampling.LANCZOS)
        rw, rh = image.size
        lo, hi = image.convert("L").getextrema()
        buf = io.BytesIO()
        image.save(buf, format="PNG")

    sx, sy = w / rw, h / rh
    x, y = window["x"], window["y"]
    meta = {
        "pid": pid, "window_id": window["id"], "window_origin": [x, y],
        "onscreen": window["onscreen"], "possible_thumbnail": window["possible_thumbnail"],
        "pixel_width": pw, "pixel_height": ph, "point_width": w, "point_height": h,
        "scale": pw / w, "scale_y": ph / h,
        "returned_width": rw, "returned_height": rh,
        "coord_scale_from_image": sx, "coord_scale_x": sx, "coord_scale_y": sy,
        "coord_space": f"screen_x = {x} + img_x * {sx}, screen_y = {y} + img_y * {sy}",
        "capture_mode": "background_window", "capture_backend": "screencapture",
    }
    if window["name"]:
        meta["window_name"] = window["name"]
    warnings = []
    if window["possible_thumbnail"]:
        warnings.append("Small window, possibly a Stage Manager thumbnail. Verify before acting.")
    if lo == hi or hi < 20:
        warnings.append("Solid or dark capture. Check Screen Recording permission.")
    if warnings:
        meta["warning"] = " ".join(warnings)
    return buf.getvalue(), meta


def image_point(meta: dict, x: float, y: float) -> tuple[float, float]:
    """Convert a point inside the returned image to global screen points."""
    try:
        ox, oy = meta["window_origin"]
        ox, oy = _number(ox), _number(oy)
        w, h = _number(meta["point_width"]), _number(meta["point_height"])
        rw = _integer(meta["returned_width"], "returned_width", _MAX_RETURN_SIDE)
        rh = _integer(meta["returned_height"], "returned_height", _MAX_RETURN_SIDE)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Invalid window screenshot metadata") from exc
    if w <= 0 or h <= 0:
        raise ValueError("Invalid window dimensions")
    try:
        x, y = _number(x), _number(y)
    except TypeError as exc:
        raise ValueError("Invalid image coordinate type.") from exc
    if not (0 <= x < rw and 0 <= y < rh):
        raise ValueError(f"Image point outside the {rw} x {rh} screenshot")
    return _number(ox + x * (w / rw)), _number(oy + y * (h / rh))
