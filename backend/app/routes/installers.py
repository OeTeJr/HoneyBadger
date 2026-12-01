from fastapi import APIRouter, Request, Response
from backend.app.config import settings

router = APIRouter(tags=["installers"])

def resolve_base_url(request: Request) -> str:
    """
    Resolves base URL ensuring HTTPS is preferred when behind a reverse proxy or when FORCE_HTTPS is true.
    """
    forwarded_host = request.headers.get("x-forwarded-host")
    forwarded_proto = request.headers.get("x-forwarded-proto")

    if forwarded_host:
        proto = "https" if (settings.force_https or (forwarded_proto and forwarded_proto.lower() == "https") or request.url.scheme == "https") else "http"
        host = forwarded_host.split(",")[0].strip()
        return f"{proto}://{host}"

    base_url = str(request.base_url).rstrip("/")
    if settings.force_https or (forwarded_proto and forwarded_proto.lower() == "https"):
        if base_url.startswith("http://"):
            base_url = "https://" + base_url[len("http://"):]

    return base_url

@router.get("/install.sh")
async def get_linux_installer(request: Request):
    """
    Returns bash script for:
    curl -sL https://<server>/install.sh?token=<token>&host_id=<host_id> | sudo bash
    or interactive prompt if token/host_id not passed via URL.
    """
    base_url = resolve_base_url(request)
    token_param = request.query_params.get("token") or ""
    host_id_param = request.query_params.get("host_id") or ""

    script = f"""#!/bin/sh
set -e

echo "=== HoneyBadger Linux Agent Installation & Enrollment ==="

# Check root
if [ "$(id -u)" -ne 0 ]; then
  echo "[-] Bitte als root ausführen: curl -sL {base_url}/install.sh | sudo sh"
  exit 1
fi

INSTALL_DIR="/usr/local/bin"
SERVICE_FILE="/etc/systemd/system/honeybadger.service"
CONFIG_DIR="/etc/honeybadger"
SERVER_URL="{base_url}"

# Check dependencies & package manager (Debian/Ubuntu apt vs Alpine apk)
echo "[+] Erkenne Linux-Distribution und installiere benötigte Basispakete..."
if command -v apk >/dev/null 2>&1; then
    echo "[*] Alpine Linux erkannt (apk)"
    apk update -q && apk add --no-cache python3 py3-pip py3-virtualenv curl bash tar > /dev/null 2>&1 || true
    IS_ALPINE=1
elif command -v apt-get >/dev/null 2>&1; then
    echo "[*] Debian/Ubuntu erkannt (apt)"
    apt-get update -qq && apt-get install -y -qq python3 python3-pip python3-venv curl > /dev/null 2>&1 || true
    IS_ALPINE=0
else
    echo "[*] Unbekannter Paketmanager, fahre fort..."
    IS_ALPINE=0
fi

mkdir -p "$CONFIG_DIR"

# 1. Resolve Host ID
DEFAULT_HOST_ID="$(hostname)"
GIVEN_HOST_ID="{host_id_param}"

if [ -n "$GIVEN_HOST_ID" ]; then
    HONEYBADGER_HOST_ID="$GIVEN_HOST_ID"
else
    # Interactive prompt if tty available
    if [ -t 0 ]; then
        read -p "Client Host-ID eingeben [$DEFAULT_HOST_ID]: " USER_HOST_ID
        HONEYBADGER_HOST_ID="${{USER_HOST_ID:-$DEFAULT_HOST_ID}}"
    else
        HONEYBADGER_HOST_ID="$DEFAULT_HOST_ID"
    fi
fi

# 2. Resolve Enrollment Token
GIVEN_TOKEN="{token_param}"
if [ -n "$GIVEN_TOKEN" ]; then
    HONEYBADGER_AGENT_TOKEN="$GIVEN_TOKEN"
else
    # Check if existing token is in config
    if [ -f "$CONFIG_DIR/agent.env" ]; then
        HONEYBADGER_AGENT_TOKEN=$(grep HONEYBADGER_AGENT_TOKEN "$CONFIG_DIR/agent.env" | cut -d '=' -f2 | tr -d '"')
    fi

    if [ -z "$HONEYBADGER_AGENT_TOKEN" ]; then
        if [ -t 0 ]; then
            echo ""
            echo "[!] Kein Registrierungstoken im Link übergeben."
            read -p "Bitte Registrierungstoken vom Dashboard eingeben: " HONEYBADGER_AGENT_TOKEN
        fi
    fi
fi

if [ -z "$HONEYBADGER_AGENT_TOKEN" ]; then
    echo "[-] Fehler: Kein Registrierungstoken angegeben. Abbruch."
    exit 1
fi

# Write environment file
cat << EOF > "$CONFIG_DIR/agent.env"
HONEYBADGER_SERVER="{base_url}"
HONEYBADGER_HOST_ID="$HONEYBADGER_HOST_ID"
HONEYBADGER_AGENT_TOKEN="$HONEYBADGER_AGENT_TOKEN"
EOF
chmod 600 "$CONFIG_DIR/agent.env"

echo "[+] Konfiguration gespeichert für Host: $HONEYBADGER_HOST_ID"

# 3. Setup Agent Runtime / Virtualenv
AGENT_APP_DIR="/opt/honeybadger"
mkdir -p "$AGENT_APP_DIR"

echo "[+] Bereite HoneyBadger Agent Umgebung in $AGENT_APP_DIR vor..."
if [ ! -d "$AGENT_APP_DIR/venv" ]; then
    python3 -m venv "$AGENT_APP_DIR/venv"
fi

# Install dependencies (rich for TUI, websockets, docker)
"$AGENT_APP_DIR/venv/bin/pip" install --quiet --upgrade pip
"$AGENT_APP_DIR/venv/bin/pip" install --quiet websockets rich requests docker

# Download agent package or script
echo "[+] Lade HoneyBadger Agent Quellcode herunter..."
if ! curl -sSLf "{base_url}/releases/agent_bundle.tar.gz" -o "$AGENT_APP_DIR/agent_bundle.tar.gz"; then
    echo "[-] Fehler: Konnte agent_bundle.tar.gz von {base_url} nicht herunterladen."
    exit 1
fi

if ! tar -xzf "$AGENT_APP_DIR/agent_bundle.tar.gz" -C "$AGENT_APP_DIR"; then
    echo "[-] Fehler beim Entpacken von agent_bundle.tar.gz. Möglicherweise liefert der Reverse Proxy eine Fehlerseite anstelle der Datei."
    head -n 10 "$AGENT_APP_DIR/agent_bundle.tar.gz"
    exit 1
fi

# Erstelle Start-Wrapper für systemd und TUI
AGENT_BIN="$INSTALL_DIR/honeybadger-agent"
cat << 'EOF' > "$AGENT_BIN"
#!/bin/sh
if [ -f /etc/honeybadger/agent.env ]; then
    set -a
    . /etc/honeybadger/agent.env
    set +a
fi
export HONEYBADGER_APP_DIR="/opt/honeybadger"
export PYTHONPATH="$HONEYBADGER_APP_DIR:$PYTHONPATH"
cd "$HONEYBADGER_APP_DIR"
exec "$HONEYBADGER_APP_DIR/venv/bin/python3" -m agent.agent_main "$@"
EOF
chmod +x "$AGENT_BIN"

# Erstelle TUI-Shortcut 'honeybadger'
TUI_BIN="$INSTALL_DIR/honeybadger"
cat << 'EOF' > "$TUI_BIN"
#!/bin/sh
if [ -f /etc/honeybadger/agent.env ]; then
    set -a
    . /etc/honeybadger/agent.env
    set +a
fi
export HONEYBADGER_APP_DIR="/opt/honeybadger"
export PYTHONPATH="$HONEYBADGER_APP_DIR:$PYTHONPATH"
cd "$HONEYBADGER_APP_DIR"
exec "$HONEYBADGER_APP_DIR/venv/bin/python3" -m agent.tui "$@"
EOF
chmod +x "$TUI_BIN"

# Setup Init / Service (systemd on Debian/Ubuntu vs OpenRC on Alpine)
if command -v systemctl >/dev/null 2>&1; then
    echo "[+] Erstelle systemd Service: $SERVICE_FILE"
    cat << EOF > "$SERVICE_FILE"
[Unit]
Description=HoneyBadger Central Patch & Container Agent
After=network.target docker.service

[Service]
Type=simple
WorkingDirectory=$AGENT_APP_DIR
EnvironmentFile=$CONFIG_DIR/agent.env
ExecStart=$AGENT_BIN
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

    systemctl daemon-reload
    systemctl enable honeybadger.service
    systemctl restart honeybadger.service
    SERVICE_MGR="active (systemd)"

elif command -v rc-service >/dev/null 2>&1; then
    OPENRC_SERVICE="/etc/init.d/honeybadger"
    echo "[+] Erstelle OpenRC Service für Alpine: $OPENRC_SERVICE"
    cat << 'EOF' > "$OPENRC_SERVICE"
#!/sbin/openrc-run

name="HoneyBadger Agent"
description="HoneyBadger Central Patch & Container Agent"
command="/usr/local/bin/honeybadger-agent"
command_background="yes"
pidfile="/run/honeybadger.pid"
output_log="/var/log/honeybadger.log"
error_log="/var/log/honeybadger.err"

depend() {{
    need net
    after firewall
}}
EOF
    chmod +x "$OPENRC_SERVICE"
    rc-update add honeybadger default >/dev/null 2>&1 || true
    rc-service honeybadger stop >/dev/null 2>&1 || true
    rc-service honeybadger start || rc-service honeybadger restart || true
    SERVICE_MGR="active (OpenRC)"
else
    echo "[!] Weder systemd noch OpenRC gefunden. Starte Agent im Hintergrund..."
    nohup "$AGENT_BIN" >/var/log/honeybadger.log 2>&1 &
    SERVICE_MGR="running (background)"
fi

echo ""
echo "=========================================================="
echo "  [✔] HoneyBadger Agent erfolgreich gestartet & gekoppelt!"
echo "  Host-ID:       $HONEYBADGER_HOST_ID"
echo "  Server:        {base_url}"
echo "  Dienst-Status: $SERVICE_MGR"
echo ""
echo "  Tipp: Tippen Sie 'honeybadger' in das Terminal,"
echo "  um die Live-Konsole (TUI) mit Logs & Updates zu öffnen!"
echo "=========================================================="
"""
    return Response(content=script, media_type="text/x-shellscript")

