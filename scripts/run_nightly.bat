@echo off
REM Aki Sidehustle - Nightly 2:00 AM AutoClipper Runner
cd /d "%~dp0\.."
echo [%DATE% %TIME%] Starting Aki Sidehustle Nightly AutoClipper Pipeline... >> logs\scheduler.log
call .\.venv\Scripts\python.exe agent.py >> logs\scheduler.log 2>&1
echo [%DATE% %TIME%] Nightly AutoClipper Pipeline finished with exit code %ERRORLEVEL% >> logs\scheduler.log
