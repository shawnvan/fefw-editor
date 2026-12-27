## Mod 工作台 v0.3.1-beta 更新内容 / What's New

> **Beta 阶段说明 / Beta Notice**：Mod 编辑器与 Mod 工作台（Fortune's Weave Mod Workbench）**目前仍处于 Beta 测试阶段（still in Beta）**。全局引用索引、共享模板 Fork 与删前依赖拦截、受控批量替换/解除引用，以及双 Mod 合并和界面上标有「推断」的字段，大多尚未逐项在游戏内完成实测；请在导出、批量替换或合并前务必备份原 Mod 目录，并在游戏内验证最终结果。

本版本为 **v0.3.0-beta 之后的架构模块化与稳定性维护版本**：聚焦双 Mod 合并引擎分层无环拆分、跨表引用静态定义与独立 `.bin` 校验器抽离，以及基础工具统一与模块依赖解耦；所有既有编辑、全局引用、批量替换与合并功能及保存方案文件保持兼容。

安装包不含任何游戏数据，也不读写存档；使用时以你自己解包的游戏 RomFS 为基线。
本仓库的 `main` 分支是简体中文版存档编辑器，Mod 工作台是与它相互独立的另一个工具。

### v0.3.1-beta 更新内容 / What's New in v0.3.1-beta

- **双 Mod 合并引擎分层模块化重构**：将原单体合并模块拆分为模型（`mod_merge_models.py`）、诊断（`mod_merge_diagnostics.py`）、语义指纹（`mod_merge_fingerprint.py`）、输入探测（`mod_merge_inputs.py`）、独立校验（`mod_merge_validate.py`）、分析（`mod_merge_analyze.py`）与导出（`mod_merge_export.py`）7 个职责清晰的无环子模块，由 `mod_merge.py` 保留薄兼容门面；既有外部调用与合并方案 `.json` 文件保持跨版本双向兼容。
- **跨表引用规则与独立校验抽离**：建立 `fefw_schema.py` 统一维护跨表引用与托管表静态定义，独立 `gamedata_verify.py` 提供 `.bin` 字节级校验，统一 `fefw_core.py` 哈希与基础工具，并解除核心模块与引用/合并子系统之间的反向与循环依赖，提升可维护性与模块加载稳定性。
- **打包清单与架构守卫同步**：同步更新源码检查与双平台发布打包清单（覆盖全部新增模块），补充模块分层、运行时类型解析与打包清单一致性守卫，确保既有功能行为不变。

### 既有功能 / Core Features (v0.3.0-beta, v0.2.x & v0.1.0)

- **全局引用查询与跨编辑器精准跳转（v0.3.0-beta）**：
  - 新增只读三层叠加索引引擎（`内存脏会话 > Mod 磁盘 > 原版基线`，支持 RomFS 与 G0 布局），覆盖全部可解析 `GameData/*.bin`、`Dispos/*.bin`、`HubDispos/*.bin` 与核心 `Msg/CNzh/*.msbt.zst`，安全跳过损坏/非表文件并记录跳过列表。
  - 支持 `IID_`、`SID_`、`PID_`、`JID_`、`LID_`、`AID_` 六类实体及 MSBT 键反向引用检索、`Growth.bin` 无前缀 token 识别、`AID_` 二跳关联与精确词边界匹配；提供异步取消、单文件增量刷新、独立悬浮引用窗口与跨编辑器精准跳转。
- **共享模板护栏、Fork 与删前依赖拦截（v0.3.0-beta）**：
  - 对被多个条目共用的模板数据（商店、抽奖池、技能范围、角色成长表、技能习得组、支援效果等）及共享 MSBT 文本键提供编辑前风险提示、按需独立 Fork 与失败原子回滚。
  - 在删除道具、特技、角色前自动检查全量托管引用并阻断悬空引用，同时在「保存全部」与「统一导出 RomFS…」阶段执行同一套最终态删除依赖校验。
  - 强化缓存与磁盘新鲜度判定（同大小同 mtime 覆盖也能触发失效重扫），避免旧快照放行不安全修改或删除。
