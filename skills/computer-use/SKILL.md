---
name: computer-use
description: >-
  Control and inspect macOS desktop applications using the `cua` MCP server
  (`list_apps`, `focus_app`, `screenshot`, `ax_snapshot`, `click`, `drag`,
  `scroll`, `type_text`, `press_key`, `move_mouse`, `wait`, `wait_for`,
  `set_value`, `batch`). Use when the user asks to inspect or interact with
  running macOS apps, background browser tabs, or native GUI windows that CLI
  or built-in browser tools cannot reach. Also use when making exhibition
  boards / posters (展板) in Photoshop or delivering a PSD: a layered PSD is
  mandatory and the board must pass an AI-trace review before delivery.
---

# macOS Computer Use

Use the `computer-use` plugin's MCP server (`computer-use_cua` or `cua`) for
low-friction macOS GUI inspection and automation. Read any unread tool schemas
under `<appDataDir>/mcp/<serverName>/` before calling them for the first time.

## 1. Pick the Right Channel First

- **Non-GUI tasks**: Use `run_command` (files/CLI/git) or `search_web` (static info).
- **Browser tasks**:
  - If `chrome-devtools` MCP is connected and attaches cleanly, prefer it for
    headless/DOM work in Chrome without touching cursor or focus.
  - Otherwise—or whenever the target lives in the user's authenticated desktop
    browser, native macOS apps (Finder, Mail, WeChat, System Settings, Office),
    or Stage Manager windows—use `cua`.

## 2. Background-First, Zero-Focus-Steal Observation

1. **Read AX tree in the background**: Call `ax_snapshot(app="<name>", max_nodes=300)`.
   It inspects titles, browser URLs, tabs, headings, text, and controls
   **without stealing focus** (`max_depth=35`, skips `AXMenuBar` and `0x0` nodes
   by default; pass `include_menu=true` only for menu-bar inspection).
2. **Capture background windows without switching apps**: Pass `app` and
   `restore_focus=true` to `screenshot(app="<name>", restore_focus=true)`:
   - Full-sized background windows are captured directly via window ID
     (`capture_mode: "background_window"`) with **zero focus change**.
   - If macOS Stage Manager shrank the window into a side-strip thumbnail,
     `cua` briefly activates it, captures, and restores your previous app.
   - Check `window_origin` and `coord_scale_from_image` in metadata when
     converting window screenshot coordinates to screen points.

## 3. Single-Turn Execution via `batch` & Semantic Targeting

Avoid splitting `focus` → `click` → `wait` → `screenshot` across 4–5 turns:

- **Use live semantic selectors instead of brittle static indices**:
  `click(app="Google Chrome", label="View job", role="AXLink")` resolves the
  current AX tree at execution time, so multi-step `batch` flows don't break
  when UI elements appear after earlier clicks.
- **Wait for dynamic UI inside `batch`**: Use `wait_for(app="...", label="...", timeout_ms=5000)`
  between clicks/navigation rather than blind fixed sleeps.
- **Background text entry via `set_value`**: Prefer `set_value(app="...", label="...", text="...")`
  (sets `AXValue` directly when supported, falling back to focus + click +
  `Cmd+A` + `type_text`).
- **Auto-restore focus on completion**: Pass `restore_focus=true` and
  `screenshot_app="<name>"` to `batch` so the whole sequence runs and returns
  the final visual state while keeping the user in Antigravity:
  ```json
  {
    "steps": [
      {"tool": "focus_app", "args": {"app": "Google Chrome"}},
      {"tool": "scroll", "args": {"app": "Google Chrome", "direction": "down", "amount": 12, "x": 800, "y": 550}},
      {"tool": "wait_for", "args": {"app": "Google Chrome", "label": "Apply", "timeout_ms": 3000}}
    ],
    "screenshot_app": "Google Chrome",
    "include_screenshot": true,
    "restore_focus": true
  }
  ```

## 4. Exhibition Boards & PSD Delivery (Hard Rules)

When a board/poster (展板) is made and a PSD is part of the deliverable, read
[references/exhibition-board-psd.md](references/exhibition-board-psd.md) first
and follow it. Non-negotiable:

- **Layered PSD only.** Never flatten, merge visible layers, rasterize text, or
  ship a single-bitmap PSD. Group by board area (`00 参考线与网格`, `01 标题区`,
  `02 主效果图`, `03 分析图`, …), place images as smart objects, grade with
  adjustment layers, crop with masks. Export PNG/JPG/PDF as copies only.
- **Audit before delivery.** Run
  `uv run --with psd-tools python scripts/psd_audit.py <file.psd>`; fix every
  `FAIL`, review every `WARN`.
- **Remove AI traces, keep human craft.** Zoom through the board at 100% and
  fix garbled generated text, broken geometry/limbs, over-glossy "AI look",
  templated layouts, placeholder or invented copy, generator watermarks, and
  default/`Generative Fill` layer names. Leave the marks of real work: named
  groups, kept guides/grid, non-destructive layers, a hidden `备选` group,
  versioned file names. Do not strip or forge Content Credentials.
- **Report** the PSD path, size/ppi/color mode, layer tree summary, preview
  exports, and the list of AI traces fixed.

## 5. Verification, Safety & Troubleshooting

- **Pass `app` on raw input tools**: Always include `"app": "<target>"` on
  `scroll`, `type_text`, `press_key`, `drag`, and coordinate `click` so Stage
  Manager focus drift cannot send keystrokes to the wrong window.
- **Verify every outcome; never retry blindly**: If an action didn't change the
  screen, check for a blocking modal (`press_key("escape")`), verify the pointer
  is inside `AXScrollArea`, or refresh `ax_snapshot`.
- **Hard safety rules**:
  - **Never bypass CAPTCHAs, Cloudflare Turnstile, or anti-bot gates** — stop
    and ask the user to complete them directly (do not pull focus away if they
    are actively completing a login/challenge in that window).
  - **Confirm irreversible side effects** before submitting forms, sending
    messages, deleting files, purchasing, or modifying system settings.
- **Permissions**: Uniform/blank screenshot → **Screen Recording** (`录屏与系统录音`);
  `ax_trusted=False` or 0 nodes → **Accessibility / Device Control & Data Access**
  (`辅助功能` / `设备控制和数据访问`). After granting, quit (`Cmd+Q`) and reopen Antigravity.
