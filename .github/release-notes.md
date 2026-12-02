## v1.4.7 更新内容 / What's New

### 新增功能 / Features
- **单位移动力直接编辑（上限 16）**：在「单位 → 状态」中将原只读的移动力显示升级为可编辑的「移动力」输入框（支持步进微调、实时预览与切换单位自动提交）。编辑器会按角色与当前兵种的基础移动力自动换算并写入存档中的永久移动力加成（`s16`，偏移 `+57`），可编辑上限为 `16`（基础移动力未知时按 `0–16` 直接编辑加成值），旁侧同步展示 `基X +Y · 上限16 · 视界 Z`；支持跨槽位与同路线镜像同步（按各自兵种基础值独立换算）以及 `Ctrl+Z` / `Ctrl+Y` 撤销与重做，只读敌人/NPC 单位自动禁用编辑。

### 修复与改进 / Fixes & Improvements
- **只读敌人/NPC 属性补满防护**：在「单位 → 状态」预览刷新时对敌人/NPC 单位禁用「按个人上限补满」按钮，并在 `fill_stat_caps()` 中补充 `_read_only()` 校验，避免对只读记录误触发补满操作。
- **本地存档忽略规则**：在 `.gitignore` 中忽略本地测试存档目录 `000/`。

## Download

| File | For |
|---|---|
| **FEFW-Save-Editor-…-windows.zip** | Windows — no Python needed. Unzip anywhere and run `FEFW Save Editor.exe`. |
| **FEFW-Save-Editor-…-linux-x86_64.tar.gz** | Linux (glibc 2.35+: Arch, Fedora, Debian 12, Ubuntu 22.04 and newer) — no Python needed. Extract and run `./fefw-save-editor`. |
| FEFW-Save-Editor-…-source.zip | macOS / anyone with Python 3.10+: `pip install -r requirements.txt`, then `python editor.py`. |

**Close the game and back up your save folder first.** The first save next to
each slot also keeps the untouched original as `<slot>.bak`, and every save
after that keeps the copy it replaced as `<slot>.bak1`, `.bak2` and so on.

The `.exe` isn't code-signed, so Windows SmartScreen may say "Windows protected
your PC" — click *More info → Run anyway*. Some antivirus tools also flag
PyInstaller-built programs by mistake; the source zip is the same program if
you'd rather run it with Python.

Settings are saved next to the `.exe` (or Linux binary), so keep it in a folder you can write to
(not `Program Files`).