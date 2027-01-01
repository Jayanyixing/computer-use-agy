#!/usr/bin/env python3
"""Antigravity skill entry point. One local command produces one JSON receipt."""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

if __package__:
    from . import commands
else:
    import commands


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        # argparse includes raw argv in many errors, including malformed batches.
        self.exit(2, "Invalid desktop arguments. Use desktop COMMAND --help.\n")


def parser():
    main = Arguments(
        prog="desktop", allow_abbrev=False, description=__doc__,
        epilog="Use desktop COMMAND --help. Supply --stdin for a JSON object or batch step array.")
    subs = main.add_subparsers(dest="command", required=True)
    for name, spec in commands.SPECS.items():
        sub = subs.add_parser(name, help=spec["description"].replace("%", "%%"),
                              description=spec["description"], allow_abbrev=False)
        schema = spec["inputSchema"]
        sub.add_argument("--stdin", action="store_true", help="Merge a JSON object from standard input.")
        if name in ("observe", "screenshot", "batch"):
            sub.add_argument("--image", type=Path, help="Capture only this window to a new PNG path.")
        if name in ("set_value", "type_text"):
            sub.add_argument("--text-stdin", action="store_true", help="Read the exact text from stdin instead of argv.")
        for key, prop in schema["properties"].items():
            if key in ("index", "auto_focus", "restore_focus", "fallback_type", "screenshot_app"):
                continue
            kind = prop["type"]
            options = {"dest": key, "default": argparse.SUPPRESS, "help": prop.get("description", "")}
            if key in schema.get("required", ()):
                options["help"] = "Required. " + options["help"]
            if kind == "boolean":
                options["action"] = argparse.BooleanOptionalAction
            elif key == "modifiers":
                options["nargs"] = "+"
            elif key == "steps":
                options["type"] = commands.parse_json
                options["help"] = "JSON array of {tool, args}. Prefer --stdin for a batch."
            else:
                options["type"] = {"integer": int, "number": float, "string": str}[kind]
                if "enum" in prop:
                    options["choices"] = prop["enum"]
            sub.add_argument("--" + key.replace("_", "-"), **options)
    return main


def read_options(options):
    name = options.pop("command")
    image_path = options.pop("image", None)
    from_json = options.pop("stdin")
    from_text = options.pop("text_stdin", False)
    if from_json and from_text:
        raise ValueError("Use --stdin or --text-stdin, not both.")
    if from_json or from_text:
        raw = sys.stdin.buffer.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("Standard input exceeds 1 MiB.")
        extra = {"text": raw.decode("utf-8")} if from_text else commands.parse_json(raw)
        if name == "batch" and isinstance(extra, list):
            extra = {"steps": extra}
        if not isinstance(extra, dict) or options.keys() & extra.keys():
            raise ValueError("Use a JSON object and supply each option only once.")
        options.update(extra)
    if image_path is not None:
        if image_path.suffix.lower() != ".png" or not image_path.parent.is_dir():
            raise ValueError("Choose a new .png path in an existing directory.")
        if os.path.lexists(image_path):
            raise ValueError("Image path exists. Choose a new path.")
        if name != "screenshot":
            options["include_screenshot"] = True
    return name, options, image_path


def save_image(data, path):
    if path is None:
        fd, path = tempfile.mkstemp(prefix="agy-window-", suffix=".png")
    else:
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
    except BaseException:
        Path(path).unlink(missing_ok=True)
        raise
    return str(Path(path).absolute())


def main(argv=None):
    options = vars(parser().parse_args(argv))
    if __package__:
        from . import automation
    else:
        import automation
    try:
        name, args, path = read_options(options)
        result, image = automation.execute(name, args)
        if image is not None:
            try:
                result["image"]["path"] = save_image(image, path)
            except OSError:
                result.update(ok=False, error="image_write_failed",
                              message="Image could not be saved. Earlier steps may have run. Retry only capture.")
    except KeyboardInterrupt:
        result = {"ok": False, "error": "interrupted", "message": "Check the window before continuing."}
    except (TypeError, ValueError, OSError, RecursionError) as exc:
        result = automation.failure(exc)
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
