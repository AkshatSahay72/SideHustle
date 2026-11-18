# Aki Sidehustle - Windows Task Scheduler Setup
# Registers a daily 2:00 AM task to automatically run agent.py

$ErrorActionPreference = "Stop"

$ProjectRoot = (Resolve-Path "$PSScriptRoot\..").Path
$BatchFile = Join-Path $ProjectRoot "scripts\run_nightly.bat"
$TaskName = "AkiSidehustleNightly"

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host " Aki Sidehustle - Windows Task Scheduler Registration" -ForegroundColor Yellow
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "Project Directory: $ProjectRoot"
Write-Host "Target Script:     $BatchFile"
Write-Host "Schedule:          Daily at 02:00 AM"
Write-Host ""

try {
    # Check if task already exists
    $existing = schtasks /query /tn "$TaskName" 2>$null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "Existing task '$TaskName' found. Overwriting..." -ForegroundColor Yellow
    }

    # Register task
    schtasks /create /tn "$TaskName" /tr "`"$BatchFile`"" /sc daily /st 02:00 /f
    
    if ($LASTEXITCODE -eq 0) {
        Write-Host ""
        Write-Host "SUCCESS: Windows Scheduled Task '$TaskName' registered successfully!" -ForegroundColor Green
        Write-Host "The AutoClipper pipeline will execute automatically every night at 2:00 AM." -ForegroundColor Green
        Write-Host "Logs will be recorded in: $ProjectRoot\logs\scheduler.log"
    } else {
        Write-Host "WARNING: schtasks exited with code $LASTEXITCODE. Try running PowerShell as Administrator if permissions were denied." -ForegroundColor Red
    }
} catch {
    Write-Host "ERROR: $_" -ForegroundColor Red
}

Write-Host "==========================================================" -ForegroundColor Cyan
