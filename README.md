# Computer Use for Antigravity

让 Antigravity 在 Mac 上观察指定窗口、操作控件，并从应用里核对结果。
在 Agy 中输入 `/computer-use`，接着说明要处理的应用、文档和目标。

> /computer-use 在后台把「项目记录.txt」里唯一的 ALPHA 改成“待复核”，核对后往下滚动。不要切换我的窗口。

The Antigravity skill calls a local Python CLI. It uses macOS Accessibility,
AppKit and Quartz directly. No Cua, cua-driver, always-on MCP server, second
model, microphone or browser extension is required.

## 安装

需要 macOS 14 或更新版本、Python 3.11 以上。推荐安装 [uv](https://docs.astral.sh/uv/)。
当前实测环境为 Apple Silicon、macOS 27.3 和 Python 3.12。

在包含本文件的仓库根目录执行以下命令。

```bash
bash scripts/install.sh
scripts/desktop status
agy plugin list --json
```

安装脚本在仓库内准备 `.venv`，将完整插件链接到
`~/.gemini/config/plugins/computer-use`。保持仓库路径不变。需要独立副本时使用
`bash scripts/install.sh --copy`。仅准备开发环境可用 `--setup-only`。
遇到同名但内容不同的安装，脚本保留现有文件并停止。技能目录中的脚本需要插件根目录
的执行层，安装时请保留整套目录结构。

在 Agy 新会话中使用 `/computer-use`。若未发现技能，检查自定义设置中的插件状态。
从 **实际执行命令的宿主** 运行 `status`。辅助功能用于读写控件和投递事件，
录屏权限用于截图、识字和实时预览。需在「系统设置 → 隐私与安全性」中手动授予
相应宿主权限，再重新启动该宿主。插件不会修改系统权限或关闭台前调度。

## 后台操作

- 用精确的应用名、Bundle ID 或 PID 定位，再用窗口编号固定文档。
  多窗口重名、控件重复、文档切换、选区变化或引用过期时重新观察。
- 优先调用原生控件。文本选区按 UTF-16 位置校验，输入后回读完整内容。
  鼠标和快捷键事件仅在显式指定 `--mode targeted` 时发送给目标进程。
- 不移动系统指针，不向全局事件队列投递，不代按全选，不占用剪贴板。
  失败或取消时不会激活或恢复任何应用。目标应用仍可能自行弹窗或请求前台。
- 批处理限制在同一窗口。前一步仅返回 `dispatched` 时，继续输入前先用
  `wait_for` 验证。出错后会返回已完成步骤，不会回滚或自动重放。
- 不同应用可以并行操作。同一应用的写入互斥。可选的本机预览窗会显示最近的
  操作位置和停止按钮。停止指令阻断后续输入，已发出的操作无法撤销。

## 直接调用

以下示例先查看应用列表和窗口，再用实际编号替换示例变量。

```bash
D="$PWD/scripts/desktop"
"$D" list_apps
"$D" list_windows --app com.apple.TextEdit
"$D" observe --app "$PID" --window-id "$WID"
"$D" select_text --app "$PID" --window-id "$WID" --role AXTextArea --query ALPHA --dry-run
```

实际替换时，先去掉 `--dry-run` 执行选中，使用返回的新 `ref`。
`--expected-selection` 会在选中文字不一致时拒绝写入。

```bash
"$D" type_text --app "$PID" --window-id "$WID" --ref "$REF" --expected-selection ALPHA --text 待复核
"$D" scroll --app "$PID" --window-id "$WID" --role AXScrollArea --direction down
"$D" preview --app "$PID" --window-id "$WID" --lifetime 90
"$D" stop --app "$PID" --window-id "$WID"
```

完整参数可用 `scripts/desktop --help` 和 `scripts/desktop <command> --help` 查看。
另见 [技能入口](skills/computer-use/SKILL.md) 和 [批处理、截图与故障恢复](skills/computer-use/references/actions.md)。

## 截图、隐私与限制

`observe` 默认只读取控件。按需使用 `--marks` 标号，`--ocr` 调用本机 Apple Vision
识别中英文，`--image` 指定新 PNG 路径。既有文件不会被覆盖。未指定路径时，
请求的图像放在本机临时目录。用完后可清理自己生成的截图。
预览不写录像。输入状态文件只保留控制信号、操作类型、位置和时间。
技能自身不上传画面，交给 Agy 的文字或图片仍由其模型按宿主设置处理。

安全输入控件不会返回值或可写引用。截图和预览会遮盖辅助功能系统标记的安全字段。
应用自绘内容、未标记的敏感信息和瞬间移动的控件可能漏遮。登录、验证码、付款等环节
应交还用户。发送、发布或删除前必须取得明确授权。

台前调度侧栏里的窗口可能只有倾斜缩略图。插件会用进程、窗口和文档身份核对真实
控件布局，拒绝把不可靠的缩略图作为可点击画面。这时用 `observe`、`select_text`
和语义操作。自绘画布、游戏、某些浏览器界面和特殊对话框可能忽略定向事件。
`dispatched` 只说明尝试了投递，需回到应用验证实际变化。

## 测试

```bash
agy plugin validate . --strict --json
.venv/bin/python -B -m unittest discover -s tests
```

以下三项实机测试需要已授权且解锁的 Mac。测试期间保持桌面安静，避免把用户自己的
鼠标移动或切换窗口计入测试。脚本只操作新建的临时文档或测试窗口，监测指针、应用激活、
前台窗口和可用的焦点引用。前台应用未提供具体控件时，报告将标为 `partial`。

```bash
.venv/bin/python -B tests/textedit_macos.py
.venv/bin/python -B tests/preview_macos.py
.venv/bin/python -B tests/live_macos.py
```

| 真实软件 | 实际回读的验收条件 |
| --- | --- |
| 文本编辑 | 点击改变插入点，拖选得到指定原文，定向 Command 拖选得到另一段文字，中文与表情写入后全文匹配，滚动条与正文同时移动 |
| 预览 | 临时六页 PDF 的放大按钮改变文档尺寸，拖动滑块改变位置和页码，再次滚动后页码继续变化 |

测试还会核对错误选区、过期引用和越界输入没有改动文档。自建 AppKit 窗口用于补测
单窗截图、识字、密码遮罩、预览和停止按钮。

## 从旧版升级

原有 stdio MCP 入口仍可通过绝对路径 `bash /path/to/computer-use-agy/scripts/start-mcp.sh`
独立使用，默认安装没有注册任何 MCP 服务或生命周期钩子。若手动配置过旧服务，
请检查是否仍指向旧副本。新版要求显式目标，移除了 `focus_app` 和全局输入回退，
不再接受自动切换前台的参数。控件编号仅用于同一 MCP 会话的最近一次观察。
CLI 跨命令使用短时 `ref`，旧流程应按新的状态回执更新。

## 设计参考

[Freefall](https://github.com/walidboulanouar/freefall) 的后台事件分工、
[Peekaboo](https://github.com/openclaw/Peekaboo) 的命令行工作流、
[Osaurus macOS Use](https://github.com/osaurus-ai/osaurus-macos-use) 的观察引用、
[Antigravity Computer Use](https://github.com/shayann07/antigravity-computer-use) 与
[AGY Computer Use](https://github.com/LuisTheAbysswalker/agy-computer-use) 的宿主接入方式。
上述项目均无需安装。插件结构见 [Antigravity 官方开发文档](https://antigravity.google/docs/build-plugins/)。

[MIT License](LICENSE)
