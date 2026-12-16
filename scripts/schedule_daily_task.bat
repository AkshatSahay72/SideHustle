@echo off
REM Registers SideHustle Daily Upload Task in Windows Task Scheduler
REM Runs daily at 10:00 PM IST to upload and schedule top-rated shorts for US Peak Hours (2:30 AM - 6:30 AM IST)

set SCRIPT_DIR=%~dp0..
set PYTHON_EXE=%SCRIPT_DIR%\.venv\Scripts\python.exe
set CLI_PY=%SCRIPT_DIR%\cli.py

echo =================================================================
echo   Registering SideHustle Daily Automated Publishing Task
echo =================================================================
echo Target CLI: %CLI_PY%
echo Scheduled Time: Every day at 22:00 (10:00 PM IST)

schtasks /create /tn "SideHustleDailyUpload" /tr "\"%PYTHON_EXE%\" \"%CLI_PY%\" upload --limit 5 --min-rating 7" /sc daily /st 22:00 /f

echo.
if %errorlevel% equ 0 (
    echo [SUCCESS] Windows Scheduled Task 'SideHustleDailyUpload' registered!
    echo Your top-rated shorts will be uploaded and scheduled automatically every night.
) else (
    echo [ERROR] Failed to register task. Try running as Administrator.
)
pause
