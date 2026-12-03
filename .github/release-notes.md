## v1.4.8 更新内容 / What's New

### 新增与改进 / Features & Improvements
- **单位快捷重置扩展至「移动≥8」**：单位列表「全员设为 LV 1 · EXP 99 · 移动≥8」与角色「状态」页「设为 LV 1 · EXP 99 · 移动≥8」按钮在保留原有等级/经验重置的基础上，会将当前移动力低于 8 的己方单位通过永久移动力加成补至 `8`（已 ≥ 8 的单位保持不变）；支持同路线镜像槽位同步及 `Ctrl+Z` / `Ctrl+Y` 撤销与重做。
- **「坐骑」页默认坐骑展示**：单位坐骑槽位为空时，骑乘/飞行兵种会在左侧列表直接显示对应的兵种默认坐骑（`马（兵种默认）`、`飞马（兵种默认）`、`巴乌（兵种默认）`、`欧鲁尼乌斯（兵种默认）`、`战象（兵种默认）`）；伊欧／亚历珊德拉在主资源池未持有专属坐骑且兵种兼容时，按 `Person.bin` 的 `自動騎乗` 推断显示「`罗西南（角色默认）`」/「`布克发拉斯（角色默认）`」（待游戏内确认），并在底部详情注明推断状态；徒步变体与非骑乘兵种继续显示 `—`。

### 修复 / Fixes
- **坐骑页统一前向装备解析**：`refresh_mounts()` 改用 `unit_entries.unit_gear()` 前向解析装备区，修复部分存档（如战象兵、特定章节存档）因尾标差异漏读坐骑槽、以及坐骑记录末尾恰好出现 `23 00` 时被旧解析器误判为空槽的问题。
- **「卸下坐骑」空操作提示优化**：选中仅使用默认坐骑或无坐骑的单位点击「卸下坐骑」时，直接提示「当前没有可卸下的配属坐骑。」，不再误报「已是该值：已卸下 … 的坐骑」。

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