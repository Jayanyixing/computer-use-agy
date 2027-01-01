# Window actions and recovery

The examples use the absolute path of this skill's `scripts/desktop` in `D`.
Replace shell variables with actual values from the current session. Commands
use hyphenated flags. JSON argument keys use underscores.

## Observe, act, verify

```bash
"$D" list_windows --app "com.apple.TextEdit"
"$D" observe --app "$PID" --window-id "$WID" --max-nodes 300
"$D" click --app "$PID" --window-id "$WID" --ref "$REF" --dry-run
"$D" click --app "$PID" --window-id "$WID" --ref "$REF"
"$D" wait_for --app "$PID" --window-id "$WID" --role AXButton --label "$NEXT"
```

An exact live `--identifier`, `--label`, `--role`, or `--value` can replace a
ref. Combine these to narrow the match. `--no-exact` allows substrings. Prefer a
fresh ref if matches repeat. An old ref deliberately fails on a changed text
selection. Use the same scan limits as the observation when resolving a ref.

For a form, pass text as data with `--text-stdin` or `--stdin`. Preserve newlines
intentionally. `type_text` needs a readable selection. It replaces the current
selection, which can be the entire field. Use `set_value` only for an authorized
full replacement. No text tool writes a secure field.

## Replace a phrase without a screenshot

A value selector finds the **field**. It does not move its caret. Select the
actual phrase in the complete AX value, including text outside the short preview.
These commands work across invocations. Use the new `ref` returned by the first.

```bash
"$D" select_text --app "$PID" --window-id "$WID" --ref "$REF" --query "ALPHA"
"$D" type_text --app "$PID" --window-id "$WID" --ref "$NEW_REF" --expected-selection "ALPHA" --text "样稿"
```

A repeated phrase needs an explicit zero-based `--occurrence`. A changed
selection or document invalidates the previous reference. For a long document,
check the exact new substring via `select_text --query "$NEW" --dry-run` on a
fresh ref if needed. Do not replace the entire field with its shortened preview.

## Batch

Send JSON on stdin to reduce launches. Target one document. Validate inputs
before the first change. Use a semantic condition between a dispatched action
and the next input. This example assumes controls discovered on a draft form.

```bash
"$D" batch --app "$PID" --window-id "$WID" --stdin <<'JSON'
[
  {"tool":"set_value","args":{"identifier":"draft.title","text":"Review"}},
  {"tool":"click","args":{"label":"Preview","role":"AXButton"}},
  {"tool":"wait_for","args":{"label":"Back to editor","timeout_ms":3000}}
]
JSON
```

Up to 24 steps. A failure returns the completed prefix and the failing step.
Never replay the entire batch after a partial result. A dry run checks current
controls only. It cannot simulate a dialog that has yet to open.

## Coordinates and explicit events

```bash
"$D" observe --app "$PID" --window-id "$WID" --marks --image "$NEW_PNG"
"$D" click --app "$PID" --window-id "$WID" --image-ref "$IMAGE_REF" --x 320 --y 210
```

Use a new PNG path for each image. Numbered markers map to indexes in the same
observation. Pass the corresponding `ref` to act. OCR boxes use top-left image
pixels. AX frames use screen points. An image ref pins geometry, not every pixel.
Capture again after changes. Refs and control values are never cached to disk.

For a custom canvas, hover, drag gesture or app shortcut, first verify the
current target and intended effect. Explicit `--mode targeted` delivers window
events to a single process without using the physical cursor. Applications can
ignore them or present their own dialogs. Do not use this mode as an automatic
retry after an uncertain action. Keyboard dispatch requires the app's own
focused window and a verified non-secure control. Key names refer to physical
US-layout keys. Use text tools for Unicode.

```bash
"$D" move_mouse --app "$PID" --window-id "$WID" --mode targeted --x 490 --y 310
"$D" drag --app "$PID" --window-id "$WID" --mode targeted --x1 490 --y1 310 --x2 570 --y2 310
"$D" press_key --app "$PID" --window-id "$WID" --mode targeted --key escape
```

Only add `--modifiers cmd` when the intended action is a Command-click or
Command-drag. This can change the action in some apps. TextEdit supports
background Command-drag selection on the tested Mac. Prefer the default AX
caret, text drag or scroll thumb controls when applicable. Use AX scroll on
macOS versions that discard window numbers on scroll wheel events.

## Stop and recovery

```bash
"$D" preview --app "$PID" --window-id "$WID" --lifetime 90
"$D" stop --app "$PID" --window-id "$WID"
```

The preview is optional and local. Its pointer shows the intended location.
Stop interrupts future input for this window and closes its preview. Closing
only the preview leaves the task running. An event already sent cannot be
undone. Only after a new user instruction, use `resume` with the same app and
window, then observe again.

- For ambiguous or moved windows, refresh `list_windows` and verify the document.
- If `observe` lacks controls, inspect the window image with `screenshot --ocr`
  when safe. Masking depends on what the app exposes through Accessibility.
  Never use `--allow-unmasked` without explicit permission for a known
  non-sensitive window. Never capture a password manager or authentication step.
- Stage Manager may only supply a tilted, unreadable thumbnail. Use the full AX
  frames from `observe` and verify through values or selections. If AX is also
  unavailable, stop and explain what the app did not expose.
- If access is denied, report the missing host permission. Do not edit TCC,
  disable protections, activate apps or move the user's mouse.
