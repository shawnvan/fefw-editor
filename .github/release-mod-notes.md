## Mod 工作台 v0.1.0 更新内容 / What's New

Mod 工作台（Fortune's Weave Mod Workbench）的第一个公开版本：查看和修改
《Fire Emblem: Fortune's Weave》的游戏数据表、中文文本与关卡配置，
并把改动导出为可加载的 RomFS Mod。

安装包不含任何游戏数据，也不读写存档；使用时以你自己解包的游戏 RomFS 为基线。
本仓库的 `main` 分支是简体中文版存档编辑器，Mod 工作台是与它相互独立的另一个工具。

### 功能 / Features

- **道具与商店**：查看并修改道具、武器、商店、抽奖与军团的数值和中文名称（`Item.bin`、`Legion.bin`），查找引用。
- **特技与加护**：编辑战技、特技与加护的参数、范围和文本（`Skill.bin`）。
- **兵种与转职**：九个页签，覆盖基础信息、能力与成长、武器与资质、技能与战技（含 `Growth.bin` 技能习得联动）、转职与限制、坐骑与移动（含 28 条 `乗り物` 编辑）、支援效果、外观与资源及全部字段引用，支持批量修改（`Job.bin`、`Job.msbt.zst`、`Ride.msbt.zst`）。
- **角色与立绘**：编辑 `Person`、`Growth`、`AssetTable` 等角色数据，预览并导入立绘，新建或克隆角色。
- **地图与关卡**：查看战场与部署配置，编辑敌方强度、持有物与掉落，在地图画布上移动单位、移动或放置宝箱。
- **Mod 差分对比、全量数据浏览、地形与宝箱**：三个只读视图。
- **三种导出**：保存回当前 Mod 目录（自动保留 `.bak` 备份）、导出完整的 `romfs/`、保存为可重建的 JSON 补丁工程。
- **游戏内图标与立绘**：直接从你的游戏数据解码显示，解不出来时回退到自带的 112 张角色头像。

### 使用 / Usage

1. 解压后运行 `FEFW Mod Workbench.exe`（Windows）或 `./fefw-mod-workbench`（Linux）。
2. 点击右上角「切换基线…」，选择游戏原版 RomFS 的解包目录（含 `GameData/`、`Msg/`、`Layout/`）。
   只选了 `GameData/` 时，可以用编辑器里的「指定 RomFS…」另行指定完整 RomFS 目录来显示图标和立绘。
3. 需要继续编辑已有 Mod 时，点击「切换 Mod…」选择它；支持 `romfs/`、`g0-data/` 和 `GameData/` 三种目录结构。
4. 在左侧选择要编辑的数据，完成后用编辑器底部的导出按钮保存。

完整的用法说明（导出方式、补丁工程结构、命令行工具、从源码运行）见安装包里的 `README.md`。

### 注意 / Notes

- 工作台还处于早期阶段。标有「推断」的字段没有经过游戏内验证，其余改动也大多没有逐项实测。
- 导出前请备份 Mod 目录，并在游戏里实测结果。

## Download

| File | For |
|---|---|
| **FEFW-Mod-Workbench-…-windows.zip** | Windows — no Python needed. Unzip anywhere and run `FEFW Mod Workbench.exe`. |
| **FEFW-Mod-Workbench-…-linux-x86_64.tar.gz** | Linux (glibc 2.35+: Arch, Fedora, Debian 12, Ubuntu 22.04 and newer) — no Python needed. Extract and run `./fefw-mod-workbench`. |
| FEFW-Mod-Workbench-…-source.zip | macOS / anyone with Python 3.10+: `pip install -r requirements.txt`, then `python mod_viewer.py`. |

The interface is in Simplified Chinese. No game data is included: on first start use
**切换基线…** to pick your own extracted game dump (the original `GameData/`, `Msg/`
and `Layout/` folders). `README.md` in each package has the full usage notes.

The `.exe` isn't code-signed, so Windows SmartScreen may say "Windows protected
your PC" — click *More info → Run anyway*. Some antivirus tools also flag
PyInstaller-built programs by mistake; the source zip is the same program if
you'd rather run it with Python.