- **受控批量替换与解除引用闭环（v0.3.0-beta）**：
  - 新增无头引擎 `mod_ref_replace.py` 与 `BatchReplaceDialog`（接入全局引用查询页与删除依赖弹窗双入口），仅在内存中修改、不直接写盘，并复用 G0 增量 Mod 与未应用草稿门禁。
  - 基于声明式 `REPLACEABLE_FIELDS` 白名单与 5 种有效 `BinFile` 源对齐策略（阻断与磁盘不一致的过期干净会话），强制校验替换目标存在于当前有效引用快照且实体类型精确一致；从实时 `BinFile` 读取完整未截断原始值，绝不从预览字符串反推写回。
  - 完整处理四组材料数量联动清零（道具修理/錬成、特技強化/伝授）、商店 `交換対象`/`交換個数` 保序替换与配对移除、配置表 `アイテムk`/`落下k` 清零配对、二维 `data[,]` 空子组裁剪、`Growth.bin` 类别与白名单用途校验（支持白魔法ライブ/リカバー），以及同行 `remove_row` 包含禁用联动与删除后 `row.idx` 重排。
  - 支持两阶段懒加载重绑定（`V1 -> 懒加载 -> V2` 全局漂移检测与逐字段稳定重绑）、`Person.bin` 双会话 7 种三路协调、6 阶段原子提交与局部失败全量回滚，以及提交后隔离式编辑器/索引刷新与只读扫描警告提示。
  - 打通「先批量解除引用 → 再删除实体 → `Save All` 落盘」完整闭环；针对特殊 Mod 中同名重复分组补充了安全差异比较（防止 dirty 漏判与保存丢失）、歧义跳转阻断、普通编辑器只读保护（含搜索过滤后保持只读）及原版同名组统一导出掩盖阻断。

- **构建原子替换与兼容性加固（v0.2.2-beta）**：
  - `build_mod()` 同级临时目录构建、全量磁盘回读校验（含严格单帧 Zstd 与 MSBT 字节/语义核验）、双向路径/符号链接重叠保护与 `mkstemp` 排他临时文件提交/回滚。
  - 技能图标校验补齐 `Icon_System.arc.zst` 与 `^q` 后缀回退（损坏覆盖严格阻断）；单边/一致新增 MSBT 的辅助区段兼容告警透传；补齐道具、特技、角色、地图四编辑器未应用草稿保护与跨页/快捷操作防丢稿。

- **普通 RomFS 资源冲突整文件人工选边（v0.2.1-beta）**：
  - 支持对普通资源文件的内容冲突按整文件进行三选一人工决策（采用 Mod A / 采用 Mod B / 恢复原版或放弃新增），完整复用方案保存与跨版本复用、批量操作、撤销、预检定位与正式导出链路。
  - 复用扫描摘要防 TOCTOU 篡改，在正式导出阶段独立回读核对暂存文件与自动复制结果；超长或含控制字符路径转为文件级阻断，不影响其他正常文件分析。
- **导出前最终差分预览（v0.2.1-beta）**：
  - 复用同一次零写入内存预检构建结果生成不可变轻量快照，在预检报告窗口新增「最终差分」页签及快捷入口，零额外构建、零暂存写入。
  - 按文件汇总写出数、总字节以及新增 / 修改 / 恢复原版 / 放弃新增 / 未变数量，区分「成功空集（0 文件 0 B）」与「预检未通过」；支持动作筛选、默认折叠未变项与路径 / 文件名 / SHA-256 搜索。
  - 详情页展示完整 64 位原版与输出 SHA-256、整文件复用或混合重建来源（包含部分 `BASE` 并存与 `Person.bin` 实际通行编号重排）、关联自动合并项与冲突决策，支持单/多冲突精准定位（不默认猜第一项）。
  - 改选、批量、撤销、重新预检或取消后自动标记过期并清空禁用旧详情、旧定位与各处复制入口；预检摘要与报告统一将 `reverted_paths` 表述为「省略写出」并细分「恢复原版」与「放弃新增」。

- **全局保存与统一 RomFS 导出**：顶部工具栏新增「保存全部」与「统一导出 RomFS…」，支持跨编辑页统一校验、三路合并、原子写入与回滚保护；加载 G0 增量 Mod 时会自动提示沿用各编辑页原有导出入口。
- **双 Mod 可视化合并工作台（Mod 合并，Beta）**：
  - **BIN 数据表字段级与结构级三路合并**：支持常见 `GameData/*.bin` 自动合并、冲突人工三选一（Mod A / Mod B / 原版）、行增删与角色通行编号重排等结构性冲突处理，以及跨文件引用完整性校验。
  - **MSBT 简体中文文本合并**：按标签（Label）粒度进行三路合并与无损回读核验。
  - **地形、头像与图标资源包合并**：支持 `Terrains/*.txt` 坐标级合并、`Face*.arc.zst` 头像贴图级合并、`Icon_*.arc.zst` 道具/技能/兵种图标贴图级合并。
  - **Dispos 关卡出击配置合并**：支持 `Dispos/*.bin` 按单位身份、装备槽与 AI 行为三路合并及独立回读验证。
  - **合并方案保存与跨版本复用**：支持导出/导入 `.json` 合并方案，保留并在后续版本中增量复用冲突决策，内置路径保护与原子写入。
  - **导出前预检与问题定位**：导出前可在内存中执行零写入全量预检（复用正式导出核心构建与内容校验），通过双页签报告查看完整问题与警告，支持关键字筛选、复制报告及一键定位到对应文件/冲突行；统一阻断大小写/Unicode（NFC + casefold）等价路径冲突、文件与目录同名冲突、非法顶层 `romfs` 结构与输入漂移，并在正式交付前校验暂存目录物理文件清单与 inode 唯一性。

