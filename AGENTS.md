# Project instructions

This branch (`mod-workbench`) holds the Mod Workbench (`mod_viewer.py`)
and nothing else. It is independent of `main`, the save editor: do not merge
`main` into it or it into `main`, and do not bring save-editor code or
catalogues back.

Before every release (a pushed `mod-v*` tag):

- Remove temporary test/build wording from the application header. Keep the
  product name and the version in `__version__`.
- Bump `__version__` in `mod_viewer.py` and update
  `.github/release-mod-notes.md` for the same version. The workflow refuses a
  tag that does not match.
- Run `python -m unittest test_gamedata_bin test_job_config
  test_person_and_merge test_job_ref_phase0` against the source being
  released. The suites read local game data that is not in Git.
- Preserve evidence labels such as 推断 (inferred) on fields whose behaviour has
  not been tested in game; releasing is not acceptance.
- Keep local `GOAL.md` / `GOAL_*.md` task specs, private saves, screenshots,
  videos, game binaries and personal mod folders out of Git (add similar local
  planning files to `.gitignore` as well).

These are standing user requirements, not a separate permission gate. Follow
the user's existing authorization to publish their branches.

Research scripts, test suites and development/test reports stay on this branch
and out of release archives (`export-ignore` in `.gitattributes`). Keep the
README in its product-and-usage style, adding features without development
diaries or test-case lists.