@router.get("/install.ps1")
async def get_windows_installer(request: Request):
    """
    Returns PowerShell script for:
    irm https://<server>/install.ps1?token=<token> | iex
    """
    base_url = resolve_base_url(request)
    token = request.query_params.get("token") or settings.fleet_enrollment_token
    host_id_arg = request.query_params.get("host_id")

    host_id_line = f'HONEYBADGER_HOST_ID={host_id_arg}' if host_id_arg else 'HONEYBADGER_HOST_ID=$env:COMPUTERNAME'

    script = f"""# HoneyBadger Windows Agent Installer (Zero-Trust)
$ErrorActionPreference = "Continue"

Write-Host "=== HoneyBadger Windows Agent & GUI Installation ===" -ForegroundColor Cyan

# Check Administrator
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {{
    Write-Warning "[-] Bitte PowerShell als Administrator ausführen!"
    exit 1
}}

$ServerUrl = "{base_url}"
$InstallDir = "C:\\Program Files\\Honeybadger"
$CommonStartup = "$env:ProgramData\\Microsoft\\Windows\\Start Menu\\Programs\\Startup"
$StartMenu = "$env:ProgramData\\Microsoft\\Windows\\Start Menu\\Programs"
$PublicDesktop = [Environment]::GetFolderPath("CommonDesktopDirectory")
if (-not $PublicDesktop) {{ $PublicDesktop = "$env:PUBLIC\\Desktop" }}

if (-not (Test-Path $InstallDir)) {{
    New-Item -Path $InstallDir -ItemType Directory -Force | Out-Null
}}

# Write Config with Zero-Trust Pairing Token (UTF-8 without BOM)
$ConfigContent = @"
HONEYBADGER_SERVER=$ServerUrl
{host_id_line}
HONEYBADGER_AGENT_TOKEN={token}
"@
$Utf8NoBom = New-Object System.Text.UTF8Encoding $False
[System.IO.File]::WriteAllText("$InstallDir\\agent.env", $ConfigContent, $Utf8NoBom)

$ProgramDataDir = "$env:ProgramData\\HoneyBadger"
if (-not (Test-Path $ProgramDataDir)) {{
    New-Item -Path $ProgramDataDir -ItemType Directory -Force | Out-Null
}}
[System.IO.File]::WriteAllText("$ProgramDataDir\\agent.env", $ConfigContent, $Utf8NoBom)

# Remove any stale credentials so the new enrollment token is immediately active
Remove-Item -Path "$InstallDir\\credentials.json" -Force -ErrorAction SilentlyContinue
Remove-Item -Path "$ProgramDataDir\\credentials.json" -Force -ErrorAction SilentlyContinue

# Stop any running agent service/processes before download so files are not locked
Write-Host "[+] Stoppe eventuell laufende Agent-Prozesse..." -ForegroundColor Yellow
sc.exe stop HoneyBadgerAgent 2>&1 | Out-Null
$existingTask = Get-ScheduledTask -TaskName "HoneyBadgerAgent" -ErrorAction SilentlyContinue
if ($existingTask) {{
    Stop-ScheduledTask -TaskName "HoneyBadgerAgent" -ErrorAction SilentlyContinue | Out-Null
}}
Start-Sleep -Seconds 1
Stop-Process -Name "honeybadger-agent" -Force -ErrorAction SilentlyContinue
Stop-Process -Name "honeybadger-tray" -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 1

Write-Host "[+] Lade Agent-Komponenten herunter..." -ForegroundColor Green
$AgentExe = "$InstallDir\\honeybadger-agent.exe"
$TrayExe = "$InstallDir\\honeybadger-tray.exe"
$IconFile = "$InstallDir\\icon.ico"

# Download binaries & icon
try {{
    Invoke-WebRequest -Uri "$ServerUrl/releases/honeybadger-agent-windows.exe" -OutFile $AgentExe -UseBasicParsing -ErrorAction Stop
    Invoke-WebRequest -Uri "$ServerUrl/releases/honeybadger-tray.exe" -OutFile $TrayExe -UseBasicParsing -ErrorAction Stop
    Invoke-WebRequest -Uri "$ServerUrl/releases/icon.ico" -OutFile $IconFile -UseBasicParsing -ErrorAction Stop
}} catch {{
    Write-Warning "[-] Fehler beim Herunterladen der Komponenten von $ServerUrl : $_"
    exit 1
}}

# Ensure WinGet (Microsoft.DesktopAppInstaller) is provisioned (critical for Windows 10 LTSC / IoT Enterprise LTSC)
$wingetSystemExe = Get-ChildItem -Path "$env:ProgramFiles\\WindowsApps\\Microsoft.DesktopAppInstaller_*_8wekyb3d8bbwe\\winget.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
$wingetCmd = Get-Command winget -ErrorAction SilentlyContinue
if (-not $wingetSystemExe -and -not $wingetCmd) {{
    Write-Host "[*] WinGet nicht gefunden (z.B. Windows 10 LTSC) - installiere WinGet + Abhaengigkeiten..." -ForegroundColor Yellow
    try {{
        $wgTemp = Join-Path $env:TEMP "HoneyBadgerWinGet"
        New-Item -ItemType Directory -Force -Path $wgTemp | Out-Null
        $release = Invoke-RestMethod -Uri "https://api.github.com/repos/microsoft/winget-cli/releases/latest" -UseBasicParsing -TimeoutSec 20
        $arch = if ([Environment]::Is64BitOperatingSystem) {{ if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") {{ "arm64" }} else {{ "x64" }} }} else {{ "x86" }}
        $msixAsset = $release.assets | Where-Object {{ $_.name -like "Microsoft.DesktopAppInstaller_*.msixbundle" }} | Select-Object -First 1
        $depsAsset = $release.assets | Where-Object {{ $_.name -eq "DesktopAppInstaller_Dependencies.zip" }} | Select-Object -First 1
        $licAsset  = $release.assets | Where-Object {{ $_.name -like "*License1.xml" }} | Select-Object -First 1

        if ($depsAsset) {{
            $depsZip = Join-Path $wgTemp "deps.zip"
            Invoke-WebRequest -Uri $depsAsset.browser_download_url -OutFile $depsZip -UseBasicParsing
            Expand-Archive -Path $depsZip -DestinationPath (Join-Path $wgTemp "deps") -Force
            Get-ChildItem -Path (Join-Path $wgTemp "deps\\$arch") -Filter "*.appx" -ErrorAction SilentlyContinue | ForEach-Object {{
                Add-AppxPackage -Path $_.FullName -ErrorAction SilentlyContinue
            }}
        }}
        if ($msixAsset) {{
            $msixPath = Join-Path $wgTemp $msixAsset.name
            Invoke-WebRequest -Uri $msixAsset.browser_download_url -OutFile $msixPath -UseBasicParsing
            if ($licAsset) {{
                $licPath = Join-Path $wgTemp $licAsset.name
                Invoke-WebRequest -Uri $licAsset.browser_download_url -OutFile $licPath -UseBasicParsing
                Add-AppxProvisionedPackage -Online -PackagePath $msixPath -LicensePath $licPath -ErrorAction SilentlyContinue | Out-Null
            }}
            Add-AppxPackage -Path $msixPath -ErrorAction SilentlyContinue
        }}
        Remove-Item -Path $wgTemp -Recurse -Force -ErrorAction SilentlyContinue
        Write-Host "[+] WinGet Provisionierung abgeschlossen." -ForegroundColor Green
    }} catch {{
        Write-Warning "[-] Automatische WinGet-Installation fehlgeschlagen: $_"
    }}
}}

# Remove legacy Scheduled Task if present and setup native Windows Service
$ServiceName = "HoneyBadgerAgent"
$existingTask = Get-ScheduledTask -TaskName $ServiceName -ErrorAction SilentlyContinue
if ($existingTask) {{
    Stop-ScheduledTask -TaskName $ServiceName -ErrorAction SilentlyContinue | Out-Null
    Unregister-ScheduledTask -TaskName $ServiceName -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
}}

Write-Host "[+] Richte echten Windows-Dienst '$ServiceName' ein..." -ForegroundColor Green
$UsePythonRuntime = $false
if (Test-Path $AgentExe) {{
    sc.exe stop $ServiceName 2>&1 | Out-Null
    Start-Sleep -Seconds 1
    sc.exe delete $ServiceName 2>&1 | Out-Null
    Start-Sleep -Seconds 1
    $binPathArg = "`"$AgentExe`""
    sc.exe create $ServiceName binPath= $binPathArg start= auto DisplayName= "HoneyBadger Patch Agent" | Out-Null
    sc.exe description $ServiceName "HoneyBadger Zero-Trust Patch & Update Management Agent (SYSTEM Service)" | Out-Null
    sc.exe failure $ServiceName reset= 86400 actions= restart/5000/restart/10000/restart/30000 | Out-Null
    $startOut = sc.exe start $ServiceName 2>&1
    $startExit = $LASTEXITCODE
    Start-Sleep -Seconds 2
    $svcState = (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue).Status
    if ($startExit -ne 0 -or $svcState -ne 'Running' -or ($startOut -join ' ') -match '4551') {{
        Write-Warning "[!] EXE-Start blockiert (z.B. Windows 11 Smart App Control / Fehler 4551). Wechsle automatisch auf signierten Python-Runtime-Modus..."
        $UsePythonRuntime = $true
    }}
}}

$TrayTarget = $TrayExe
$TrayArgs = ""
$GuiArgs = "--gui"

if ($UsePythonRuntime) {{
    $SrcDir = "$InstallDir\\src"
    $VenvDir = "$InstallDir\\venv"
    New-Item -Path $SrcDir -ItemType Directory -Force | Out-Null

    # Locate signed Python 3.11+ or install official signed Python 3.12 via WinGet
    $PyExe = (Get-Command python.exe -ErrorAction SilentlyContinue | Where-Object {{ $_.Source -notlike "*WindowsApps*" }} | Select-Object -First 1).Source
    if (-not $PyExe) {{
        $PyExe = Get-ChildItem -Path "C:\\Program Files\\Python3*", "$env:LocalAppData\\Programs\\Python\\Python3*" -Filter "python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
    }}
    if (-not $PyExe) {{
        Write-Host "[*] Installiere offiziell signiertes Python 3.12 via WinGet..." -ForegroundColor Yellow
        winget install --exact --id Python.Python.3.12 --scope machine --silent --accept-source-agreements --accept-package-agreements | Out-Null
        $PyExe = Get-ChildItem -Path "C:\\Program Files\\Python3*" -Filter "python.exe" -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | Select-Object -First 1 -ExpandProperty FullName
    }}
    if (-not $PyExe -or -not (Test-Path $PyExe)) {{
        Write-Error "[-] Python konnte nicht gefunden oder installiert werden. Fallback fehlgeschlagen."
        exit 1
    }}

    Write-Host "[+] Erstelle Python-Runtime in $VenvDir ..." -ForegroundColor Cyan
    if (-not (Test-Path "$VenvDir\\Scripts\\python.exe")) {{
        & $PyExe -m venv $VenvDir
    }}
    & "$VenvDir\\Scripts\\python.exe" -m pip install --quiet --upgrade pip
    & "$VenvDir\\Scripts\\python.exe" -m pip install --quiet websockets psutil requests pillow pystray

    $BundleFile = "$InstallDir\\agent_bundle.tar.gz"
    Invoke-WebRequest -Uri "$ServerUrl/releases/agent_bundle.tar.gz" -OutFile $BundleFile -UseBasicParsing
    tar.exe -xzf $BundleFile -C $SrcDir
    Remove-Item -Path $BundleFile -Force -ErrorAction SilentlyContinue

    $VenvPy = "$VenvDir\\Scripts\\python.exe"
    $VenvPyW = "$VenvDir\\Scripts\\pythonw.exe"
    $AgentScript = "$SrcDir\\agent\\agent_main.py"
    $TrayScript = "$SrcDir\\agent\\windows\\tray_helper.py"

    sc.exe stop $ServiceName 2>&1 | Out-Null
    sc.exe delete $ServiceName 2>&1 | Out-Null
    Start-Sleep -Seconds 1
    $pyBinPath = "`"$VenvPy`" `"$AgentScript`""
    sc.exe create $ServiceName binPath= $pyBinPath start= auto DisplayName= "HoneyBadger Patch Agent" | Out-Null
    sc.exe description $ServiceName "HoneyBadger Zero-Trust Patch & Update Management Agent (Signed Python Runtime)" | Out-Null
    sc.exe failure $ServiceName reset= 86400 actions= restart/5000/restart/10000/restart/30000 | Out-Null
    sc.exe start $ServiceName | Out-Null

    $TrayTarget = $VenvPyW
    $TrayArgs = "`"$TrayScript`""
    $GuiArgs = "`"$TrayScript`" --gui"
    Write-Host "[+] Dienst laeuft jetzt ueber signierte Python-Runtime!" -ForegroundColor Green
}}

# Setup Interactive User Tray Task (allows SYSTEM updater to restart Tray in user session)
if (Test-Path $TrayTarget) {{
    try {{
        if ($TrayArgs) {{
            $trayAction = New-ScheduledTaskAction -Execute $TrayTarget -Argument $TrayArgs
        }} else {{
            $trayAction = New-ScheduledTaskAction -Execute $TrayTarget
        }}
        $trayTrigger = New-ScheduledTaskTrigger -AtLogOn
        $trayPrincipal = New-ScheduledTaskPrincipal -GroupId "BUILTIN\\Users" -LogonType Interactive
        $traySettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
        Register-ScheduledTask -TaskName "HoneyBadgerTray" -Action $trayAction -Trigger $trayTrigger -Principal $trayPrincipal -Settings $traySettings -Force | Out-Null
    }} catch {{}}
}}

# Create Shortcuts with Icon
$WshShell = New-Object -comObject WScript.Shell

# 1. Startup Tray shortcut
$TrayShortcut = $WshShell.CreateShortcut("$CommonStartup\\HoneyBadgerTray.lnk")
$TrayShortcut.TargetPath = $TrayTarget
if ($TrayArgs) {{ $TrayShortcut.Arguments = $TrayArgs }}
$TrayShortcut.WorkingDirectory = $InstallDir
if (Test-Path $IconFile) {{ $TrayShortcut.IconLocation = $IconFile }}
$TrayShortcut.Description = "HoneyBadger User Tray Notification Helper"
$TrayShortcut.Save()

# 2. Start Menu GUI shortcut
$GuiShortcut = $WshShell.CreateShortcut("$StartMenu\\HoneyBadger.lnk")
$GuiShortcut.TargetPath = $TrayTarget
$GuiShortcut.Arguments = $GuiArgs
$GuiShortcut.WorkingDirectory = $InstallDir
if (Test-Path $IconFile) {{ $GuiShortcut.IconLocation = $IconFile }}
$GuiShortcut.Description = "HoneyBadger Client Patch & Update Console"
$GuiShortcut.Save()

# 3. Public Desktop shortcut
$DeskShortcut = $WshShell.CreateShortcut("$PublicDesktop\\HoneyBadger.lnk")
$DeskShortcut.TargetPath = $TrayTarget
$DeskShortcut.Arguments = $GuiArgs
$DeskShortcut.WorkingDirectory = $InstallDir
if (Test-Path $IconFile) {{ $DeskShortcut.IconLocation = $IconFile }}
$DeskShortcut.Description = "HoneyBadger Client Patch & Update Console"
$DeskShortcut.Save()

# Launch Tray / GUI immediately in the current user session
if (Test-Path $TrayTarget) {{
    Start-Process -FilePath $TrayTarget -ArgumentList $GuiArgs
}}

Write-Host ""
Write-Host "==========================================================" -ForegroundColor Green
Write-Host "  [✔] HoneyBadger Windows Agent & GUI erfolgreich installiert!" -ForegroundColor Green
Write-Host "  Server:   $ServerUrl" -ForegroundColor Cyan
Write-Host "  Dienst:   SYSTEM Task '$TaskName' läuft" -ForegroundColor Cyan
Write-Host "  Desktop:  'HoneyBadger' Verknüpfung angelegt" -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Green
"""
    return Response(content=script, media_type="text/plain; charset=utf-8")

