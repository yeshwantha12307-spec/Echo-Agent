@echo off
setlocal
cd /d "%~dp0"

if not exist "logs" mkdir "logs"

set "PYW=pythonw"
if exist ".venv\Scripts\pythonw.exe" (
    set "PYW=.venv\Scripts\pythonw.exe"
)

REM Check whether port 8000 is running a healthy v4.0 EchoDriver server (200 or 401 = alive)
powershell -NoProfile -Command "$code=0; try { $r=Invoke-WebRequest -Uri 'http://127.0.0.1:8000/live-control/status' -TimeoutSec 2 -UseBasicParsing; $code=$r.StatusCode } catch { if ($_.Exception.Response) { $code=[int]$_.Exception.Response.StatusCode } }; if ($code -eq 200 -or $code -eq 401) { exit 0 } else { exit 1 }"
if %ERRORLEVEL% NEQ 0 (
    REM Kill any stale/orphaned process occupying port 8000 (prevents 404 from old servers)
    powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }"
    timeout /t 1 /nobreak >nul
    start "" /B "%PYW%" -m uvicorn main:app --host 0.0.0.0 --port 8000 >> "logs\echo_server.log" 2>&1
    timeout /t 2 /nobreak >nul
)

REM Start 24/7 Watchdog silently (auto-restarts uvicorn if it crashes/stops)
start "" /B "%PYW%" "%~dp0watchdog.py"

REM Launch EchoDrive Native Command Bar (ONLY primary UI)
start "" "%PYW%" "%~dp0echo_bar_native.py"
exit /b 0
