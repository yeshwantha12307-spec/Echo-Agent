@echo off
setlocal
cd /d "%~dp0"

if not exist "logs" mkdir "logs"

set "PYW=pythonw"
if exist ".venv\Scripts\pythonw.exe" (
    set "PYW=.venv\Scripts\pythonw.exe"
)

REM Start EchoDriver FastAPI server silently if port 8000 is not already listening
netstat -ano | findstr ":8000 " | findstr "LISTENING" >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    start "" /B "%PYW%" -m uvicorn main:app --host 0.0.0.0 --port 8000 >> "logs\echo_server.log" 2>&1
    timeout /t 2 /nobreak >nul
)

REM Launch EchoDrive Native Command Bar (ONLY primary UI)
start "" "%PYW%" "%~dp0echo_bar_native.py"
exit /b 0
