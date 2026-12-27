# FEFW Mod 工作台（Fortune's Weave Mod Workbench）

> **Beta 阶段提示 / Beta Status**：当前 Mod 编辑器与工作台仍处于 **Beta 测试阶段**。标有「推断」的字段及部分高阶编辑/合并功能尚未逐项完成游戏内实测，导出或合并前请备份原 Mod 目录并在游戏内验证。

**English:** A modding workbench (**currently in Beta**) for *Fire Emblem: Fortune's Weave*. It browses and
edits the game's data tables (`GameData/*.bin`), Chinese text and stage setups,
traces global references with shared-template edit/delete guards and controlled batch replacement,
merges two mods with conflict resolution and zero-write export preflight,
and exports the changes as a RomFS mod. Windows and Linux builds are on the
[Releases page](https://github.com/shawnvan/fefw-editor/releases) under `mod-v*`
tags. The interface is in Simplified Chinese. No game data is included: you point
the workbench at a RomFS dump of your own copy. This branch holds the Mod
Workbench only; the save editor lives on `main`.

《Fire Emblem: Fortune's Weave》的 Mod 制作工具：查看和修改游戏数据表
（`GameData/*.bin`）、简体中文文本与关卡配置，并把改动导出为可加载的 RomFS Mod。
基于 Python 与 Tkinter，界面为简体中文。

包内不含任何游戏数据，也不读写存档。所有比较和导出都以你自己解包的游戏
RomFS 为基准（下称「基线」）。本分支只包含 Mod 工作台，与 `main` 分支上的
简体中文版存档编辑器相互独立。

## 功能

| 编辑器 | 数据 | 可以做什么 |
|---|---|---|
| **道具与商店** | `Item.bin`、`Legion.bin`、`Skill.bin` 及其文本 | 查看并修改道具、武器、商店、抽奖与军团的数值和中文名称，查找某一道具在哪里被引用 |
| **特技与加护** | `Skill.bin`、`Skill.msbt.zst` | 编辑战技、特技与加护的参数、范围和文本 |
| **兵种与转职** | `Job.bin`、`Job.msbt.zst`、`Ride.msbt.zst`、`Growth.bin` | 九个页签：基础信息、能力与成长、武器与资质、技能与战技（含技能习得联动）、转职与限制、坐骑与移动（含 28 条坐骑编辑）、支援效果、外观与资源、全部字段与引用；支持兵种列表缩略图与批量修改 |
| **角色与立绘** | `Person`、`Growth`、`AssetTable`、`Profile`、`Reliance`、`Costume.bin` 及其文本 | 编辑角色数据，预览并导入立绘，新建或克隆角色 |
| **地图与关卡** | `BattleField.bin`、`Dispos/*.bin`、`Person.bin`、`Terrains/*.txt` | 查看战场与部署配置，编辑敌方强度、持有物与掉落，在地图画布上移动单位、移动或放置宝箱 |
| **全局引用与批量替换（Beta）** | 全量 `GameData/*.bin`、`Dispos/*.bin`、`HubDispos/*.bin`、`Msg/CNzh/*.msbt.zst` | 检索六类实体（`IID_`、`SID_`、`PID_`、`JID_`、`LID_`、`AID_`）及 MSBT 反向引用并跨编辑器精准跳转；对共享模板与共享文本提供编辑护栏、独立 Fork 与删前依赖拦截；支持受控批量替换 / 解除引用、配对字段联动、多会话原子提交与同名重复分组只读/导出保护 |
| **Mod 合并（Beta）** | `GameData/*.bin`、`Dispos/*.bin`、`Msg/CNzh/*.msbt.zst`、`Terrains/*.txt`、`Face*.arc.zst`、`Icon_*.arc.zst`、普通 RomFS 资源 | 可视化双 Mod 三路合并：支持字段级/结构级合并与普通资源整文件人工选边、跨文件引用完整性校验、合并方案保存与跨版本复用，以及导出前零写入预检、问题定位与最终差分预览 |

另有三个只读视图：**Mod 差分对比**逐表列出 Mod 相对基线的增、删、改，
**全量数据浏览**打开全部 `GameData/*.bin`，**地形与宝箱**浏览各地形文件。

- 编辑器之间可以跳转，例如从兵种打开它引用的特技、道具或角色。
- 游戏内的图标与立绘直接从基线解码显示；解不出来时回退到自带的 112 张角色头像。
- 浅色 / 深色主题与字号可调，设置保存在用户主目录的 `.fefw_mod_viewer_settings.json`。

## 下载

| 文件 | 适用 |
|---|---|
| **FEFW-Mod-Workbench-…-windows.zip** | Windows，无需 Python。解压后运行 `FEFW Mod Workbench.exe`。 |
| **FEFW-Mod-Workbench-…-linux-x86_64.tar.gz** | Linux x86-64（glibc 2.35 及以上：Arch、Fedora、Debian 12、Ubuntu 22.04 及更新的版本），无需 Python。解压后运行 `./fefw-mod-workbench`。 |
| FEFW-Mod-Workbench-…-source.zip | macOS 或其他平台，需要 Python 3.10 及以上，见[从源码运行](#从源码运行)。 |

`.exe` 没有代码签名，Windows SmartScreen 可能提示「Windows 已保护你的电脑」，
点「更多信息 → 仍要运行」即可。部分杀毒软件会误报 PyInstaller 打包的程序，
不放心时可以改用源码包，两者是同一个程序。

## 快速上手

1. **准备基线。** 解包你自己持有的游戏，得到 RomFS 目录，至少要包含 `GameData/`。
   带上 `Msg/`（中文名称取自 `Msg/CNzh`）和 `Layout/`（游戏内图标与立绘）时信息最完整。
2. **启动并选择基线。** 点击右上角「切换基线…」，选择 RomFS 目录，也可以直接选其中的
   `GameData/`。只选了 `GameData/` 时，可以用编辑器里的「指定 RomFS…」另行指定完整的
   RomFS 目录，用来显示图标和立绘。
3. **选择 Mod 目录（可选）。** 点击「切换 Mod…」选择要继续编辑的 Mod，支持 `romfs/`、
   `g0-data/` 和 `GameData/` 三种目录结构。不选也可以，这时以原版数据为基础编辑，
   用「导出 romfs/ Mod…」保存。
4. **编辑。** 在左侧选择要编辑的数据。含义靠推测得出、尚未实测的字段标有「推断」。
5. **导出。** 每个编辑器底部都有下面三个按钮。

## 导出

| 按钮 | 做什么 | 适合 |
|---|---|---|
| **保存回当前 Mod 目录…** | 把改动的 `.bin` 和文本写回当前加载的 Mod 目录，覆盖前保留 `.bak`、`.bak1`… 备份 | 继续迭代一个已有的 Mod |
| **导出 romfs/ Mod…** | 在所选目录下生成完整的 `romfs/`，作为 RomFS Mod 加载 | 产出能在游戏里使用的 Mod |
| **保存补丁工程…** | 把改动存成结构化的 JSON 补丁工程，之后可以用 `mod_tool.py build` 重新套用到另一份原版数据上 | 备份、版本管理、换游戏版本后重建 |
| **保存全部 / 统一导出 RomFS…**（顶部工具栏） | 汇总各编辑页的未保存改动，执行跨页校验、三路合并与原子写入回滚保护（G0 增量 Mod 会提示沿用各页原有导出） | 同时修改多张表后一次保存或导出 |

补丁工程的结构：

```
<工程目录>/
  mod.json                       清单：名称、版本、文本语言、素材文件
  patches/gamedata/*.patch.json  各数据表的结构化差异
  patches/msg/<语言>/*.json      文本差异
  patches/terrains/*.json        地形差异
  templates/Msg/<语言>/          新增文本文件用的模板
  assets/romfs/                  二进制素材
```

写入是原子的：先写临时文件再替换，失败时回滚。工作台拒绝向基线目录写入。
Mod 目录是 G0 格式（含 `resources.bin` 和 `resource-manifest.json`）时，
保存回 Mod 目录会同步生成 `.bin.plan` / `.msbt.zst.plan`。

## 命令行

```sh
python mod_viewer.py [--vanilla 目录] [--mod 目录] [--mode 模式]
```

`--mode` 可以取 `ref_query`、`item_edit`、`skill_edit`、`job_edit`、`person_edit`、`map_edit`、
`merge`、`diff`、`browse`、`terrain`，启动后直接进入该视图。

`mod_tool.py` 是同样功能的命令行版本，适合写脚本：

```sh
python mod_tool.py diff <原版GameData目录> <Mod的GameData目录> [--out <输出目录>]
python mod_tool.py inspect <bin文件> [--table 表名] [--key 行键]
python mod_tool.py verify <bin文件或目录>...
python mod_tool.py extract <原版目录> <Mod目录> <工程目录> [--name <Mod名称>]
python mod_tool.py build <原版目录> <工程目录> <输出romfs目录>
python mod_tool.py map-list <原版目录> [--search <文本>]
python mod_tool.py map-preset <原版目录> <输出romfs目录> [选项]
python mod_tool.py item-list <原版目录> [--mod 目录] [--search <文本>]
python mod_tool.py item-show <原版目录> <道具ID> [--mod 目录]
```

`python mod_tool.py <子命令> --help` 列出该子命令的全部参数。

## 从源码运行

需要 **Python 3.10 或更高版本**，并带有 Tkinter。发布版使用 3.12 构建。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python mod_viewer.py
```

Windows：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe mod_viewer.py
```

依赖装好以后，Windows 上也可以双击 `FEFW Mod Workbench.bat` 启动。
`zstandard` 用来读取压缩的文本和贴图；Pillow 与 texture2ddecoder 用来解码游戏内
图标与立绘，缺少这两个时工作台照样能运行，只是显示自带的头像。

## 重建名称表

工作台自带的名称表来自游戏自己的文本。要为别的游戏版本重建它们，
让脚本指向你自己解包的 RomFS 目录：

```sh
python build_item_names.py <RomFS 目录>
python build_unit_names.py <RomFS 目录>
python build_skill_ids.py <RomFS 目录>
python build_chinese_names.py <RomFS 目录> <简体中文语言文件夹名>
```

最后一个参数填 `Msg` 下简体中文文件夹的实际名字。`build_chinese_names.py`
同时写出 `chinese_names_report.csv`，逐个列出匹配到的 ID 与名称。
译名及其出处在 [docs/中文名称对照.md](docs/中文名称对照.md)。

## 文件

| 文件 | 用途 |
|---|---|
| `mod_viewer.py` | 工作台主窗口 |
| `item_config*.py`、`skill_config*.py`、`job_config*.py`、`person_config*.py`、`map_config*.py`、`map_canvas.py` | 五个编辑器的数据逻辑与界面 |
| `gamedata_bin.py`、`gamedata_verify.py`、`msbt.py`、`g0_plan.py`、`merge_adapters.py` | `.bin` 解析/回写与独立校验、文本文件处理、G0 计划文件与三路合并 |
| `game_assets.py`、`person_assets.py` | 游戏贴图与立绘的解码、预览和打包 |
| `mod_global_save.py` | 全局保存与统一 RomFS 导出、跨编辑页校验与回滚保护 |
| `mod_ref_index.py`、`mod_ref_guard.py`、`mod_ref_replace.py`、`mod_ref_ui.py` | 全局反向引用索引、共享模板/文本护栏与删前依赖拦截、受控批量替换/解除引擎及对应界面弹窗 |
| `mod_merge.py`、`mod_merge_*.py` | 分层双 Mod 合并引擎（模型/诊断/指纹/输入/校验/分析/导出与各格式引擎）、方案复用、导出前预检、最终差分预览与合并界面 |
| `mod_project.py`、`mod_session_base.py`、`mod_ui_theme.py`、`mod_ui_widgets.py` | 补丁工程、原子写入与备份、通用界面组件 |
| `mod_tool.py` | 命令行工具 |
| `fefw_schema.py`、`fefw_core.py` | 跨表引用与托管表静态定义、ID 哈希与基础工具 |
| `*_ids.json`、`chinese_names.json`、`ride_details.json` | 道具、单位、兵种、特技的 ID 表，中文名称和坐骑详情 |
| `build_*.py` | 从游戏文本重建名称表 |
| `icons/` | 自带的角色头像与程序图标，见 [icons/README.md](icons/README.md) |
| `.github/workflows/` | 源码检查与发布打包 |

## 已知限制

- **工作台目前仍处于 Beta 测试阶段**。标有「推断」的字段是推测出来的，没有经过游戏内验证；
  其余改动与合并结果也大多没有逐项在游戏里实测过。
- 新建或克隆的角色需要在游戏里验证。立绘使用 Spine 素材，导入时会校验其结构。
- 文本编辑与合并针对简体中文（`Msg/CNzh`）。
- 导出或合并前请备份 Mod 目录，并在游戏里实测结果。

## 发布新版本

1. 修改 `mod_viewer.py` 里的 `__version__`（例如 `"0.1.0"`），按同一版本更新
   `.github/release-mod-notes.md`，提交并推送到本分支。
2. 推送同名的 `mod-v` 标签：`git tag mod-v0.1.0 && git push origin mod-v0.1.0`。

工作流（[.github/workflows/release-mod.yml](.github/workflows/release-mod.yml)）
会检查标签与 `__version__` 一致，用 PyInstaller 构建 Windows `.exe` 和 Linux
二进制，连同 README、文档和源码包发布到 Releases 页面。以 `-draft` 结尾的标签
（如 `mod-v0.1.0-draft`）走同样的构建，但只生成草稿，可以先检查安装包再发布。

## 免责声明

非官方工具，通过研究游戏数据格式制作，与 Nintendo 及游戏的开发商、发行商无关。
不提供任何担保：修改后的数据可能让游戏异常。请只对自己持有的游戏副本制作 Mod，
并在导出前备份。游戏名称、角色与图标归其各自权利人所有。
