## v1.4.9 更新内容 / What's New

### 新增与改进 / Features & Improvements
- **新增独立的移动力快捷/批量修改功能**：
  - 在保留原有「全员设为 LV 1 · EXP 99 · 移动≥8」与「设为 LV 1 · EXP 99 · 移动≥8」按钮的基础上，在单位列表操作区新增「**全员修改移动力…**」，在角色「状态」页新增「**仅设移动≥8**」。
  - 支持只修改移动力而不改动等级、经验、属性与技能：可自定义目标移动力（`0–16`，含 `8 / 10 / 12 / 16` 快捷预设），并选择「**仅补足低于目标值的单位**」（默认，保留已达标移动力）或「**统一设为目标移动力**」（永久加成最低为 `0`，设为 `0` 可清除永久移动力加成）。
  - 按目标槽位完整玩家名册（含主队、后备与开启同步编辑时的同路线槽位）仅调整己方单位，敌人/NPC 保持只读，支持 `Ctrl+Z` / `Ctrl+Y` 撤销与重做。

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