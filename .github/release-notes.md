## v1.4.6 更新内容 / What's New

### 新增功能 / Features
- **单位快捷重置 LV 1 · EXP 99**：在单位列表操作区新增「全员设为 LV 1 · EXP 99」，在角色状态页新增「设为 LV 1 · EXP 99」快捷按钮。按目标槽位的完整玩家名册定位记录（涵盖主队、后备与同路线镜像槽位，跳过只读敌人/NPC），仅将等级设为 1、经验设为 99 以便快速练级，不修改任何属性、特技、技能、兵种或持有物品，也不会提交输入框中未应用的属性改动；支持 `Ctrl+Z` / `Ctrl+Y` 撤销与重做。
- **单位属性总计预览与按上限补满**：新增 `unit_stats.json` 与 `unit_stats.py`，在「单位 → 状态」实时预览每项属性的「总计」（个人基础 + 成长［受个人上限约束］ + 职业补正）、基础值、职业补正、成长率、个人上限以及当前职业的移动力与视界；新增「按个人上限补满」按钮一键补满升级成长点并同步调整最大 HP。
- **支援解锁条件与直接 C / B / A / S 勾选**：在 `supports.json` 与 `supports.py` 中补充各阶段支援对话的解锁条件，在「支援情报」页面结合当前存档实时评估达成状态，并支持通过 C / B / A / S 复选框直接写入或清除已看对话标记（支持多选批量操作与同路线镜像）。

### 修复与改进 / Fixes & Improvements
- **角色编辑后切换性能优化**：在仅修改单位等级、经验或属性的原地写入后保留着装标记缓存，`core_of()` 在 `GameUserData` 未变时继承标志表扫描缓存，并在切换角色读取持有物品与战技/特技列表时复用已解码的存档对象，消除修改后未保存切换下一角色时的重复全量扫描卡顿。
- **HP 存储宽度安全校验与打包资源检查**：在 `fefw_save.py` 中加强 `hp_width` 歧义区间与单字节/双字节/四字节 HP 写入回读校验，防止最大 HP 改写越界或解析歧义；`.github/workflows/release.yml` 已将 `unit_stats.json` 纳入打包产物并在构建阶段验证加载与完整性。
- **客户端应用图标**：将丹提（Dante）头像（`icons/units/dante.png`）制作成多分辨率 `icons/app.ico` 并作为主窗口、子弹窗与 Windows `.exe` 的应用图标。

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
