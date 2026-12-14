# Mod 编辑器代码精简方案与进度（`feat/mod-bin-prototype`）

> 本文档保留在特性分支上，用于记录 Mod 工作台的分阶段精简规划、已完成进度与回归验证记录（合入 `main` 前按 `AGENTS.md` 约定仅留存于特性分支）。

## 一、背景与量化诊断

在提交 `83a606c` 基线上，Mod 工作台相关的 **20 个核心 Python 文件共 33,911 行**（另有 4 个测试文件共 8,256 行）：

- **底层编解码 / 合并 / 纹理引擎**（`gamedata_bin.py`、`msbt.py`、`mod_project.py`、`g0_plan.py`、`merge_adapters.py`、`game_assets.py`、`map_canvas.py`、`mod_tool.py`）：共约 **7,945 行**。以二进制格式解析、指针重定位、BNTX 纹理与三路合并算法为主，属于必要领域复杂度，**不做激进压缩**。
- **上层 4 个 Session 后端 + 5 个 UI 面板**（`item_config*`、`skill_config*`、`job_config*`、`person_config*`、`map_config*`）：共 **23,404 行**（占比 69%），存在明显重复与职责膨胀：
  1. **UI 层重复与交叉导入**：4 个同构搜索弹窗共 559 行导致 5 个 `*_ui.py` 间出现 8 处交叉导入；底部导出栏/脏状态/RomFS 选择/主题重绘重复约 460 行；异步 Treeview 缩略图加载与图标预览重复约 550 行。
  2. **后端导出/安全护栏重复且发生漂移**：`export_project`（`quick_ratio` 0.86–0.91）、`save_to_mod_dir`（0.79–0.88）、`export_romfs`（0.89）以及路径/inode/G0 守卫在 4 个 Session 中累计约 2,434 行，且各 Session 的安全策略已逐步分化（如 `job_config.py` 的新护栏未统一同步到其他 Session）。
  3. **巨型“上帝类”与重复目录加载**：`item_config.py`（3,600 行）同时承载道具/商店/抽奖/军团/特技/范围/加护；`person_config.py`（3,964 行，122 个方法）混杂 6 张 `.bin` 表、Face.arc/Spine 资产打包与三路导出；`item_name`/`skill_name`/`job_name`/`person_name` 在多个 Session 各自加载。
  4. **命令式 Tkinter 表单冗长**：多个 `_build_*_tab` 单函数超过 160–260 行，手工重复绑定控件与读写逻辑。

---

## 二、分阶段精简方案与当前进度

### 阶段 1：公共 UI 组件与面板基类抽离（✅ 已完成）

- [x] **1.1 统一搜索选择弹窗 & 解除跨 UI 导入**
  - 新增 `mod_ui_widgets.py`：实现 `SearchablePickerDialog` 基类及 4 个专用子类（`SimpleListPickerDialog`、`ItemPickerDialog`、`SkillPickerDialog`、`JobPickerDialog`），迁入 `parse_code_combo` / `format_code_combo`。
  - 5 个 `*_ui.py` 面板全部改为从 `mod_ui_widgets` 导入，**跨 UI 交叉导入从 8 处清零至 0 处**，同时保留原有对外导出名与测试契约（`map_config_ui.ItemPickerDialog`、`item_config_ui.SkillPickerDialog`、`person_config_ui.JobPickerDialog`、`job_config_ui._SimpleListPickerDialog`）。
- [x] **1.2 抽离编辑面板公共外壳、异步缩略图与图标预览**
  - 在 `mod_ui_widgets.py` 中新增：
    - `TreeThumbHydrator`：统一 Treeview 异步分批缩略图加载队列、缓存引用与 `destroy()` 自动定时器清理。
    - `draw_icon_backdrop` / `render_icon_preview`：统一道具/特技（及后续兵种图标）画布与提示标签渲染。
    - `BaseModEditorFrame`：统一 5 个编辑面板的定时器生命周期回收、Canvas 主题重绘（`_restyle_canvases`）、底部导出栏（`_build_export_bar`）、RomFS 选择（`_pick_romfs_dir_dialog`）及保存/补丁工程/RomFS 导出弹窗编排（`_run_save_to_mod` / `_run_export_project` / `_run_export_romfs`）。
  - 全部 5 个面板（`item_config_ui.py`、`skill_config_ui.py`、`person_config_ui.py`、`job_config_ui.py`、`map_config_ui.py`）迁移完成，累计 **`+284 / -1,207` 行（面板侧净减 923 行）**，顺手补齐了 `job_config_ui.py` 销毁时取消 `_filter_after_id` / `_raw_search_after_id` 的保护。

