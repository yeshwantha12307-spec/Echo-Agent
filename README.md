<p align="center">
  <img src="static/echo-agent-banner.svg" alt="Echo-Agent Banner" width="100%" />
</p>
# EchoDriver (Echo) â€” Personal Tanglish AI Voice Assistant

Universal, voice-controlled laptop assistant built with **FastAPI**, **Google GenAI SDK (`gemini-3.5-flash-lite`)**, **Edge TTS**, **PyAutoGUI + Vision**, **Playwright**, **APScheduler**, **PWA Mobile UI**, and **Cloudflare Tunnel**.

## Architecture (All 5 Phases)

```text
EchoDriver/
â”œâ”€â”€ config.py             # Env loader (Gemini, TTS, Playwright, SMTP, Output dir, ECHO_PIN)
â”œâ”€â”€ prompts.py            # Echo's Tanglish buddy persona & strict confirmation rules
â”œâ”€â”€ tools.py              # Universal terminal tool + central ALL_TOOLS registry
â”œâ”€â”€ automation_tools.py   # Phase 3: Screen Vision, Mouse/Keyboard GUI, App Launcher, Playwright
â”œâ”€â”€ power_tools.py        # Phase 4: Image Gen, SMTP Email (now/scheduled), Task Scheduler
â”œâ”€â”€ voice.py              # Phase 2: Gemini Tanglish STT + Edge TTS MP3 synthesis
â”œâ”€â”€ main.py               # FastAPI server (GET /, GET /app, POST /ask, POST /voice-ask) + PIN auth
â”œâ”€â”€ start_echo.bat        # Phase 5: One-click Windows launcher + Cloudflare HTTPS Tunnel
â”œâ”€â”€ requirements.txt      # Python dependencies
â”œâ”€â”€ .env.example          # Environment variable template
â””â”€â”€ static/
    â”œâ”€â”€ index.html        # Dark-mode Jarvis-style mobile PWA + PIN unlock screen
    â”œâ”€â”€ manifest.json     # PWA manifest ("EchoDriver" / "Echo")
    â””â”€â”€ icon.svg          # App icon
```

## First-Time Setup (Windows PowerShell)

```powershell
cd "k:\Yeshwanth\EchoDrive AI\EchoDriver"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
Copy-Item .env.example .env
```

Edit `.env` and fill in:
- `GEMINI_API_KEY` (required) â€” from Google AI Studio
- `ECHO_PIN` (recommended before exposing via HTTPS) â€” e.g., `4829` or a strong passcode
- `SMTP_USER` / `SMTP_PASSWORD` (optional, for email tools) â€” Gmail address + 16-char App Password
- `TTS_VOICE` (optional) â€” default `en-IN-PrabhatNeural` (or `ta-IN-ValluvarNeural`)

## Daily Use (One-Click Launcher)

Double-click **`start_echo.bat`** (or run `.\start_echo.bat` from PowerShell):
1. Activates `.venv` automatically.
2. Starts FastAPI (`uvicorn main:app --host 0.0.0.0 --port 8000`).
3. If `cloudflared` is installed, automatically opens an HTTPS tunnel (`https://*.trycloudflare.com/app`).

To install Cloudflare Tunnel once (free, no account needed for quick tunnels):
```powershell
winget install --id Cloudflare.cloudflared
```

## Phone PWA Setup
1. Open the live `https://<subdomain>.trycloudflare.com/app` URL in Chrome (Android) or Safari (iOS).
2. Enter your **`ECHO_PIN`** once (stored locally on your phone).
3. Tap **Add to Home Screen** (Android: menu â†’ *Install app / Add to Home screen*; iOS: Share â†’ *Add to Home Screen*).
4. Tap the mic button, speak Tanglish, tap again to send!

## API Endpoints

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/` | Public | Tanglish health check + `pin_required` flag |
| `GET` | `/app` | Public | Mobile Jarvis-style PWA UI |
| `POST` | `/ask` | `X-Echo-Pin` | Text command (`{"text": "..."}`) â†’ Tanglish reply |
| `POST` | `/voice-ask` | `X-Echo-Pin` | Audio upload â†’ Tanglish STT + action + MP3 reply |

## Safety Guardrails
- `pyautogui.FAILSAFE = True`: move mouse to the top-left corner `(0, 0)` to immediately abort GUI actions.
- Echo always asks for explicit Tanglish confirmation before destructive terminal commands, clicking sensitive UI buttons (Delete, Send, Submit Payment, Uninstall), or calling `send_email_now` / `schedule_email`.
- Set `ECHO_PIN` in `.env` whenever exposing Echo via Cloudflare Tunnel or Tailscale.

