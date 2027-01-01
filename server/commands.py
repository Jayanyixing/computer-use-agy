"""The CLI and the optional stdio adapter share one validated command vocabulary."""

import json
import math


def parse_json(raw):
    """Reject ambiguous command objects before applying defaults or dispatching."""
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("Repeated JSON property. Supply each field only once.")
            obj[key] = value
        return obj

    def finite(token):
        number = float(token)
        if not math.isfinite(number):
            raise ValueError("Non-finite JSON number.")
        return number

    value = json.loads(raw, object_pairs_hook=unique, parse_constant=finite, parse_float=finite)
    # Escaped lone surrogates pass the JSON decoder but cannot cross UTF-8 stdio.
    json.dumps(value, ensure_ascii=False).encode("utf-8")
    return value


def string(description="", *, choices=None, allow_empty=False, limit=1024):
    result = {"type": "string", "minLength": 0 if allow_empty else 1, "maxLength": limit}
    if description:
        result["description"] = description
    if choices:
        result["enum"] = list(choices)
    return result


def integer(low, high, description=""):
    spec = {"type": "integer", "minimum": low, "maximum": high}
    if description:
        spec["description"] = description
    return spec


def flag(description=""):
    return {"type": "boolean", "description": description}


def command(description, properties, required=()):
    schema = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    return {"description": description, "inputSchema": schema}


APP = {"app": string("Exact running name, bundle ID or PID string.")}
TARGET = {**APP, "window_id": integer(1, 2**32 - 1, "An ID from list_windows belonging to this app.")}
SCAN = {
    "max_nodes": integer(1, 2000, "Default 400."),
    "max_depth": integer(1, 60, "Default 35."),
}
MATCH = {
    "identifier": string("Exact AXIdentifier."),
    "label": string("AX title/description or unlabelled text."),
    "role": string("AX role, e.g. button or AXButton."),
    "value": string("Case-sensitive AXValue.", allow_empty=True, limit=32000),
    "exact": flag("Exact labels and values by default. Pass false for substring search."),
}
NODE = {
    **MATCH, **SCAN, "ref": string("Short-lived element ref from observe."),
    "match_index": integer(0, 1999, "Explicit zero-based disambiguation of a live selector."),
    "index": integer(0, 1999, "Legacy MCP index from the most recent explicit observation. Prefer ref."),
}
POINT = {"x": {"type": "number"}, "y": {"type": "number"}}
IMAGE = {"image_ref": string("Pass the image_ref for coordinates in returned image pixels. Otherwise use screen points.")}
DRY = {"dry_run": flag("Validate the current target and return a plan without dispatching input.")}
MODE = {"mode": string("Explicit targeted events go to the specified PID only. No global input.",
                       choices=["background", "targeted"])}
WIDTH = {"max_width": integer(1, 8192)}
SHOT = {**WIDTH, "ocr": flag("Recognize text locally with Apple Vision."), "marks": flag("Number visible controls on the screenshot.")}
TEXT = {"text": string("Text to write. Never provide credentials.", limit=32000, allow_empty=True)}
EVENT = {**TARGET, **DRY, **MODE}
MODIFIERS = {"modifiers": {"type": "array", "items": string(), "maxItems": 5}}
READ = {**TARGET, **SCAN, "include_menu": flag("Include the app's menu tree for inspection only.")}
RESTORE = {"restore_focus": flag("Legacy option. Background operations never switch back to an app.")}
AUTO = {"auto_focus": flag("Legacy false only. Automatic activation is disabled.")}
MATCH_KEYS = ("identifier", "label", "role", "value")
MUTATIONS = {"select_text", "click", "drag", "scroll", "type_text", "press_key", "move_mouse", "set_value", "action"}
BATCH_NAMES = sorted(MUTATIONS | {"wait", "wait_for", "ax_snapshot"})
STEP = command("", {
    "tool": string(choices=BATCH_NAMES), "args": {"type": "object"}
}, ("tool",))["inputSchema"]


