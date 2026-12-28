@echo off
setlocal
cd /d "%~dp0"

if not exist "logs" mkdir "logs"

set "PYW=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw"

REM Start Echo Bar bridge server on 127.0.0.1:8765 if not already responding 200 OK
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/api/health' -TimeoutSec 2 -UseBasicParsing; if ($r.StatusCode -eq 200) { exit 0 } } catch {}; exit 1"
if %ERRORLEVEL% NEQ 0 (
    start "" /B "%PYW%" "%~dp0echo_bar_server.py" >> "%~dp0logs\echo_bar_server.log" 2>&1
)

REM Poll /api/health until HTTP 200 OK (up to 15 seconds)
powershell -NoProfile -Command "$deadline = (Get-Date).AddSeconds(15); while ((Get-Date) -lt $deadline) { try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/api/health' -TimeoutSec 2 -UseBasicParsing; if ($r.StatusCode -eq 200) { Write-Host '[OK] Echo Bar server healthy on http://127.0.0.1:8765'; exit 0 } } catch {}; Start-Sleep -Milliseconds 300 }; Write-Host '[ERROR] Echo Bar server did not respond within 15s.'; exit 1"
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERROR] Failed to start echo_bar_server.py on http://127.0.0.1:8765
    echo Check log file: %~dp0logs\echo_bar_server.log
    pause
    exit /b 1
)

REM Open chromeless app-style floating bar window via Edge (fallback to Chrome / default browser)
set "EDGE=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if not exist "%EDGE%" set "EDGE=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"

if exist "%EDGE%" (
    start "" "%EDGE%" --app=http://127.0.0.1:8765 --window-size=720,420
) else if exist "%CHROME%" (
    start "" "%CHROME%" --app=http://127.0.0.1:8765 --window-size=720,420
) else (
    start "" http://127.0.0.1:8765
)
exit /b 0
