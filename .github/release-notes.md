## v1.4.8 更新内容 / What's New

### 新增与改进 / Features & Improvements
- **单位快捷重置扩展至「移动≥8」**：单位列表「全员设为 LV 1 · EXP 99 · 移动≥8」与角色「状态」页「设为 LV 1 · EXP 99 · 移动≥8」按钮在保留原有等级/经验重置的基础上，会将当前移动力低于 8 的己方单位通过永久移动力加成补至 `8`（已 ≥ 8 的单位保持不变）；支持同路线镜像槽位同步及 `Ctrl+Z` / `Ctrl+Y` 撤销与重做。
- **「坐骑」页默认坐骑展示与坐骑表接入**：单位坐骑槽位为空时，骑乘/飞行兵种会在左侧列表直接显示对应的兵种默认坐骑（`马（兵种默认）`、`飞马（兵种默认）`、`巴乌（兵种默认）`、`欧鲁尼乌斯（兵种默认）`、`战象（兵种默认）`）；伊欧／亚历珊德拉在主资源池未持有专属坐骑且兵种兼容时，按 `Person.bin` 的 `自動騎乗` 推断显示「`罗西南（角色默认）`」/「`布克发拉斯（角色默认）`」（待游戏内确认），并在底部详情注明推断状态。同时同步接入游戏坐骑名称表 `ride_names.json`（已纳入打包）与骑乘好感度编辑（20 点/级）。
- **同步上游最新功能与中文本地化适配**：
  - **单位与道具袋**：单位列表支持显示并恢复经典模式「（已退场）」角色，状态页新增「成长随机种子」只读显示与「按等级 +1（匹配等级）」按钮；物品与道具袋支持从目录拖拽添加，道具袋支持按「类型」多选批量添加（取最高锻造阶）；每个存档槽位最多保留原始 `.bak` 与最近 9 个编号备份；新增「地图随机数」只读页面（X, Y, Z, W）。
  - **兵种、加护与伟业录**：兵种页新增「精通所需 EXP」列、按考试技能分组的兵种勾选弹窗、「满精通 EXP」/「满熟练 EXP」及显示当前兵种；加护页新增「下级所需经验」列；伟业录扩展至 418 项里程碑并支持在页头直接编辑「因果碎片」，第一部路线伟业标为只读保护。

### 修复与性能优化 / Fixes & Performance
- **页签切换与扫描性能优化**：主页面 `_PageStack` 改用延迟 `place()` 挂载与焦点保护，「单位」子页签改用轻量 `_TabbedStack` 替换 `ttk.Notebook` 消除重映射卡顿；打开或修改存档后对非当前页采用延迟刷新（`_defer_pages` / `_flush_stale_page`），缓存单位头像并复用 `_core_cache` 标志表与对象树缓存；在 `fefw_core.py` 中使用预编译正则加速 `_scan_flag_maps()` 扫描。
- **坐骑页统一前向装备解析**：`refresh_mounts()` 改用 `unit_entries.unit_gear()` 前向解析装备区，修复部分存档（如战象兵、特定章节存档）因尾标差异漏读坐骑槽、以及坐骑记录末尾恰好出现 `23 00` 时被旧解析器误判为空槽的问题。
- **「卸下坐骑」与编辑细节修复**：选中仅使用默认坐骑或无坐骑的单位点击「卸下坐骑」时直接提示「当前没有可卸下的配属坐骑。」；未产生实际改动的字段提交不再生成空撤销步骤；修复退出窗口时挂起回调的竞态问题，安全移除军团槽位（保留其余槽位位置）并支持不可堆叠消耗品每件独立占槽。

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