SPECS = {
    "status": command("Check host Accessibility, Screen Recording and event permissions without prompting.", {}),
    "list_apps": command("List running Mac apps. Use one exact PID when names repeat.", {
        "include_helpers": flag("Also list accessory and background processes.")}),
    "list_windows": command("List windows owned by one running app, in Window Server order.", APP, ("app",)),
    "open_app": command("Start an installed GUI application in the background by bundle ID.",
                        {"bundle": string("Exact application bundle ID."), **DRY}, ("bundle",)),
    "observe": command("Inspect a single window. Returns live control refs and optionally an annotated screenshot.",
                       {**READ, **SHOT, "include_screenshot": flag("Also capture this window only.")}, ("app",)),
    "ax_snapshot": command("Inspect controls without activating a window. Prefer refs over indexes.", READ, ("app",)),
    "screenshot": command("Capture one window, without activation or full-screen fallback.",
                          {**TARGET, **SHOT, **RESTORE, "allow_unmasked": flag("Only for explicitly approved non-sensitive windows if AX inspection fails.")}, ("app",)),
    "click": command("Use AXPress by ref, exact selector or app-scoped hit. Raw coordinate events need targeted mode.",
                     {**EVENT, **NODE, **POINT, **IMAGE, **AUTO, **MODIFIERS,
                      "button": string(choices=["left", "right", "middle"]), "count": integer(1, 3)}, ("app",)),
    "action": command("Perform one advertised Accessibility action on a control.",
                      {**TARGET, **DRY, **NODE, "action": string(choices=[
                          "press", "increment", "decrement", "show_menu", "confirm", "scroll_to_visible"])},
                      ("app", "action")),
    "set_value": command("Replace a named editable control's text via AXValue and read it back.",
                         {**TARGET, **DRY, **NODE, **TEXT, "fallback_type": flag("Legacy false only.")},
                         ("app", "text")),
    "select_text": command("Select an exact substring in a text control. Pass an explicit occurrence if repeated.",
                           {**TARGET, **DRY, **NODE, "query": string("Exact text to select.", limit=32000),
                            "occurrence": integer(0, 10000, "Zero-based occurrence of the query.")},
                           ("app", "query")),
    "type_text": command("Insert text at the selected AX range of a specific control and verify its value.",
                         {**TARGET, **DRY, **NODE, **TEXT, **AUTO,
                          "expected_selection": string("Abort unless this exact text is selected.",
                                                       allow_empty=True, limit=32000)}, ("app", "text")),
    "scroll": command("Scroll an AXScrollArea by ref, selector or point. Default is 20% of its range or one page.",
                      {**EVENT, **NODE, **POINT, **IMAGE, **AUTO,
                       "direction": string(choices=["up", "down", "left", "right"]),
                       "amount": integer(1, 100, "Percent of AX range, or lines for targeted events.")},
                      ("app", "direction")),
    "drag": command("Drag a scroll thumb or select text within one control. Use mode=targeted for explicit window-bound drag events.",
                    {**EVENT, **IMAGE, **MODIFIERS, **{name: {"type": "number"} for name in ("x1", "y1", "x2", "y2")}},
                    ("app", "window_id", "x1", "y1", "x2", "y2")),
    "move_mouse": command("Send a window-local hover. Does not warp the physical pointer.",
                          {**EVENT, **IMAGE, **POINT}, ("app", "window_id", "x", "y", "mode")),
    "press_key": command("Send a shortcut only to the matching app and verified keyboard window. Verify the effect.",
                         {**EVENT, **AUTO, "key": string(), **MODIFIERS,
                          "times": integer(1, 20)}, ("app", "window_id", "mode", "key")),
    "wait": command("Pause briefly.", {"ms": integer(0, 10000)}, ("ms",)),
    "wait_for": command("Verify a control appears, changes value or disappears in one window.",
                        {**TARGET, **SCAN, **MATCH, "state": string(choices=["present", "absent"]),
                         "timeout_ms": integer(50, 30000), "poll_ms": integer(50, 2000)}, ("app",)),
    "batch": command("Run up to 24 steps in one app window. Stops on the first failure. Earlier steps are not undone.",
                     {**TARGET, **DRY, **RESTORE, "steps": {"type": "array", "items": STEP,
                                                          "minItems": 1, "maxItems": 24},
                      "step_delay_ms": integer(0, 2000), "include_screenshot": flag("Attach a final window capture."),
                      "screenshot_app": string("Legacy field. Must equal the target."),
                      "screenshot_max_width": integer(1, 8192)}, ("steps",)),
    "stop": command("Stop current and future input for this target window.", TARGET, ("app", "window_id")),
    "resume": command("Allow new input only after the user explicitly requests resumption.", TARGET, ("app", "window_id")),
    "preview": command("Show a local non-activating preview and stop button for this window.",
                       {**TARGET, "lifetime": integer(1, 600)}, ("app", "window_id")),
}


