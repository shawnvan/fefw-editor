# Fortune's Weave Save Editor

本项目是 [Antiadvocate/fefw-editor](https://github.com/Antiadvocate/fefw-editor)
的简体中文增强版（已同步上游最新更新），用于编辑 Eden 模拟器中的
**Fire Emblem: Fortune's Weave** 存档。上游提供存档读写和编辑功能，
这个 Fork 补充了中文界面、游戏术语和道具详情。

## 简体中文增强版

- **简体中文界面与游戏术语**。单位、持有物品、道具袋、兵种、支援、剧情进度等页面均提供中文界面。
  角色、道具、战技、特技和地点名称优先采用可匹配的官方简体中文游戏文本。
  道具目录支持按中文、英文、日文或道具编号查找；
  「标记」可按需显示英文名和原始键名。
- **武器数值、战技和锻造预览**。查看威力、命中、必杀、重量、射程、基础耐久与属性加成，
  以及关联战技的效果和耐久消耗。可锻造的武器还会显示下一阶、所需材料、费用和剧情条件（如有）。
- **消耗品、装备、材料与任务道具说明**。查看药品回复量和基础使用次数、
  盾牌和饰品加成、任务用途、兑换数量及换金品卖价。
  在「单位 → 持有物品」「道具袋」「道具目录」或「添加道具」中选中一项即可查看详情。
- **浏览军团和坐骑**。在「坐骑 → 添加军团」可查看指挥等级、编制、价格、计策、属性和装备。
  在「坐骑 → 添加坐骑」可查看种类、各等级加成、骑乘特技及其分阶段效果。无需打开存档即可浏览。
- **添加和配属坐骑（实验）**。在自由行动或章节开始存档中，「添加坐骑」可将野生坐骑加入已初始化的主资源池，并在多候选物种中指定初始骑乘特技；选中坐骑后点击「设置特技…」可切换其候选骑乘特技（按存档末尾低 2 位推断，游戏内效果尚待实测）。
  「分配坐骑」支持主资源池和备用装备库，按当前兵种匹配种类。「卸下坐骑」会将坐骑归还原装备库。
  未配属特殊坐骑时，骑乘/飞行兵种会显示兵种默认坐骑（如「巴乌（兵种默认）」），
  伊欧／亚历珊德拉在主资源池未持有专属坐骑且兵种兼容时按推断显示角色默认坐骑，其余单位显示 `—`。
  在右侧选中坐骑后，「从资源池移除」可删除该坐骑，并解除已有配属。
- **添加军团兵**。打开军团资源池已初始化的存档，在「坐骑 → 添加军团」选中军团，
  点击「加入资源池」，再保存。新增军团在当前存档中显示为「未配属」，可进游戏分配。
- **配属与移除军团兵**。在「坐骑」左侧选择单位，右侧选择军团，再点「分配军团」。
  改派会卸下原持有者的这支军团，目标单位原有的军团会回到资源池。
  也可以选中单位后点击「卸下军团」。在右侧选中军团后，「从资源池移除」可先解除配属并清空该军团槽位（保留其余槽位位置）。
  支持自由行动和章节开始存档。
- **查看和更改着装（实验）**。「单位」列表有「着装」一列，角色名称旁也会显示当前着装。
  点击「更改着装…」可为该角色选择默认、职业外观或固有外观：「默认」移除着装标记，
  「职业外观」优先使用当前兵种的服装，「固有外观」优先使用角色固有的服装。
  着装标记保存在通用标记表中，在「标记」页显示为「着装设置：角色名」。
  修改前会按游戏的服装限制表（Costume.bin）检查角色、当前兵种（含骑乘/下马）、
  剧情部数和存档中的「禁止更改服装」标记，命中限制时会先提示，确认后才写入。
  敌人与 NPC 记录，以及通用标记表不可写的存档（如部分战斗中或早期存档）只能查看。
  着装更改支持撤销/重做和同路线镜像，游戏内效果尚未验证。

- **按熟练度与兵种补全战技/特技**。在「单位 → 战技与特技」点击「按熟练度/兵种补全…」，
  或在「兵种」页点击「补全战技/特技…」，可按当前熟练度、等级和已精通兵种预览并补全应得的战技、特技与魔法
  （支持单人或全队补全、魔法栏同步写入、高阶替换低阶与第 3 部开关，并支持撤销/重做）。
- **角色头像与列表图标**。内置 112 张具名角色透明底头像（存于 `icons/units/`），
  在「单位」「支援情报」详情卡片以及单位、支援、兵种、坐骑和「添加单位」列表中直接显示角色头像；
  无头像的泛用士兵、NPC 或道具仍保留彩色圆点与文字徽章，也可按编号或英文/中文名放入自定义 PNG 替换。
- **只读任务进度、前置条件与招募前置查看**。新增「任务」页面，只读展示全部 9 个外传、181 个支线及 67 位角色的招募前置状态：
  结合当前路线、剧情部数/章节、游戏内日期时间与名声等级，标注「可接取 / 进行中 / 可汇报 / 已完成 / 已过期失效 / 前置条件未满足」等状态，
  支持按类型与状态筛选、状态优先排序，以及双击或点击按钮快速跳转到前置/关联任务。
- **左侧分组导航与清晰字号**。以左侧分组垂直导航栏替代拥挤的顶部横向页签，并增大界面与列表字号。
- **单位属性总计预览、按上限补满与移动力编辑**。在「单位 → 状态」中实时估算并显示每项属性的「总计」
  （个人基础 + 成长［受个人上限约束］ + 职业补正）、基础值、职业补正、成长率与个人上限，
  并支持直接编辑单位移动力（上限 16，按角色与兵种基础移动力自动换算并写入永久移动力加成，旁侧实时显示基础值、加成、上限与视界）；点击「按个人上限补满」可一键补满己方单位升级成长点并同步最大 HP（写入受记录存储宽度保护，只读敌人/NPC 已禁用）。
- **单位快捷重置与独立移动力批量调整**。在单位列表操作区保留「全员设为 LV 1 · EXP 99 · 移动≥8」，
  在角色「状态」页保留「设为 LV 1 · EXP 99 · 移动≥8」快捷按钮；同时新增独立的「全员修改移动力…」与单人「仅设移动≥8」按钮，
  可只修改移动力而不改动等级、经验与属性。
  按目标槽位的完整玩家名册（含主队、后备与同路线镜像槽位）仅调整己方单位，
  支持仅补足低于目标值的单位（如移动 ≥ 8，保留已高于目标值的移动力）或统一设为目标移动力（0–16，通过永久移动力加成写入），
  不改动属性、特技、技能与持有物品，也不提交输入框中未应用的属性修改，并支持撤销/重做。
- **支援解锁条件与快捷勾选**。在「支援情报」中展示各阶段支援对话的解锁条件与基于当前存档的实时达成评估，
  并支持直接勾选 C / B / A / S 对话标记。

中文名称和道具详情随项目提供，日常使用无需另行导出游戏数据。
见[运行说明](#running-from-source)和[中文名称对照](docs/中文名称对照.md)。

> **Unofficial and reverse-engineered.** Close the game before saving and keep
> your own backup. The first save next to each slot also keeps the untouched
> original as `<slot>.bak`, and every save after that keeps the copy it replaced
> as `<slot>.bak1`, `.bak2` and so on (highest number = newest), so a game
> auto-save that landed between two editor saves is never lost. Each slot keeps
> at most 10 backups: the original `.bak` and the 9 newest numbered ones; older
> numbered backups are deleted when a new one is made.

![Units page](docs/units.png)

## What you can edit

| Page | What |
|---|---|
| **Units (单位)** | Level, EXP, and movement floor (including one-click LV 1 / EXP 99 / Move ≥ 8 reset for a single unit or the whole player roster, plus standalone move-only quick/bulk editing (`仅设移动≥8` / `全员修改移动力…`) to raise or set movement up to 16 without touching level or EXP), movement (direct editing up to 16, converted to permanent movement bonus with live base/bonus/vision preview), HP and stat gains (with live total stat, growth, cap previews, plus one-click fill to personal caps or +1 per level match for party units), growth seed display; carried items (click or drag from the catalogue); classes; arts and skills (including auto-completion from ranks, level and mastered classes); **outfit preference** (default, class outfit or unique outfit — experimental, not yet verified in game). Add a character from the catalogue, copy one from another save, remove one, restore recruitment, restore a withdrawn unit, or change its **Unit #**, with duplicate checks. |
| **Convoy (道具袋)** | Add (click or drag), swap or remove items and materials (including Building Materials), bulk-add ticked item types at highest forge level or stock all materials, change quantities, and repair damaged storage lists. |
| **Gold (金币)** | View and set the amount held in the selected save. |
| **Player (玩家)** | Gold, renown EXP and Karma Shards; difficulty, mode and playthrough number; Part 1/2 and Eshmel Part 3 chapter selection, optional chapter-start files, and **Troubleshoot Progress**. |
| **Classes (兵种)** | Current and learned classes (searchable checklist & batch max to Master at), class EXP and the EXP that masters each class, skill levels and skill EXP (searchable checklist & batch max), with batch editing. |
| **Supports (支援情报)** | Support points, current level and next-level requirements, unlock conditions with live archive evaluation, and direct C/B/A/S conversation toggles. |
| **Mounts (坐骑)** | Browse equipment and add or assign battalions and mounts (with class/character default mount display, bond points per rider at 20 points per level, initial and editable mount skills (inferred), and safe pool removal). Mount editing is experimental. |
| **World map (世界地图)** | Show or hide places and roads, and mark places visited. |
| **Tutorials (教程)** | Make tutorial records available or remove them, with category, state and name-evidence filters. |
| **Blessings (加护)** | Stored EXP, level previews and **Next level at** thresholds for the gods, plus available first-audience controls. Fortuna's progression remains unknown. |
| **Fast travel (快速传送)** | Add or remove identified Dagsion destinations. |
| **Functions (功能)** | Facility and feature availability, area access, and city movement restrictions. |
| **Notable Deeds (伟业录)** | All 418 milestones: progress counters, claim states and rewards, plus editable Karma Shards in the header. Part I path deeds are shown read-only. |
| **Boons (救世的祝福)** | Set tiers, remove ownership, switch owned Boons On/Off, or set all to maximum. |
| **Quests (任务)** | Read-only view of sidestories, subquests and character recruitment prerequisites, including chapter/date expiration windows, renown level and playthrough checks, status sorting, and quick jump to prerequisite quests. |
| **Random (地图随机数)** | View and copy the selected slot's map RNG state as four hexadecimal words in save order (X, Y, Z, W). |
| **Flags (标记)** | Search and edit named save variables, including recruitment, conversations and unlocks. Chinese names are shown by default. Enable **英文名与原始键名** to see English names beside the exact original identifiers. Search accepts either language, the original key or the hash. |

Edits support **Undo/Redo** (Ctrl+Z / Ctrl+Y). **Snapshot** / **Restore…** keep
copies of the whole save folder. Frequently used save data is cached to keep
switching pages and editing large lists responsive. The window sizes to fit your
screen; longer forms and previews scroll, action buttons stay visible, and
the left grouped navigation sidebar reaches every page cleanly.

### Story progression

Chapter selection is available from **玩家 → 剧情进度（实验功能）→ 选择剧情进度…**:

| Story | Available chapters |
|---|---|
| Leda Part 1 | 2–12 |
| Cai Part 1 | 1–12 |
| Dietrich Part 1 | 3–12 |
| Theodora Part 1 | 1–12 |
| All four routes, Part 2 | 1–6 |
| Eshmel Part 3 | 2–6, on existing Eshmel Part 3 saves only |

Leda Part 1 Chapter 1, Dietrich Part 1 Chapters 1–2 and Eshmel Part 3 Chapter 1
are unavailable because replay can block progression. Start Part 3 Chapter 1
naturally through the Obelisk door. Part 3 Chapters 2–5 passed their opening and
next story event; Chapter 6 was checked only as far as its opening battle.
Complete playthroughs and every Obelisk checkpoint have not been validated.

Chapter selection preserves your party and earlier progress; it does not grant
all skipped units, facilities or quests. Known access fixes are applied where
needed, including Part 2 temple and midtown access. Theodora Part 1 Chapter 6
may still require the alternate route around the city barrier. **排查进度卡点…**
reads the current character, part and chapter and offers a known
repair where one exists. If none is known, it points to the upstream issue page.

**尝试进入战争篇…** offers experimental entry from a supported Part 1 save.
It does not reproduce the whole native transition or create the separate
`Part_<lord>_2` handoff file. Part 3 selection does not create missing route
completion or carryover state. Turn off mirroring to apply story changes or
repairs to the selected save.

You can optionally create the selected chapter's checkpoint file when saving.
Existing files require confirmation and receive a backup. Battle states are
not supported for story changes.

### Adding units

**Add unit…** uses each enabled character's level-one defaults. It checks for
existing characters and allocates an unused unit number. **Restore recruitment**
re-enables the relevant flags for an existing eligible record while retaining
its stats and inventory; it is not a general revival feature. Manual number
changes also reject collisions.

Units the game has withdrawn (in Classic mode, fallen units) appear in the
Units list marked **(withdrawn)**. **Restore withdrawn unit** moves the selected
record back into the party unchanged, keeping its level, stats, class and
inventory. *Inferred:* the restored record reads back correctly, but play after
a restore has not been tested.

The catalogue has **67 enabled characters**, including special characters with
individual notes. Add Unit and recruitment restoration support the four Part
1/2 routes and Eshmel Part 3 in recognized **free-time, normal pre-battle and
chapter-start** saves. Pre-battle additions show a warning: units may have
reduced HP/stats or be absent from the editor view. Mid-battle additions are
disabled; world-map battle states are unsupported. Copying and renumbering
remain limited to free-time saves.

Some characters need equipment from the convoy. Anna starts dismounted; mounted
deployment has also worked in Part 3, but remounting and map eligibility are not
established. Eshmel's special entry has a helmeted portrait and a generic
unhelmeted battle model. Read each character's preview for its limitations;
these entries are not a guarantee of natural recruitment or every story context.

### Stats

The nine stored numbers are what a unit has **gained from level-ups**. The game
adds the class and personal bases (and stat-up items) on top, so the editor's
numbers are lower than the unit screen; raising one raises the in-game stat by
the same amount. The *Units* tab previews estimated total stats (personal base +
capped level-up gains + class modifier, excluding equipment, skills and stat-up
items), growth rates, personal caps, and class movement/vision, and offers
**按个人上限补满** to fill level-up gains to each stat's personal cap. Max HP is
stored separately and always equals a fixed base plus the HP gained, so changing
HP gained moves max HP with it (when supported by the record's storage width).

**Growth seed** shows the selected unit's currently stored growth seed as eight
hexadecimal digits. It is read-only and follows the selected save slot. A dash
means the value is unavailable or the unit's record format is not yet supported.

### World map

The save keeps one small record for each of the map's 864 points: 310 places
(towns, forts, temples, caves…) and 554 invisible junctions and road points
that the 717 roads are drawn through. The page lists them by their English
name, with the game's own name beside it, and writes two bytes per point:
**shown / hidden** and **visited**. Nothing else in the record is touched and
no record changes size.

* **Show / Hide** on places affects the places only. On a *road*, **Show**
  shows every point of the road (including the places and junctions it
  joins); **Hide** hides only the points that belong to that road, never a town
  or a junction other roads share.
* **Show all places** and **Show all roads** are the quick unlock; a road
  you haven't earned yet will then be drawn. Ctrl+Z undoes either.
* Showing a place does not open what is behind it. Gates, battles, rewards,
  quests and fast travel have their own conditions in the save and are not
  touched. The game may also recalculate map state as the story advances.
* State `2` on some road points isn't understood yet, so the page shows it as
  it is and only changes it when you pick that row.

The byte layout and the behaviour of the two bytes were worked out by
[@Destorino5](https://github.com/Destorino5) in
[#27](https://github.com/Antiadvocate/fefw-editor/issues/27).

### Not supported (yet)


* **Stat-up item bonuses and direct movement editing.** The *Units* tab previews
  estimated total stats and class movement/vision from game data, while stat-up
  item bonuses and where per-unit movement values live in the save aren't
  editable yet.
* **Weapon-rank rewards and skill effects.** Raising a rank on the *Classes*
  page only changes the letter (use **按熟练度/兵种补全…** on *Units* or
  **补全战技/特技…** on *Classes* to add missed rank, level and class-mastery
  rewards). Adding a skill doesn't grant an effect the class or level wouldn't
  allow.

If you know where any of these live, contributions are welcome.

## Download

For this Simplified Chinese edition, use the
[fork's Releases page](https://github.com/shawnvan/fefw-editor/releases) or
[run it from source](#running-from-source). The
[upstream releases](https://github.com/Antiadvocate/fefw-editor/releases/latest)
provide builds of the original editor.

* **Windows:** unzip the Windows package and run `FEFW Save Editor.exe`.
  Python is not required. The executable is not code-signed, so SmartScreen
  may ask for confirmation.
* **Linux (x86-64):** extract the Linux package and run `./fefw-save-editor`.
  It requires glibc 2.35 or newer and runs under X11 or XWayland.
* **macOS / other platforms:** run from source below.

Keep the editor in a folder you can write to; its settings are saved beside it.

## Running from source

Use **Python 3.10 or later**, with Tkinter and `zstandard`. Python 3.10 and 3.12
are the versions used for validation; Python 3.12 is recommended.

With Python 3.12 and Tkinter installed, on Linux/macOS:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python editor.py
```

On Windows:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe editor.py
```

Alternatively, use your distro packages:

```sh
# Arch
sudo pacman -S tk python-zstandard
python editor.py

# Debian / Ubuntu
sudo apt install python3-tk python3-zstandard
/usr/bin/python3 -s editor.py
```

On Bazzite, the Debian/Ubuntu commands can be used inside an Ubuntu Distrobox.
The Windows `FEFW Save Editor.bat` launcher also works once its Python has the
dependencies installed. To open a particular save folder or slot:

```sh
python editor.py "/path/to/save"
```

## Finding your save

```
%APPDATA%\eden\nand\user\save\<play-uid>\<account>\04007EF01F8AE000\000\
```

The editor finds this on its own and remembers the last folder you opened.
Otherwise use **Open folder…** and pick any slot file inside it.

## How saving works

* **The slots.** `Auto` is your latest save on whichever lord's route you last
  played, and it opens first. `Route_<lord>` (e.g. `Route_Ism`) holds that
  lord's route while you play someone else. `Chapter_<lord>_<part>_<chapter>`
  are chapter checkpoints, the points the game's "go back in time" feature
  returns to. `Part_<lord>_<part>` are part checkpoints. `Global` is maintained separately by the game; its progression and carryover
  data are not fully mapped by this editor. The slot list shows the lord, part and chapter each slot was saved in
  (e.g. `★ Auto · Theodora P1 Ch12`), read from the save itself; ★ marks `Auto`.
* **Keep `Route_Ism`.** Returning to the Obelisk Chamber has been observed to
  fail when this file is missing. Preserve it when backing up or moving the
  save folder; editing `Auto` or creating chapter checkpoints does not replace it.
* **Edit `Auto`.** It's the save the game continues from, so editing it alone is
  enough.
* **Only the live data is changed.** `Auto` also carries its own copies of
  earlier points (the chapter start and, mid-battle, older states). Edits go to
  the live unit, convoy and gold; those copies keep their values, so rewinding
  still takes you back to what was really there. Run settings (difficulty, mode,
  playthrough number) are the exception: they apply to the whole run and are
  written into every copy. Story progression deliberately clears old internal
  restart snapshots so the game can rebuild the selected chapter start.
* **"Also edit this route's other saves"** (off by default) also writes each edit
  into matching live saves of the same character, part and playthrough, e.g.
  that lord's `Route_*`. This includes Tutorials, Blessings/audiences, Fast
  Travel, Notable Deeds, Boons, Add Unit, Functions and named flag edits, as well
  as existing unit, inventory, map and support edits. Targets are checked before
  applying the added features' edits, and Undo/Redo restores them together.
  Another route/part/playthrough and every `Chapter_*` checkpoint are excluded. Open a
  checkpoint to edit it on its own. The separate Story progression checkbox can
  create or replace its selected chapter file on Save, with confirmation and backup.
* **Nothing is written until you press Save** (Ctrl+S). Slots with unsaved
  edits get a ● in the slot list, and quitting with unsaved edits asks first.
* **Reload (F5)** re-reads every slot from disk. When you switch back to the
  editor, a slot the game saved since is re-read on its own if you haven't
  edited it; if you have, Save warns you before overwriting the game's newer
  save.
* **Snapshots** are stored in a `_snapshots` folder next to your slots.

Lists grow and shrink safely: the save is a tree of records that point at each
other, and when a list changes size every pointer after it is rewritten and the
result is read back before anything is written.

Select a weapon in the convoy, item catalogue or Add Item dialog to see its
base might, hit, crit, weight, range, durability and any direct stat bonuses.
Weapons with a linked combat art show its effect, range and durability cost.
Forgeable weapons show their next upgrade, required material, fee and any story condition.
Select a consumable to see its effect and base number of uses.
Shields, accessories and character-specific gear show their effects and bonuses.
Materials, gifts and quest items show their in-game descriptions. Valuables
also show their base sell price when available.

![Convoy page](docs/convoy.png)

## The convoy

The convoy is a fixed row of 1329 slots, one per item: each item has its own
slot, and a stack sitting in another item's slot is ignored by the game.
**Add item…** puts a stack in the item's own slot (adding to what is there) and
**Remove** empties a slot, so the list always keeps its 1329 slots.
Weapons, tomes, staves, shields and other items with uses take one slot per
copy instead, as do Elixirs, Linking Rocks and Linking Balls, and the six class
manuals (Tactics, Riding, Heavy-Armor, Flying, Black-Magic and White-Magic).

**All materials…** asks for one quantity and stocks all 128 forging and cooking
materials (ores, meat, fish, plants, leaves, manure) at it, each in its own
slot. Undo takes it back.

**Fixing 1.3.1.** Version 1.3.1's Add item… and All materials… put stacks in the
first empty slot, so the game never showed them. Running All materials… again
moves stray materials home, and adding an item again moves its stray copies
into its own slot.

**Damaged lists.** Versions before 1.2 did "Add" by writing an item over empty
slots, which knocked the rest of the list out of line so the game couldn't read
it (materials stored after that point seemed to vanish). The Convoy page detects
such a list and offers **Repair convoy**: it rebuilds a clean list with every
item it can still find. Undo works, and the original stays in the slot's `.bak`.

## Finding items and skills

The catalogues search English name, Japanese name and id as you type; every word
must match, so `silver bow` or `+3 sword` narrow it down. The item catalogue has
a **Type** filter (Sword, Lance, Tome, Accessory…), and forged copies show their
level (`Silver Axe +2`) even where the game's English text leaves it out. When
you pick an inventory slot, only items of the same kind are offered; tick *Allow
any item type* to override. The skill picker lists skills with an English name
first.

**Icons:** `icons/units/` bundles 112 named character portraits (120×120 PNG)
shown in the unit/support headers and unit lists, while items get a coloured
dot by type and unpictured units fall back to an initials badge or dot. Drop
custom PNGs into `icons/items/` and `icons/units/` to add or override them; see
[icons/README.md](icons/README.md).

![Arts & skills tab](docs/skills.png)

## Keyboard

| Key | Does |
|---|---|
| Ctrl+S | Save every changed slot |
| Ctrl+Z / Ctrl+Y | Undo / redo |
| Ctrl+O | Open a save folder |
| Ctrl+F | Jump to the search box on the current page |
| Ctrl+Tab / Ctrl+Shift+Tab | Move between pages |
| Ctrl+A | Select every row in the table you last clicked |
| Shift+click / Shift+drag | Select a range of rows (convoy, classes, masteries, flags…) |
| F5 | Reload every slot from disk (asks first if you have unsaved edits) |
| Enter / double-click | Use the selected catalogue item |

## Known limits

* Changing a class writes the class id and the unit's class list; usable weapons
  and class skills that come with a class are not recalculated.
* EXP is a running total (`(level - 1) × 100 + EXP into the level`); the editor
  shows and writes the part inside the level, 0–99.
* Renown is stored as exp. Which level that is comes from the game's own
  tables, so the editor shows exp, not a level.
* A flag whose name isn't in the game's data files shows as `unknown 0x…`. It's a
  real flag that nothing in the data names (roughly 40% of a mid-game save's
  flags resolve).
* Enemy and NPC records can be viewed but not edited; their layout is only partly
  known.
* Built and tested against saves from one game version. Another version may need
  the name tables rebuilt; unknown ids then show as `unknown <hash>`.

* Tutorial records and menu visibility are separate: the game can hide
  scenario-specific entries or unlock tutorials again during play.
* Showing a map point or travel destination does not necessarily unlock its
  facility, gate or story event. Functions exposes separate controls where known.
* Fortuna's Blessings EXP effect is unknown. Divine Sand and selection are
  read-only; other gods have known level previews.
* Deed counter changes preserve reward claim records and currency. Lowering
  progress below a claimed milestone can make the game clear that claim.
  Part I path deeds can't be completed here: the game deletes them unless that
  path's Part I is really cleared.
* Inferred mappings remain labelled in the editor; they are not guarantees of
  in-game behavior.

## Files

| Files | Purpose |
|---|---|
| `editor.py`, `editor_advanced.py`, `*_page.py` | Interface and feature pages |
| `fefw_core.py`, `fefw_layer.py`, `fefw_save.py` | Save parsing, edits, checksums and writing |
| Feature modules and `.json` catalogues | Units, story, supports, maps, tutorials, blessings, functions, deeds, Boons and quests |
| `build_*.py`, `msbt.py` | Rebuild name and item tables from your own game dump |
| `icons/` | Optional item and unit images |
| `requirements.txt`, `FEFW Save Editor.bat` | Source dependencies and Windows launcher |
| `.github/workflows/` | Source checks and release packaging |

### Chinese names from your own game data

Chinese names are bundled with the editor. To rebuild the mappings from your
own romfs dump, use `Msg/JPja` and the game's Simplified Chinese message folder:

```
python build_chinese_names.py <romfs folder> <Chinese language folder name>
```

For example, use the actual directory name under `Msg` in place of the second
argument. This creates `chinese_names.json` beside the source editor; restart
the editor to use it. `chinese_names_report.csv` lists every matched ID and name.
It matches Japanese and Chinese messages by their labels,
and excludes ambiguous names. Missing or internal entries retain their existing
labels. For a packaged executable, copy the generated JSON next to the exe.
The bundled mappings and their sources are in `docs/中文名称对照.md`.

`editor_settings.json` is created beside the editor on first use.
Research scripts, test suites and development reports are retained on the
[feature branches](https://github.com/Destorino5/fefw-editor/branches), including
[Part 3 story](https://github.com/Destorino5/fefw-editor/tree/feature/part3-story),
[Part 2 story](https://github.com/Destorino5/fefw-editor/tree/feature/part2-story)
and [unit creation](https://github.com/Destorino5/fefw-editor/tree/feature/unit-creation).

### Rebuilding the name tables

The `.json` name tables come from the game's own data. To rebuild them for a
different game version, point the scripts at a romfs dump of your own copy of
the game:

```
python build_item_names.py <romfs folder>
python build_unit_names.py <romfs folder>
python build_skill_ids.py <romfs folder>
python build_flag_names.py <romfs folder>/GameData
python build_map_spots.py <romfs folder>
```

`build_item_names.py` replaces the English item names (until now translated
from the Japanese ids, e.g. "Augus' teff") with the game's own English text
("Orgus Coffee"), matched through the game's message files. Items the game's
text never names (cut content, cutscene props) get hand translations.
`build_unit_names.py` names the generic soldiers, enemies and NPCs whose ids are
Japanese (`EN_女斧盗賊2` → "Axe Thief (female, 2)") from the class, people and
place names in the same files.

## Making a release

1. Bump `__version__` in `editor.py` (e.g. `"1.2.1"`) and merge to `main`.
2. Actions → **Release** → *Run workflow*, and enter the matching tag
   (`v1.2.1`). Pushing that tag works too.

The workflow ([.github/workflows/release.yml](.github/workflows/release.yml))
checks the tag matches `__version__`, builds the Windows `.exe` with
PyInstaller, zips it with the README and the `icons/` folder, adds a source zip
and publishes the release.

## Disclaimer

No warranty. Editing saves can corrupt them, and this was built by studying a
handful of save files; behaviour may differ on other game versions. Keep your
own backups.
