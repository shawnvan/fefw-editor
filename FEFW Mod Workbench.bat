@echo off
rem Launch the FEFW Mod Workbench. Needs Python 3.10+ with the packages in requirements.txt.
setlocal
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%~dp0mod_viewer.py"
) else (
    start "" python "%~dp0mod_viewer.py"
)
