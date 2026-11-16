---
name: computer-use
description: >-
  Control and inspect macOS desktop applications using the `cua` MCP server
  (`list_apps`, `focus_app`, `screenshot`, `ax_snapshot`, `click`, `drag`,
  `scroll`, `type_text`, `press_key`, `move_mouse`, `wait`, `batch`). Use when
  the user asks to inspect or interact with running macOS apps, background
  browser tabs, or native GUI windows that CLI or built-in browser tools
  cannot reach.
---

# macOS Computer Use

Use the `computer-use` plugin's MCP server (`cua` / `computer-use_cua`) for
fast, low-friction desktop observation and interaction. Always read any unread
tool schemas under `<appDataDir>/mcp/<serverName>/` before calling them for the
first time in a session.

## 1. Choose the Right Tool First

- Do **not** use GUI automation when `run_command` (local files/CLI),
  `search_web` (static info), or the `browser` subagent (isolated web tasks)
  is faster and cleaner.
- Use `computer-use` when the target lives inside an already-open macOS app,
  native UI, or the user's authenticated desktop browser session.

## 2. Observe-First, Focus-Minimal Workflow

1. **Read in the background first**: `ax_snapshot(app="<name>", max_nodes=300)`
   reads window titles, browser URLs, tabs, headings, text, and indexed
   controls **without stealing window focus**.
   - By default `ax_snapshot` skips `AXMenuBar` and zero-size hidden nodes, and
     traverses `max_depth=35` so React/Next.js web pages remain readable. Pass
     `include_menu=true` only when inspecting macOS menu bar items.
2. **Use `screenshot` when layout or visual state matters**: `ax_snapshot` skips
   `AXGroup` containers and non-text visuals; take a `screenshot` whenever you
   need full visual context, modals, images, or layout verification.
3. **Restore focus politely**: After focusing another app (`focus_app`), restore
   `focus_app("Antigravity")` at the end unless the user wants to stay in the
   target app.

## 3. Execute Fast via `batch` (Codex-Style Loop)

Instead of spending 3–5 separate turns on `focus_app` → `move_mouse` → `scroll`
→ `screenshot`, batch deterministic micro-steps into a **single `batch` call**
with `include_screenshot: true`:

- **Scroll and inspect**:
  `batch(steps=[{"tool":"focus_app","args":{"app":"Google Chrome"}}, {"tool":"scroll","args":{"direction":"down","amount":12,"x":800,"y":550}}], step_delay_ms=150, include_screenshot=true)`
- **Click, type, and submit** (non-destructive search/filter):
  `batch(steps=[{"tool":"click","args":{"x":480,"y":52}}, {"tool":"press_key","args":{"key":"a","modifiers":["cmd"]}}, {"tool":"type_text","args":{"text":"..."}}, {"tool":"press_key","args":{"key":"return"}}], step_delay_ms=120, include_screenshot=true)`
- **Wait for page loads/animations**: Add `{"tool":"wait","args":{"ms":500}}`
  inside `batch` before the final screenshot rather than screenshotting mid-load.

## 4. Precision & Verification Rules

- **Never guess coordinates**: Compute `(x + w/2, y + h/2)` from the latest
  `ax_snapshot` frame or read directly from the latest `screenshot`. Check
  `coord_scale_from_image` if `max_width` was passed to `screenshot`.
- **Prefer `click(index=...)` for native controls/tabs**: It runs `AXPress`
  first and falls back to center coordinates. Re-run `ax_snapshot` whenever the
  UI changes, since cached indices expire on DOM/window updates.
- **Verify every action; never retry blindly**: If a `scroll`, `click`, or
  `press_key` did not change the screen as expected:
  1. Check for a modal/popover intercepting input (`press_key("escape")` or
     click close `x`).
  2. Check pointer position (`scroll(..., x=..., y=...)` inside `AXScrollArea`).
  3. Check macOS Stage Manager / frontmost focus via `list_apps` (`*` marker)
     and call `focus_app` explicitly before sending keys.
- **macOS keyboard habits**: Use `type_text` for CJK/Unicode strings; use
  `press_key` with `["cmd"]` for shortcuts (`l` address bar, `f` find, `1`..`8`
  tabs, `escape` dismiss). Avoid overwriting the user's clipboard unless asked.

## 5. Safety Boundaries & Troubleshooting

- **Never bypass anti-bot or CAPTCHA gates**: If Cloudflare (`Just a moment...`),
  Turnstile, reCAPTCHA, or a login prompt appears, stop immediately and ask the
  user to complete it directly.
- **Confirm irreversible side effects**: Never submit forms, send messages,
  purchase items, delete files, or alter system settings without explicit user
  confirmation.
- **Permission errors**:
  - Uniform/blank screenshot → missing **Screen Recording** (`录屏与系统录音`)
    for Antigravity.
  - `ax_trusted=False` or empty `ax_snapshot` → missing **Accessibility / Device
    Control & Data Access** (`辅助功能` / `设备控制和数据访问`) for Antigravity.
  - After granting permissions in System Settings, fully quit (`Cmd+Q`) and
    reopen Antigravity.
