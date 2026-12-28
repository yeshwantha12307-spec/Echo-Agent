@echo off
setlocal
cd /d "%~dp0"

echo ==================================================
echo   EchoDriver (Echo) — One-Click Windows Launcher
echo ==================================================
echo.

if exist ".venv\Scripts\activate.bat" (
    call ".venv\Scripts\activate.bat"
    echo [OK] Activated virtual environment (.venv)
) else (
    echo [WARN] .venv not found — using system Python.
    echo        Create it with: python -m venv .venv
)

if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >nul
        echo [WARN] Created .env from .env.example — add your GEMINI_API_KEY!
    )
)

echo [START] Launching EchoDriver FastAPI server on http://0.0.0.0:8000 ...
start "EchoDriver Server" cmd /k "cd /d ""%~dp0"" && if exist "".venv\Scripts\activate.bat"" call "".venv\Scripts\activate.bat"" && uvicorn main:app --host 0.0.0.0 --port 8000"

timeout /t 2 /nobreak >nul

where cloudflared >nul 2>nul
if %ERRORLEVEL%==0 (
    echo [OK] cloudflared detected! Opening HTTPS tunnel for live phone mic access...
    start "EchoDriver HTTPS Tunnel" cmd /k "cloudflared tunnel --url http://localhost:8000"
    echo.
    echo Open the generated https://*.trycloudflare.com/app URL on your phone!
) else (
    echo.
    echo [INFO] cloudflared is not installed yet.
    echo To get a free HTTPS URL for live phone mic access:
    echo   1. Install Cloudflare Tunnel:
    echo      winget install --id Cloudflare.cloudflared
    echo   2. Run:
    echo      cloudflared tunnel --url http://localhost:8000
    echo   3. Open https://^<generated-subdomain^>.trycloudflare.com/app on your phone.
)

echo.
echo Local URL: http://localhost:8000/app
echo API Docs : http://localhost:8000/docs
echo.
pause