### 既有功能 / Core Editors

- **道具与商店**：查看并修改道具、武器、商店、抽奖与军团的数值和中文名称（`Item.bin`、`Legion.bin`），查找引用。
- **特技与加护**：编辑战技、特技与加护的参数、范围和文本（`Skill.bin`）。
- **兵种与转职**：九个页签，覆盖基础信息、能力与成长、武器与资质、技能与战技（含 `Growth.bin` 技能习得联动）、转职与限制、坐骑与移动（含 28 条 `乗り物` 编辑）、支援效果、外观与资源及全部字段引用，支持批量修改（`Job.bin`、`Job.msbt.zst`、`Ride.msbt.zst`）。
- **角色与立绘**：编辑 `Person`、`Growth`、`AssetTable` 等角色数据，预览并导入立绘，新建或克隆角色。
- **地图与关卡**：查看战场与部署配置，编辑敌方强度、持有物与掉落，在地图画布上移动单位、移动或放置宝箱。
- **只读视图**：Mod 差分对比、全量数据浏览、地形与宝箱。
- **游戏内图标与立绘**：直接从你的游戏数据解码显示，解不出来时回退到自带的 112 张角色头像。

### 使用 / Usage

1. 解压后运行 `FEFW Mod Workbench.exe`（Windows）或 `./fefw-mod-workbench`（Linux）。
2. 点击右上角「切换基线…」，选择游戏原版 RomFS 的解包目录（含 `GameData/`、`Msg/`、`Layout/`）。
   只选了 `GameData/` 时，可以用编辑器里的「指定 RomFS…」另行指定完整 RomFS 目录来显示图标和立绘。
3. 需要继续编辑已有 Mod 时，点击「切换 Mod…」选择它；支持 `romfs/`、`g0-data/` 和 `GameData/` 三种目录结构。
4. 在左侧选择要编辑的数据，完成后使用编辑器底部保存按钮或顶部「保存全部」/「统一导出 RomFS…」导出；需要合并两个 Mod 时切换到「Mod 合并」视图，建议在正式导出前先运行「预检」。

完整的用法说明（导出方式、补丁工程结构、命令行工具、从源码运行）见安装包里的 `README.md`。

### 注意 / Notes

- **当前版本仍为 Beta 阶段**，请勿直接覆盖唯一一份原始 Mod 文件。标有「推断」的字段没有经过游戏内验证，其余改动与合并结果也大多尚未逐项在游戏内实测。
- 导出或合并前请备份 Mod 目录，并在游戏里实测结果；如遇异常，欢迎附带预检报告（若有）与复现步骤提交 Issue。

## Download (Beta Pre-release)

| File | For |
|---|---|
| **FEFW-Mod-Workbench-…-windows.zip** | Windows — no Python needed. Unzip anywhere and run `FEFW Mod Workbench.exe`. |
| **FEFW-Mod-Workbench-…-linux-x86_64.tar.gz** | Linux (glibc 2.35+: Arch, Fedora, Debian 12, Ubuntu 22.04 and newer) — no Python needed. Extract and run `./fefw-mod-workbench`. |
| FEFW-Mod-Workbench-…-source.zip | macOS / anyone with Python 3.10+: `pip install -r requirements.txt`, then `python mod_viewer.py`. |

**Beta notice:** The Mod Editor / Workbench is **still in Beta**. **v0.3.1-beta** is an architecture and maintainability release following v0.3.0-beta: it splits the monolithic two-mod merge engine into 7 acyclic, layered submodules (`models`, `diagnostics`, `fingerprint`, `inputs`, `validate`, `analyze`, `export`) behind a thin compatibility facade, centralizes cross-table reference and managed-table definitions in `fefw_schema.py`, extracts the standalone `.bin` byte verifier (`gamedata_verify.py`), unifies core hash helpers, and keeps CI/release bundles and saved merge plan JSON files fully backward compatible. All existing editors, Global Reference (Phases 1–3), controlled batch replace / unlink, and merge workflows remain intact. Back up your mods before exporting, replacing, or merging, and verify results in game.

The interface is in Simplified Chinese. No game data is included: on first start use
**切换基线…** to pick your own extracted game dump (the original `GameData/`, `Msg/`
and `Layout/` folders). `README.md` in each package has the full usage notes.

The `.exe` isn't code-signed, so Windows SmartScreen may say "Windows protected
your PC" — click *More info → Run anyway*. Some antivirus tools also flag
PyInstaller-built programs by mistake; the source zip is the same program if
you'd rather run it with Python.
