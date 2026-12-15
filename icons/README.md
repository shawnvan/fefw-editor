# Icons and portraits

The Mod Workbench shows the game's own textures when it can: portraits from
`Layout/Textures/Face*.arc.zst` and item, skill and job icons from
`Layout/Textures/Icon_*.arc.zst`, decoded from the RomFS you pick as the
baseline. The files here are what it falls back to.

| Folder or file | Holds | Used |
|---|---|---|
| `units/` | 112 transparent 120×120 character portraits fetched from Fire Emblem Wiki | when a portrait cannot be decoded from the game data. A portrait is matched through `unit_ids.json`, by PID, by English slug or by Chinese name. |
| `jobs/` | job icons you add yourself, PNG only | when a job has no icon in the game data. Name the file after the icon's texture name or the job id; a name ending in `下馬` falls back to the dismounted icon. |
| `app.ico` | the application icon | the Windows executable built by the release workflow. |

The release builds unpack their files into a temporary folder, so adding to
`jobs/` only works when you run from source.
