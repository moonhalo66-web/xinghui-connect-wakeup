@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
for %%V in (3.13 3.12 3.11 3.14) do (
    py -%%V -V >nul 2>&1
    if not errorlevel 1 (
        py -%%V install.py --configure
        goto done
    )
)
python -V >nul 2>&1
if errorlevel 1 (
    echo Install Python 3.11-3.14 from https://www.python.org/downloads/windows/ then retry.
    pause
    exit /b 1
)
python install.py --configure
:done
set "rc=%errorlevel%"
pause
exit /b %rc%