def validate_value(value, spec, field):
    kind = spec["type"]
    if kind == "object":
        if not isinstance(value, dict):
            raise ValueError(f"{field} must be an object.")
        fields = spec.get("properties", {})
        if spec.get("additionalProperties") is False and value.keys() - fields.keys():
            raise ValueError(f"Unexpected parameter for {field}. Check its schema.")
        for key in spec.get("required", ()):
            if key not in value:
                raise ValueError(f"{field} requires {key}.")
        for key, val in value.items():
            if key in fields:
                validate_value(val, fields[key], key)
    elif kind == "array":
        if not isinstance(value, list) or not spec.get("minItems", 0) <= len(value) <= spec["maxItems"]:
            raise ValueError(f"Invalid {field} array length.")
        for item in value:
            validate_value(item, spec["items"], field)
    elif kind == "boolean":
        if type(value) is not bool:
            raise ValueError(f"{field} must be a boolean.")
    elif kind == "string":
        if (not isinstance(value, str) or not spec["minLength"] <= len(value) <= spec["maxLength"]
                or (spec["minLength"] and not value.strip()) or "\x00" in value
                or ("enum" in spec and value not in spec["enum"])):
            raise ValueError(f"Invalid {field} string.")
        value.encode("utf-8")
    elif kind == "integer":
        if type(value) is not int or not spec["minimum"] <= value <= spec["maximum"]:
            raise ValueError(f"{field} must be an integer in {spec['minimum']}..{spec['maximum']}.")
    elif kind == "number" and (type(value) not in (int, float) or not -1e8 <= value <= 1e8):
        raise ValueError(f"{field} must be a finite screen coordinate.")


def validate(name, args):
    if name == "focus_app":
        raise ValueError("Automatic focus changes are disabled. Ask the user to bring the app forward if required.")
    if not isinstance(name, str) or name not in SPECS:
        raise ValueError("Unknown desktop command.")
    validate_value(args, SPECS[name]["inputSchema"], name)
    if args.get("auto_focus") or args.get("fallback_type"):
        raise ValueError("Automatic focus and global keyboard fallbacks are disabled.")
    if name in MUTATIONS or name == "wait_for":
        selector = any(k in args for k in MATCH_KEYS)
        by_point = "x" in args or "y" in args
        targeted = args.get("mode") == "targeted"
        if by_point and not ("x" in args and "y" in args):
            raise ValueError("Specify both x and y.")
        if "image_ref" in args and not (by_point or name == "drag"):
            raise ValueError("image_ref requires coordinates.")
        if ("match_index" in args or "exact" in args) and not selector:
            raise ValueError("match_index and exact require a semantic selector.")
        requires_choice = name in {"click", "set_value", "type_text", "select_text", "action", "wait_for", "scroll"}
        if requires_choice and sum((by_point, selector, "ref" in args, "index" in args)) != 1:
            raise ValueError("Choose one complete target: ref, selector or supported coordinates.")
        if args.get("modifiers") and not targeted:
            raise ValueError("Modifiers require explicit targeted mode.")
        if name in {"press_key", "move_mouse"} and not targeted:
            raise ValueError("This action requires explicit mode=targeted. It cannot use global input.")
        if targeted and ("window_id" not in args or (name in {"click", "scroll"} and not by_point)):
            raise ValueError("Targeted events require an explicit window_id and pointer events need coordinates.")
        if name == "click" and not targeted and (args.get("count", 1) != 1 or args.get("button", "left") != "left"):
            raise ValueError("Background click means one AXPress. Use action=show_menu or an explicit targeted event.")
        if name == "type_text" and not args["text"]:
            raise ValueError("type_text requires nonempty text.")
    return args


def batch_steps(args):
    """Validate every step, including nested arguments, before the first input."""
    validate("batch", args)
    steps = args["steps"]
    parent = {key: args[key] for key in TARGET if key in args}
    for step in steps:
        data = step.get("args", {})
        if "dry_run" in data:
            validate_value(data["dry_run"], DRY["dry_run"], "dry_run")
        for key, schema in TARGET.items():
            if key in data:
                validate_value(data[key], schema, key)
                if key in parent and parent[key] != data[key]:
                    raise ValueError("Batch steps must all address the same app and window.")
                parent[key] = data[key]
    if "app" not in parent:
        raise ValueError("Batch requires an explicit app.")
    if args.get("screenshot_app", parent["app"]) != parent["app"]:
        raise ValueError("A batch cannot capture another app.")
    result = []
    for step in steps:
        name, data = step["tool"], dict(step.get("args", {}))
        if name != "wait":
            data.update(parent)
        if name in MUTATIONS and args.get("dry_run"):
            data["dry_run"] = True
        validate(name, data)
        result.append((name, data))
    return parent, result
