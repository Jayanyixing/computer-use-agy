# computer-use-agy

macOS desktop Computer Use plugin & MCP server for **Antigravity** (Skill + `cua` stdio MCP server).

Inspired by the Codex Computer Use interaction loop (`observe` → `batch act` → `verify`), implemented directly on top of macOS public frameworks (`Quartz`, `Cocoa`, `ApplicationServices`, `Pillow`) without relying on private IPC helpers.

## Features

- **App & Window Management**: `list_apps`, `focus_app` (by app name, bundle ID, or PID)
- **Visual & Accessibility Observation**:
  - `screenshot`: Captures the main display scaled to **macOS points** (1:1 with pointer coordinates by default, with `coord_scale_from_image` metadata when downscaled and uniform-frame permission warning)
  - `ax_snapshot`: Dumps the macOS Accessibility tree (`max_depth=35`, skipping `AXMenuBar` and zero-size hidden nodes by default so React/Next.js web pages and tabs fit cleanly)
- **Input Automation & Batching**:
  - `click(index=...|x,y)`: Triggers `AXPress` by element index or performs left/right/middle clicks at point coordinates
  - `drag(x1, y1, x2, y2)`, `move_mouse(x, y)`, `scroll(direction, amount, x?, y?)`
  - `type_text(text)` (Unicode / CJK support), `press_key(key, modifiers, times)` (letters, digits, nav, function keys, punctuation)
  - `wait(ms)`, `batch(steps, step_delay_ms, include_screenshot)`: Run multi-step focus/act/observe sequences in a single turn
- **Antigravity Skill**: [skills/computer-use/SKILL.md](./skills/computer-use/SKILL.md) encodes the observe-first, focus-minimal, verify-and-adapt loop.

## Installation

### Requirements

- macOS (tested on Apple Silicon / macOS 27.3)
- Python 3.11+ (automatically provisioned if [`uv`](https://docs.astral.sh/uv/) is installed)

### Install into Antigravity

```bash
git clone https://github.com/Jayanyixing/computer-use-agy.git
cd computer-use-agy
bash scripts/install.sh
```

`scripts/install.sh` sets up `.venv` and links the repository into `~/.gemini/config/plugins/computer-use` (pass `--copy` if you prefer copying instead of symlinking).

### Grant macOS Permissions

In **System Settings → Privacy & Security**:

1. **Screen Recording (`录屏与系统录音`)**: Add and enable **Antigravity**.
2. **Accessibility (`辅助功能`) / Device Control & Data Access (`设备控制和数据访问` on newer macOS)**: Add and enable **Antigravity**.

> **Important**: Fully quit (`Cmd+Q`) and reopen Antigravity after granting permissions so MCP child processes inherit them.

## Structure

```text
computer-use-agy/
├── plugin.json                      # Antigravity plugin manifest
├── mcp_config.json                  # Plugin-scoped MCP server registration
├── pyproject.toml                   # Python project metadata & dependencies
├── requirements.txt                 # pip requirements
├── assets/logo.svg                  # Plugin icon
├── server/cua_mcp.py                # macOS stdio MCP server
├── scripts/
│   ├── install.sh                   # Venv setup + Antigravity plugin installer
│   └── start-mcp.sh                 # Portable MCP launcher
└── skills/computer-use/SKILL.md     # Agent workflow & safety skill
```

## License

[MIT](./LICENSE)
