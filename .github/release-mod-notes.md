## Mod 工作台 mod-v0.1.0 更新内容 / What's New

Mod 工作台（Mod Workbench）的首个打包版本。它是与存档编辑器相互独立的工具：
查看和修改游戏数据表（`GameData/*.bin`）、文本与关卡配置，并把改动导出为可加载的 RomFS Mod。
安装包不含任何游戏数据，使用时需要选择自己游戏解包出的原版目录作为基线。

### 功能 / Features

- **道具与商店 / 特技与加护**：查看并编辑 `Item.bin`、`Skill.bin` 的数值与中文文本。
- **兵种与转职**：编辑 `Job.bin` 的能力、武器资质、技能、转职限制与坐骑；未实测的字段标注为「推断」。
- **角色与立绘**：编辑 `Person` / `Growth` / `AssetTable` 等角色数据，预览游戏内立绘，新建或克隆角色。
- **地图与关卡**：查看战场与部署（`Dispos`）配置，在地图画布上移动单位、移动或放置宝箱。
- **Mod 差分对比 / 全量数据浏览 / 地形与宝箱**：对比 Mod 与原版的差异，只读浏览全部数据表与地形。
- **导出**：每个编辑器底部的「保存回当前 Mod 目录…」「保存补丁工程…」「导出 romfs/ Mod…」；写入前保留 `.bak` 备份。

### 使用 / Usage

1. 解压后运行 `FEFW Mod Workbench.exe`（Windows）或 `./fefw-mod-workbench`（Linux）。
2. 点击右上角「切换基线…」，选择游戏原版 RomFS 的解包目录（含 `GameData/`、`Msg/`、`Layout/`）。
   若只选择了 `GameData/` 目录，游戏内图标与立绘可用编辑器里的「指定 RomFS…」另行指定完整 RomFS 目录。
3. 在左侧选择要编辑的数据，完成后用底部的导出按钮保存。

工作台仍处于早期阶段，部分行为尚未在游戏内验证；导出前请备份 Mod 目录，并在游戏中实测。

## Download

| File | For |
|---|---|
| **FEFW-Mod-Workbench-…-windows.zip** | Windows — no Python needed. Unzip anywhere and run `FEFW Mod Workbench.exe`. |
| **FEFW-Mod-Workbench-…-linux-x86_64.tar.gz** | Linux (glibc 2.35+: Arch, Fedora, Debian 12, Ubuntu 22.04 and newer) — no Python needed. Extract and run `./fefw-mod-workbench`. |
| FEFW-Mod-Workbench-…-source.zip | macOS / anyone with Python 3.10+: `pip install -r requirements.txt`, then `python mod_viewer.py`. |

No game data is included. On first start use **切换基线…** to pick your own extracted
game dump (the original `GameData/`, `Msg/` and `Layout/` folders). **指定 RomFS…**
points the in-game icons and portraits at a full RomFS folder if the baseline is only `GameData/`.

The `.exe` isn't code-signed, so Windows SmartScreen may say "Windows protected
your PC" — click *More info → Run anyway*. Some antivirus tools also flag
PyInstaller-built programs by mistake; the source zip is the same program if
you'd rather run it with Python.

The Mod Workbench is still early and some edits have not been checked in game.
Back up your mod folder before exporting, and test the result in game.

Theme, font size and the asset folder are saved in your home folder as
`.fefw_mod_viewer_settings.json`, so the program itself can live anywhere.
