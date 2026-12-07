## v1.4.10 更新内容 / What's New

### 新增与改进 / Features & Improvements
- **坐骑骑乘特技展示与编辑（实验推断）**：
  - 坐骑资源池新增「特技」列，左侧已配属坐骑同步显示当前特技，底部详情按存档 `Ride` 记录末尾低 2 位推断显示当前特技、分阶段效果与可切换候选（越界低 2 位标为「取模推断」）。
  - 在「坐骑 → 添加坐骑…」添加多候选物种时支持指定初始骑乘特技；选中资源池坐骑或已配属坐骑的单位后点击「设置特技…」可切换候选特技（仅就地修改低 2 位并同步资源池与单位装备记录，保留其余原始字节；游戏内生效情况尚待实测）。
  - 完善坐骑页交互与读回校验：弹窗阻止后台编辑并校验存档快照；修复已配属坐骑好感度扩容导致资源池后移后的读回校验；严格保留最后操作侧焦点、按坐骑/军团槽位身份恢复选中项，并在切换存档槽位时清空旧选中。
- **存档目录记忆与设置同步**：
  - 完善跨平台（Windows / macOS / Linux）用户配置与 Eden 存档目录查找、失效回退恢复及并发设置同步，并更新 `.gitignore` 忽略本地游戏数据目录。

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