@echo off
setlocal
cd /d "%~dp0"

if not exist "logs" mkdir "logs"

set "PYW=pythonw"
if exist ".venv\Scripts\pythonw.exe" (
    set "PYW=.venv\Scripts\pythonw.exe"
)

start "" /B "%PYW%" -m uvicorn main:app --host 0.0.0.0 --port 8000 >> "logs\echo_server.log" 2>&1

echo EchoDriver started silently in background on http://localhost:8000
echo Logs: %~dp0logs\echo_server.log
