@echo off
setlocal
set "BASE_DIR=k:\Yeshwanth\EchoDrive AI\EchoDriver"
set "TARGET=%BASE_DIR%\run_echo_24x7.bat"
set "ICON=%BASE_DIR%\static\echo_logo.ico"
set "STARTUP_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "STARTUP_LNK=%STARTUP_DIR%\EchoDriver.lnk"

if /I "%~1"=="remove" (
    powershell -NoProfile -Command "$d = [Environment]::GetFolderPath('Desktop'); foreach ($p in @('%STARTUP_LNK%', (Join-Path $d 'EchoDriver.lnk'))) { if (Test-Path $p) { Remove-Item $p -Force; Write-Host ('[OK] Removed: ' + $p) } }"
    exit /b 0
)

if not exist "%TARGET%" (
    echo [ERROR] Target not found: %TARGET%
    exit /b 1
)

powershell -NoProfile -Command "$ws = New-Object -ComObject WScript.Shell; $desk = [Environment]::GetFolderPath('Desktop'); foreach ($p in @('%STARTUP_LNK%', (Join-Path $desk 'EchoDriver.lnk'))) { $s = $ws.CreateShortcut($p); $s.TargetPath = '%TARGET%'; $s.WorkingDirectory = '%BASE_DIR%'; $s.Description = 'Echo AGI v4.0 Autonomous Desktop Companion'; if (Test-Path '%ICON%') { $s.IconLocation = '%ICON%' }; $s.Save(); Write-Host ('[OK] Created: ' + $p) }"
