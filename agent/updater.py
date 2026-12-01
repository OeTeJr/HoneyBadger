import asyncio
import os
import sys
import logging
import platform
import subprocess
import requests

logger = logging.getLogger("honeybadger.updater")

def perform_self_update(download_url: str, version: str) -> bool:
    """
    Downloads new binary and launches helper updater script to replace binary and restart.
    """
    try:
        from agent.common.config import load_agent_config
        cfg = load_agent_config()
        server_url = cfg.get("server", "").rstrip("/")

        # Ensure absolute URL
        if download_url.startswith("/"):
            download_url = f"{server_url}{download_url}"

        current_exe = os.path.abspath(sys.argv[0])
        exe_dir = os.path.dirname(current_exe)
        is_windows = platform.system().lower() == "windows"
        is_frozen = getattr(sys, "frozen", False)

        current_pid = os.getpid()

        if is_windows and not is_frozen:
            # Windows Python-Runtime mode (e.g. Windows 11 Smart App Control fallback)
            install_dir = r"C:\Program Files\Honeybadger"
            if not os.path.isdir(install_dir):
                install_dir = os.path.abspath(os.path.join(exe_dir, "..", ".."))
            bundle_url = download_url.replace("honeybadger-agent-windows.exe", "agent_bundle.tar.gz")
            new_bundle = os.path.join(install_dir, "agent_new.tar.gz")
            logger.info(f"Python-Runtime self-update: downloading {bundle_url} to {new_bundle}...")

            resp = requests.get(bundle_url, stream=True, timeout=90)
            resp.raise_for_status()
            with open(new_bundle, "wb") as f:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        f.write(chunk)

            src_dir = os.path.join(install_dir, "src")
            os.makedirs(src_dir, exist_ok=True)
            updater_bat = os.path.join(install_dir, "updater.bat")
            bat_content = f"""@echo off
setlocal
cd /d "{install_dir}"
echo [%DATE% %TIME%] Python-Runtime Updater gestartet. PID: {current_pid} >> updater.log
ping 127.0.0.1 -n 3 >nul
sc.exe stop HoneyBadgerAgent >nul 2>&1
ping 127.0.0.1 -n 3 >nul
taskkill /f /im honeybadger-tray.exe >nul 2>&1
if exist "{new_bundle}" (
    tar.exe -xzf "{new_bundle}" -C "{src_dir}" >> updater.log 2>&1
    del "{new_bundle}" >nul 2>&1
)
sc.exe start HoneyBadgerAgent >> updater.log 2>&1
schtasks.exe /run /tn "HoneyBadgerTray" >nul 2>&1
echo [%DATE% %TIME%] Python-Runtime Update abgeschlossen. >> updater.log
del "%~f0"
"""
            with open(updater_bat, "w") as f:
                f.write(bat_content)

            base_flags = subprocess.DETACHED_PROCESS | 0x08000000
            try:
                subprocess.Popen(["cmd.exe", "/c", updater_bat], close_fds=True, creationflags=base_flags | 0x01000000)
            except OSError:
                subprocess.Popen(["cmd.exe", "/c", updater_bat], close_fds=True, creationflags=base_flags)
            os._exit(0)

        elif is_windows:
            agent_new = os.path.join(exe_dir, "agent_new.exe")
            tray_new = os.path.join(exe_dir, "tray_new.exe")

            # 1. Download new agent binary
            logger.info(f"Downloading new agent version {version} from {download_url}...")
            r_agent = requests.get(download_url, stream=True, timeout=90)
            r_agent.raise_for_status()
            with open(agent_new, "wb") as f:
                for chunk in r_agent.iter_content(chunk_size=65536):
                    if chunk:
                        f.write(chunk)

            # 2. Also download new tray helper binary (cache-busted via ?v= for Cloudflare)
            tray_url = f"{server_url}/releases/honeybadger-tray.exe?v={version}"
            try:
                r_tray = requests.get(tray_url, stream=True, timeout=90)
                if r_tray.status_code == 200:
                    with open(tray_new, "wb") as f:
                        for chunk in r_tray.iter_content(chunk_size=65536):
                            if chunk:
                                f.write(chunk)
            except Exception as e:
                logger.warning(f"Could not download updated tray helper: {e}")

            logger.info("Download completed. Spawning companion updater script...")

            updater_bat = os.path.join(exe_dir, "updater.bat")
            agent_target = os.path.join(exe_dir, "honeybadger-agent.exe")
            tray_target = os.path.join(exe_dir, "honeybadger-tray.exe")

            bat_content = f"""@echo off
setlocal
cd /d "{exe_dir}"
echo [%DATE% %TIME%] Updater gestartet. PID: {current_pid} >> updater.log

:: Warte 2 Sekunden, bis der Hauptprozess sich beendet
ping 127.0.0.1 -n 3 >nul

:: Beende Agent-Dienst und eventuell verbleibende Agent-Prozesse
sc.exe stop HoneyBadgerAgent >nul 2>&1
ping 127.0.0.1 -n 3 >nul
taskkill /f /im honeybadger-agent.exe >nul 2>&1
ping 127.0.0.1 -n 2 >nul

:: Ersetze honeybadger-agent.exe mit Retry-Schleife
if not exist "{agent_new}" goto copy_tray
set RETRIES=0
:copy_agent_loop
copy /y "{agent_new}" "{agent_target}" >> updater.log 2>&1
if not errorlevel 1 (
    echo [%DATE% %TIME%] honeybadger-agent.exe erfolgreich ersetzt. >> updater.log
    del "{agent_new}" >nul 2>&1
    goto copy_tray
)
set /a RETRIES+=1
if %RETRIES% geq 20 (
    echo [%DATE% %TIME%] FEHLER: Konnte honeybadger-agent.exe nach 20 Versuchen nicht ersetzen. >> updater.log
    goto copy_tray
)
taskkill /f /im honeybadger-agent.exe >nul 2>&1
ping 127.0.0.1 -n 2 >nul
goto copy_agent_loop

:copy_tray
if not exist "{tray_new}" goto restart_service
taskkill /f /im honeybadger-tray.exe >nul 2>&1
ping 127.0.0.1 -n 2 >nul
set TRAY_RETRIES=0
:copy_tray_loop
copy /y "{tray_new}" "{tray_target}" >> updater.log 2>&1
if not errorlevel 1 (
    echo [%DATE% %TIME%] honeybadger-tray.exe erfolgreich ersetzt. >> updater.log
    del "{tray_new}" >nul 2>&1
    goto restart_service
)
set /a TRAY_RETRIES+=1
if %TRAY_RETRIES% geq 10 (
    echo [%DATE% %TIME%] WARNUNG: honeybadger-tray.exe konnte nicht ersetzt werden. >> updater.log
    goto restart_service
)
taskkill /f /im honeybadger-tray.exe >nul 2>&1
ping 127.0.0.1 -n 2 >nul
goto copy_tray_loop

:restart_service
echo [%DATE% %TIME%] Starte Agent-Dienst neu... >> updater.log
sc.exe start HoneyBadgerAgent >> updater.log 2>&1
if errorlevel 1 (
    echo [%DATE% %TIME%] sc.exe start fehlgeschlagen, versuche schtasks... >> updater.log
    powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$t = Get-ScheduledTask -TaskName 'HoneyBadgerAgent' -ErrorAction SilentlyContinue; if ($t -and $t.Settings.MultipleInstances -ne 'Parallel') {{ $t.Settings.MultipleInstances = 'Parallel'; Set-ScheduledTask -InputObject $t | Out-Null }}" >> updater.log 2>&1
    schtasks.exe /run /tn "HoneyBadgerAgent" >> updater.log 2>&1
)
ping 127.0.0.1 -n 3 >nul
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "if (-not (Get-Process -Name 'honeybadger-agent' -ErrorAction SilentlyContinue)) {{ exit 1 }}"
if errorlevel 1 (
    echo [%DATE% %TIME%] Agent laeuft noch nicht, starte direkt: honeybadger-agent.exe >> updater.log
    start "" "{agent_target}"
)
schtasks.exe /run /tn "HoneyBadgerTray" >nul 2>&1
echo [%DATE% %TIME%] Update abgeschlossen. >> updater.log
del "%~f0"
"""
            with open(updater_bat, "w") as f:
                f.write(bat_content)

            base_flags = subprocess.DETACHED_PROCESS | 0x08000000  # CREATE_NO_WINDOW
            try:
                subprocess.Popen(["cmd.exe", "/c", updater_bat], close_fds=True, creationflags=base_flags | 0x01000000)  # CREATE_BREAKAWAY_FROM_JOB
            except OSError:
                subprocess.Popen(["cmd.exe", "/c", updater_bat], close_fds=True, creationflags=base_flags)
            logger.info("Companion updater started. Forcing immediate process exit for replacement.")
            os._exit(0)

        else:
            # Linux self-update: extract bundle synchronously before exiting (avoids systemd cgroup killing companion script)
            import shutil
            import tarfile
            app_dir = os.environ.get("HONEYBADGER_APP_DIR", "/opt/honeybadger")
            if not os.path.isdir(app_dir):
                app_dir = os.path.abspath(os.path.join(exe_dir, ".."))
            new_bundle = os.path.join(app_dir, "agent_new.tar.gz")
            logger.info(f"Downloading new agent version {version} from {download_url} to {new_bundle}...")

            resp = requests.get(download_url, stream=True, timeout=90)
            resp.raise_for_status()

            with open(new_bundle, "wb") as f:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        f.write(chunk)

            with tarfile.open(new_bundle, "r:gz") as tar:
                tar.extractall(path=app_dir)
            try:
                os.remove(new_bundle)
            except OSError:
                pass
            logger.info(f"Extracted agent v{version} into {app_dir}.")

            if shutil.which("systemctl") and os.path.exists("/etc/systemd/system/honeybadger.service"):
                logger.info("Exiting so systemd (Restart=always) restarts honeybadger.service with updated code.")
                os._exit(0)
            elif shutil.which("rc-service"):
                subprocess.Popen(
                    ["/bin/sh", "-c", "sleep 1; rc-service honeybadger restart >/dev/null 2>&1 || true"],
                    close_fds=True,
                    start_new_session=True,
                )
                os._exit(0)
            else:
                logger.info("Re-execing Linux agent process directly...")
                os.execv(sys.executable, [sys.executable, "-m", "agent.agent_main"])

    except Exception as e:
        logger.error(f"Self-update failed: {e}")
        return False