@router.get("/uninstall.ps1")
async def get_windows_uninstaller(request: Request):
    """
    Returns PowerShell script for clean uninstallation on Windows:
    irm https://<server>/uninstall.ps1 | iex
    """
    script = """# HoneyBadger Windows Agent Uninstaller
$ErrorActionPreference = "Continue"

Write-Host "=== HoneyBadger Windows Deinstallation ===" -ForegroundColor Cyan

# Check Administrator
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Warning "[-] Bitte PowerShell als Administrator ausführen!"
    exit 1
}

$InstallDir = "C:\\Program Files\\Honeybadger"
$CommonStartup = "$env:ProgramData\\Microsoft\\Windows\\Start Menu\\Programs\\Startup"
$StartMenu = "$env:ProgramData\\Microsoft\\Windows\\Start Menu\\Programs"
$PublicDesktop = [Environment]::GetFolderPath("CommonDesktopDirectory")
if (-not $PublicDesktop) { $PublicDesktop = "$env:PUBLIC\\Desktop" }

# 1. Stop and remove Windows Service & legacy Scheduled Tasks
Write-Host "[+] Stoppe und entferne Dienst 'HoneyBadgerAgent' sowie geplante Aufgaben..." -ForegroundColor Yellow
sc.exe stop HoneyBadgerAgent 2>&1 | Out-Null
Start-Sleep -Seconds 2
sc.exe delete HoneyBadgerAgent 2>&1 | Out-Null

foreach ($tName in @("HoneyBadgerAgent", "HoneyBadgerTray")) {
    $existingTask = Get-ScheduledTask -TaskName $tName -ErrorAction SilentlyContinue
    if ($existingTask) {
        Stop-ScheduledTask -TaskName $tName -ErrorAction SilentlyContinue | Out-Null
        Unregister-ScheduledTask -TaskName $tName -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
    }
}

# 2. Terminate running processes (both EXE and Python-Runtime mode)
Write-Host "[+] Beende laufende Prozesse..." -ForegroundColor Yellow
Stop-Process -Name "honeybadger-agent" -Force -ErrorAction SilentlyContinue
Stop-Process -Name "honeybadger-tray" -Force -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    ($_.ExecutablePath -and $_.ExecutablePath -like "$InstallDir*") -or
    ($_.CommandLine -and $_.CommandLine -like "*$InstallDir*")
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}

# 3. Remove Shortcuts
Write-Host "[+] Entferne Verknüpfungen..." -ForegroundColor Yellow
Remove-Item -Path "$CommonStartup\\HoneyBadgerTray.lnk" -Force -ErrorAction SilentlyContinue
Remove-Item -Path "$StartMenu\\HoneyBadger.lnk" -Force -ErrorAction SilentlyContinue
Remove-Item -Path "$PublicDesktop\\HoneyBadger.lnk" -Force -ErrorAction SilentlyContinue

# 4. Remove installation files and ProgramData cache
Write-Host "[+] Entferne Installationsverzeichnis $InstallDir..." -ForegroundColor Yellow
Start-Sleep -Seconds 1
Remove-Item -Path $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -Path "$env:ProgramData\\HoneyBadger" -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "==========================================================" -ForegroundColor Green
Write-Host "  [✔] HoneyBadger Windows Agent wurde vollständig entfernt!" -ForegroundColor Green
Write-Host "==========================================================" -ForegroundColor Green
"""
    return Response(content=script, media_type="text/plain; charset=utf-8")