**阶段 1 验证记录（2026-12-14）：**
- AST 跨 UI 导入检查：`0` 交叉导入。
- 真实 Tk 环境冒烟：4 个弹窗筛选/`initial_value` 自动定位/清空/定时器销毁均通过；`ModViewerApp` 依次切换全部 5 个编辑模式 + `slate`/`light` 主题切换 + 导出回调与 `destroy()` 定时器清理均通过。
- 回归测试：`test_job_ref_phase0.py` + `test_person_and_merge.py::test_picker_close_cancels_pending_locate_callback` **17/17 通过（1 skipped）**。
- 已知环境限制：当前工作区未放置 `CNzh/`（原版 `.msbt.zst`），涉及原版 `Job.msbt.zst` / `Skill.msbt.zst` 的用例待补齐 `CNzh/` 后跑全量回归。

---

### 阶段 2：后端导出引擎、安全守卫与共享目录层（✅ 核心抽离完成）

- [x] **2.1 新增 `mod_session_base.py`（基础工具与路径/G0 守卫）**
  - 统一抽离 `sha256_bytes`、`file_sha256_hex`、`dir_fs_id`、`same_fs_entry`、`is_same_or_within_fs`、`backup_file`、`commit_staged_files_with_backup`、`find_msg_file`、`read_table_ids_cached`、`read_skill_keys`、`compress_msbt_bytes`/`compress_msbt_doc`/`decompress_zstd`。
  - 统一 `protected_roots`、`collect_file_inodes`、`ensure_not_protected_dir`、`ensure_not_vanilla_file` 与 `classify_g0_dir` / `detect_mod_pack_root` / `detect_g0_pack_root_loose` / `is_g0_target_dir`，消除 `item_config.py`、`job_config.py`、`person_config.py` 之间的安全守卫漂移。
- [x] **2.2 统一 G0 增量同步与三路导出公共管线**
  - 新增 `stage_g0_metadata`（统一 `.bin.plan` / `.msbt.zst.plan`、`resources.bin`、`resource-manifest.json` 校验与更新，并兼容 `enforce_native_compat` 原生 DLL 门控），取代 3 份重复的 G0 同步实现。
  - 新增 `plan_three_way_bin_patch`、`reconcile_first_export_arg_msg_baseline`、`arg_msg_states_equal`、`three_way_merge_arg_msgs`、`build_msbt_bytes_from_state`、`stage_spine_portraits`、`list_project_assets`、`build_updated_manifest`。
  - 4 个后端 Session 迁移完成（`item_config.py` `-194`、`job_config.py` `-319`、`person_config.py` `-245`、`map_config.py` `-20`，合计 **`+244 / -1,022` 行，Session 侧净减 778 行**；共享底层 `mod_session_base.py` 891 行）。
- [x] **2.3 共享目录/名称回退加载辅助**
  - 新增 `load_json_dict`、`load_msg_texts_mod_first`、`resolve_bin_mod_first`、`load_fallback_skills_map`、`load_fallback_items_map`、`load_fallback_persons_map`，取代 `job_config.py` / `person_config.py` 中的重复回退加载代码。
  - 后续深化项（可选）：待本地补齐 `CNzh/` 跑通全部 4 套全量单测后，可进一步将跨 Session 运行时目录缓存（`ModCatalog`）与 `item_config.py` 的 `tombstones` 工程导出继续收敛。

**阶段 2 验证记录（2026-12-14）：**
- 底层单元测试：编号原子备份/提交、`classify_g0_dir`（none/incomplete/complete）、原版/RomFS 目录与硬链接 inode 守卫、三路 `arg_msg` 合并均通过。
- 4 个 Session 端到端实测：`JobConfigSession`、`ItemConfigSession`、`PersonConfigSession`、`MapConfigSession` 的 `export_project`、`export_romfs`、`save_to_mod_dir`（普通目录 + 合成 G0 `resources.bin`/`resource-manifest.json` 包）全部通过。
- 已有回归套件：`test_job_ref_phase0.py`、路径保护与目录校验用例、`test_pid_fnv1_hash_and_serial_slots`、`test_picker_close_cancels_pending_locate_callback` **23/23 通过（4 skipped，因本地无 `myMod`）**。

