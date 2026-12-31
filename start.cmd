@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "XINGHUI_BASE_DIR=%CD%"
set "PYTHONPATH="
set "PYTHONHOME="
if not exist ".venv\Scripts\python.exe" (
    echo Please run install.cmd first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" setup_local.py check
if errorlevel 1 goto failed
".venv\Scripts\python.exe" xinghui_qq_bot.py
if not errorlevel 1 exit /b 0
:failed
pause
exit /b 1