@router.get("/uninstall.sh")
async def get_linux_uninstaller(request: Request):
    """
    Returns bash script for clean uninstallation on Linux (Debian, Ubuntu, Alpine).
    curl -sL https://<server>/uninstall.sh | sudo bash
    """
    script = """#!/bin/sh
echo "=== HoneyBadger Linux Agent Deinstallation ==="

# Check root
if [ "$(id -u)" -ne 0 ]; then
  echo "[-] Bitte als root ausführen: curl -sL <server>/uninstall.sh | sudo sh"
  exit 1
fi

echo "[+] Stoppe und deaktiviere laufende HoneyBadger-Dienste..."

# 1. systemd stoppen und entfernen
if command -v systemctl >/dev/null 2>&1; then
    systemctl stop honeybadger.service >/dev/null 2>&1 || true
    systemctl disable honeybadger.service >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/honeybadger.service
    systemctl daemon-reload >/dev/null 2>&1 || true
    echo "  [✔] systemd Service entfernt."
fi

# 2. OpenRC stoppen und entfernen (Alpine)
if command -v rc-service >/dev/null 2>&1; then
    rc-service honeybadger stop >/dev/null 2>&1 || true
    rc-update del honeybadger default >/dev/null 2>&1 || true
    rm -f /etc/init.d/honeybadger
    echo "  [✔] OpenRC Service entfernt."
fi

# 3. Prozesse sicher beenden
pkill -f "honeybadger" >/dev/null 2>&1 || true

# 4. Dateien und Verzeichnisse entfernen
echo "[+] Entferne Programmdateien, venv und Konfigurationen..."
rm -rf /opt/honeybadger
rm -rf /etc/honeybadger
rm -f /usr/local/bin/honeybadger
rm -f /usr/local/bin/honeybadger-agent
rm -f /var/log/honeybadger.log
rm -f /var/log/honeybadger.err
rm -f /run/honeybadger.pid

echo "=========================================================="
echo "  [✔] HoneyBadger Agent wurde vollständig deinstalliert!"
echo "=========================================================="
"""
    return Response(content=script, media_type="text/x-shellscript")