---

### 阶段 3：拆分巨型文件与表单数据驱动（✅ 已完成）

- [x] **3.1 拆分 `item_config.py`（3,406 → 2,510 行）**
  - 将 `SKILL_RANGE_ZH`、`_BUILTIN_SKILL_ZH`、`CREST_CONDITION_MAP`、`_ARG_TAG_RE`、`_decode_arg_text`、`_has_cjk`、`format_help_preview`、`coerce_field_value` 及 `SkillSessionMixin`（含 `Skill.bin` / 攻击范围 / 神像加护的读写、克隆、引用检索、删除阻塞检查等全部特技会话逻辑）迁回 `skill_config.py`（`+906` 行，共 1,893 行）。
  - `ItemConfigSession` 改为继承 `skc.SkillSessionMixin`，并在 `item_config.py` 保留上述常量与辅助函数重导出以兼容现有调用与测试；`item_config.py` 变动 `+9 / -905`（净减 896 行）。
- [x] **3.2 拆分 `person_config.py`（3,719 → 3,284 行）**
  - 新增 `person_assets.py`（425 行），拆出 `FACE_ARC_RELS`、`SharedSpinePortraitError`、`_collect_unique_romfs_roots` 与 `PersonPortraitAssetMixin`（覆盖 `Face*.arc` 检索/回退/派生打包以及 Spine 2D 立绘校验、共享前缀拦截与导入流程）。
  - `PersonConfigSession` 改为继承 `PersonPortraitAssetMixin` 并保留 `SharedSpinePortraitError` 重导出；`person_config.py` 变动 `+2 / -437`（净减 435 行）。
- [x] **3.3 轻量声明式 UI 表单与原始字段助手**
  - 在 `mod_ui_widgets.py` 新增 `build_entry_grid`、`build_ref_and_raw_tab`、`filter_raw_fields_tree`（`+112 / -1`，共 1,060 行）。
  - 迁移 `item_config_ui.py`（`+16 / -81`，净减 65 行）、`skill_config_ui.py`（`+29 / -79`，净减 50 行）与 `person_config_ui.py`（`+2 / -14`，净减 12 行），3 个 UI 面板合计净减 127 行。

**阶段 3 验证记录（2026-12-15）：**
- 语法编译与依赖检查：全部 14 个核心 Mod 模块 `py_compile` 通过；AST 跨 UI 导入检查保持 `0` 交叉导入；`build_flag_names.py --check-labels` 通过。
- 后端拆分端到端实测：
  - `ItemConfigSession` / `SkillSessionMixin` 全部重导出恒等校验、`describe_skill`、`skill_row_status`、`find_skill_references`、`clone_skill_row` → `update_skill_row` → `export_project` / `export_romfs` → `delete_added_skill_row` → `revert_skill_row` 全部通过。
  - `PersonConfigSession` / `PersonPortraitAssetMixin` 的 `set_romfs_root`、`resolve_face_arc_fallback_fid`、`find_persons_using_face_prefix`、`detect_spine_dir_face_id`、共享前缀触发 `SharedSpinePortraitError`、新立绘导入及 `export_project`（生成补丁与 zstd 压缩 Spine 素材）全部通过。
- 真实 Tk GUI 冒烟：`ModViewerApp` 依次切换全部 5 个模式，实测 `item_edit`（80→2）、`skill_edit`（157→2，含延迟加载页签）、`person_edit`（143→1）原始字段过滤与清空恢复、`light`/`slate` 主题切换与 `destroy()` 清理均通过。
- 已有回归套件：`test_job_ref_phase0.py`、路径保护与目录校验用例、`test_pid_fnv1_hash_and_serial_slots`、`test_picker_close_cancels_pending_locate_callback` **20/20 运行通过（1 skipped，因本地无 `myMod`）**。

---

## 三、开发与验证速查

```bash
# 启动 Mod 工作台
.venv/bin/python mod_viewer.py

# 跑快速无 CNzh 依赖的回归测试
.venv/bin/python -m unittest -v test_job_ref_phase0.py test_person_and_merge.PersonAndMergeTests.test_picker_close_cancels_pending_locate_callback

# 补齐 CNzh/ 后跑全量测试
.venv/bin/python -m unittest discover -p "test_*.py"
```
