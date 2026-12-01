# HoneyBadger Windows Agent One-Liner Installer
# Usage: irm http://<server>:8000/install.ps1 | iex

$ErrorActionPreference = "Stop"
Write-Host "=== HoneyBadger Windows Agent Setup ===" -ForegroundColor Cyan

$ServerUrl = if ($env:HONEYBADGER_SERVER) { $env:HONEYBADGER_SERVER } else { "http://localhost:8000" }
$InstallDir = "C:\Program Files\Honeybadger"
$CommonStartup = "$env:ProgramData\Microsoft\Windows\Start Menu\Programs\Startup"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Warning "[-] Bitte als Administrator ausführen!"
    exit 1
}

New-Item -Path $InstallDir -ItemType Directory -Force | Out-Null

# Agent Configuration
@"
HONEYBADGER_SERVER=$ServerUrl
HONEYBADGER_HOST_ID=$env:COMPUTERNAME
"@ | Out-File -FilePath "$InstallDir\agent.env" -Encoding utf8

Write-Host "[+] Lade Binaries herunter..." -ForegroundColor Green
$AgentExe = "$InstallDir\honeybadger-agent.exe"
$TrayExe = "$InstallDir\honeybadger-tray.exe"

Invoke-WebRequest -Uri "$ServerUrl/releases/honeybadger-agent-windows.exe" -OutFile $AgentExe -UseBasicParsing -ErrorAction SilentlyContinue
Invoke-WebRequest -Uri "$ServerUrl/releases/honeybadger-tray.exe" -OutFile $TrayExe -UseBasicParsing -ErrorAction SilentlyContinue

# Autostart Shortcut for Tray Helper
$WshShell = New-Object -comObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut("$CommonStartup\HoneyBadgerTray.lnk")
$Shortcut.TargetPath = $TrayExe
$Shortcut.WorkingDirectory = $InstallDir
$Shortcut.Description = "HoneyBadger User Tray Notification Helper"
$Shortcut.Save()

Write-Host "[✓] Windows Setup abgeschlossen. Agent wird registriert." -ForegroundColor Green
