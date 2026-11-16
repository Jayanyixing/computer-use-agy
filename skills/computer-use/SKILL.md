---
name: computer-use
description: >-
  Control and inspect macOS desktop applications using the `cua` MCP server
  (`list_apps`, `focus_app`, `screenshot`, `ax_snapshot`, `click`, `drag`,
  `scroll`, `type_text`, `press_key`, `move_mouse`). Use when the user asks
  to inspect or interact with running macOS apps, background browser tabs, or
  native GUI windows that CLI or built-in browser tools cannot reach.
---

# macOS Computer Use

Use the `computer-use` plugin's MCP server (listed under `<mcp_servers>`, e.g.
`computer-use_cua` or `cua`) to observe and drive macOS GUI applications.
Always read each tool schema under `<appDataDir>/mcp/<serverName>/` before
calling it for the first time in a session.

## Core Workflow

1. **Discover apps**: Call `list_apps` to check running apps (`pid`, `name`,
   `bundle`, `*` frontmost).
2. **Read Accessibility Tree first when possible**: Call
   `ax_snapshot(app="<name>", max_nodes=200)` to inspect window titles, tabs,
   URLs, and indexed controls (`[index] role label = value @x,y w x h`).
   - Prefer `click(index=...)` (uses `AXPress` first, falling back to element
     center) over raw coordinates whenever an indexed control is available.
   - Note: `ax_snapshot` skips `AXGroup` containers, so long web body text may
     not appear in `ax_snapshot` — use `screenshot` when you need full visual
     content.
3. **Bring app to front before visual capture or input**:
   - Call `focus_app(app="<name>")` before taking `screenshot` or sending
     mouse/keyboard input.
   - Screenshots are already scaled to **macOS points**, mapping 1:1 with
     `click(x, y)`, `drag(x1, y1, x2, y2)`, and `move_mouse(x, y)`.
4. **Scrolling reliably**:
   - Move the pointer inside the target scroll area first with
     `move_mouse(x, y)`, then call `scroll(direction="down"|"up", amount=15)`.
   - Re-capture `screenshot` / `ax_snapshot` after any UI state change.
5. **Restore focus politely**: When done inspecting another app (e.g., Chrome),
   consider calling `focus_app(app="Antigravity")` so the user stays in chat.

## Safety & Guardrails

- **Never bypass anti-bot / CAPTCHA gates**: If an app or browser window displays
  a CAPTCHA, Cloudflare challenge (`Just a moment...`), or login wall, stop
  immediately and ask the user to complete it directly.
- **Confirm destructive actions**: Never send messages, submit forms, purchase
  items, or change system settings without explicit user confirmation.

## Troubleshooting

- **Blank / uniform solid screenshot**: **Screen Recording** (`录屏与系统录音`)
  is missing or not yet inherited by Antigravity. Grant permission in System
  Settings and fully quit (`Cmd+Q`) and reopen Antigravity.
- **`ax_snapshot` returns only the app line with 0 elements**: **Accessibility**
  (`设备控制和数据访问` / `辅助功能`) is missing for Antigravity. Grant
  permission and restart Antigravity (`Cmd+Q`).
