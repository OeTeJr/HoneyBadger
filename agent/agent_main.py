import asyncio
import os
import sys
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import platform
import logging
from typing import Dict, Any

from agent.common.ws_client import AgentWebSocketClient
from agent.common.config import load_agent_config
from agent.updater import perform_self_update

# Platform-specific imports
is_windows = platform.system().lower() == "windows"

if is_windows:
    from agent.windows.winget_manager import WingetManager
    from agent.windows.win_update_manager import WindowsUpdateManager
    from agent.windows.process_checker import ProcessChecker
    from agent.windows.ipc import IPCServer
else:
    from agent.linux.apt_manager import AptManager
    from agent.linux.apk_manager import ApkManager
    from agent.linux.docker_manager import DockerManager

from logging.handlers import RotatingFileHandler

log_handlers = [logging.StreamHandler(sys.stdout)]
try:
    log_dir = Path("C:/Program Files/Honeybadger") if is_windows else Path("/var/log")
    if is_windows and not log_dir.exists():
        log_dir = Path(os.environ.get("ProgramData", "C:/ProgramData")) / "HoneyBadger"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "agent.log"
    file_handler = RotatingFileHandler(str(log_file), maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    log_handlers.append(file_handler)
except Exception:
    pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s", handlers=log_handlers)
logger = logging.getLogger("honeybadger.agent")

class HoneyBadgerAgent:
    def __init__(self):
        cfg = load_agent_config()
        self.server_url = cfg["server"]
        self.host_id = cfg["host_id"]
        self.token = cfg["token"]
        self.ws_client = AgentWebSocketClient(server_url=self.server_url, host_id=self.host_id, token=self.token)

        self.ws_client.on_scan = self.handle_scan
        self.ws_client.on_update = self.handle_update
        self.ws_client.on_self_update = self.handle_self_update
        self._scan_lock = asyncio.Lock()
        self.cached_updates = []

        if is_windows:
            self.winget_mgr = WingetManager()
            self.winupdate_mgr = WindowsUpdateManager()
            self.ipc_server = IPCServer()
            self.cached_updates = []

            self.ipc_server.on_request_status = self.get_agent_status_dict
            self.ipc_server.on_request_scan = self.handle_scan
            self.ipc_server.on_request_update = self.handle_update
            self.ipc_server.on_sync_updates = self.handle_sync_updates
        else:
            self.apt_mgr = AptManager()
            self.apk_mgr = ApkManager()
            self.docker_mgr = DockerManager()

    async def start(self):
        logger.info(f"Starting HoneyBadger Agent for {platform.system()}...")
        if is_windows:
            # Start local IPC server for user Tray Helper
            await self.ipc_server.start()

        # Start periodic daily scan background loop (every 24 hours)
        asyncio.create_task(self.periodic_scan_loop())

        # Connect WebSocket to server
        await self.ws_client.connect_and_listen()

    async def periodic_scan_loop(self):
        """Runs periodic system update scan every 24 hours."""
        interval_seconds = int(os.getenv("HONEYBADGER_SCAN_INTERVAL_HOURS", "24")) * 3600
        while True:
            await asyncio.sleep(interval_seconds)
            try:
                logger.info("Executing scheduled periodic update scan...")
                if self.ws_client and self.ws_client.ws:
                    await self.ws_client._safe_run_scan()
            except Exception as e:
                logger.error(f"Error in periodic scan loop: {e}")

    def _save_local_state(self):
        if not is_windows:
            return
        try:
            import json
            state_dir = Path(os.environ.get("ProgramData", "C:/ProgramData")) / "HoneyBadger"
            state_dir.mkdir(parents=True, exist_ok=True)
            state_file = state_dir / "state.json"
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump(self.get_agent_status_dict(), f, ensure_ascii=False)
        except Exception as e:
            logger.debug(f"Could not write local state.json: {e}")

    def get_agent_status_dict(self):
        cfg = load_agent_config()
        token = getattr(self.ws_client, "token", None) or cfg.get("token", "")
        is_conn = bool(self.ws_client and getattr(self.ws_client, "is_connected", False))
        return {
            "host_id": self.host_id,
            "server": self.server_url,
            "connected": is_conn,
            "paired": bool(token and token.startswith("hb_sec_")),
            "updates": getattr(self, "cached_updates", [])
        }

    async def handle_scan(self) -> list:
        if self._scan_lock.locked():
            logger.info("Scan already in progress, waiting for completion...")
            async with self._scan_lock:
                return getattr(self, "cached_updates", [])

        async with self._scan_lock:
            return await self._execute_scan()

    async def _execute_scan(self) -> list:
        logger.info("Handling scan command...")
        all_updates = []

        if is_windows:
            winget_updates = []
            seen_ids = set()

            # 1. Try scanning via connected user-space Tray Helper (captures user-installed apps)
            if hasattr(self, "ipc_server") and self.ipc_server.active_clients:
                try:
                    logger.info("Requesting Winget scan via connected user session Tray Helper...")
                    user_w_updates = await self.ipc_server.request_user_winget_scan(timeout=30.0)
                    for u in (user_w_updates or []):
                        uid = u.get("id")
                        if uid and uid not in seen_ids:
                            seen_ids.add(uid)
                            winget_updates.append(u)
                except Exception as e:
                    logger.debug(f"Tray Helper Winget scan failed: {e}")

            # 2. Also run direct winget scan to catch machine-wide packages or when tray helper has none
            if self.winget_mgr.is_available():
                try:
                    direct_w_updates = await self.winget_mgr.scan_updates()
                    for u in (direct_w_updates or []):
                        uid = u.get("id")
                        if uid and uid not in seen_ids:
                            seen_ids.add(uid)
                            winget_updates.append(u)
                except Exception as e:
                    logger.warning(f"Direct winget scan error: {e}")
            elif not winget_updates:
                logger.warning("Winget (Windows-Paket-Manager) ist auf diesem System nicht installiert.")
                winget_updates.append({
                    "id": "notice-winget-missing",
                    "name": "Hinweis: Winget (App-Installer) nicht installiert",
                    "current_version": "nicht gefunden",
                    "new_version": "optional",
                    "category": "notice"
                })

            all_updates.extend(winget_updates)

            # Windows Updates
            win_updates = await self.winupdate_mgr.scan_updates()
            all_updates.extend(win_updates)
            self.cached_updates = all_updates
            self._save_local_state()

            if hasattr(self, "ipc_server"):
                await self.ipc_server.broadcast({
                    "type": "updates_changed",
                    "updates": all_updates
                })
        else:
            # APT scan (Debian/Ubuntu)
            apt_updates = await self.apt_mgr.scan_updates()
            all_updates.extend(apt_updates)
            # APK scan (Alpine Linux)
            apk_updates = await self.apk_mgr.scan_updates()
            all_updates.extend(apk_updates)
            # Docker scan
            docker_updates = await self.docker_mgr.scan_updates()
            all_updates.extend(docker_updates)

        # Synchronize fresh scan results directly with HoneyBadger server
        if self.ws_client and getattr(self.ws_client, "is_connected", False):
            try:
                from agent.common.protocol import create_scan_result_message
                msg = create_scan_result_message(self.host_id, all_updates)
                await self.ws_client.send_raw(msg)
                logger.info(f"Synchronized {len(all_updates)} updates to HoneyBadger server.")
            except Exception as e:
                logger.warning(f"Could not synchronize scan results to server: {e}")

        return all_updates

    async def handle_sync_updates(self, updates: list):
        logger.info(f"Received {len(updates)} synced updates from GUI/Tray.")
        self.cached_updates = updates
        if self.ws_client and getattr(self.ws_client, "is_connected", False):
            try:
                from agent.common.protocol import create_scan_result_message
                msg = create_scan_result_message(self.host_id, updates)
                await self.ws_client.send_raw(msg)
                logger.info(f"Forwarded {len(updates)} updates from GUI/Tray to HoneyBadger server.")
            except Exception as e:
                logger.warning(f"Could not forward GUI updates to server: {e}")

    async def _ensure_process_closed_or_prompt(
        self,
        pkg_id: str,
        pkg_name: str,
        task_id: str,
        category: str,
        progress_cb
    ) -> bool:
        """Checks if target process is running and prompts user via Tray Helper. Returns True if safe to proceed."""
        is_running, pname, pids = ProcessChecker.is_target_running(pkg_id)
        if not is_running:
            return True

        logger.info(f"Target process '{pname}' is currently running (PIDs: {pids}). Prompting user via Tray Helper...")
        await self.ws_client.send_progress(
            task_id=task_id,
            target=pkg_name,
            category=category,
            status="waiting_user",
            progress_percent=0,
            message=f"Warte auf Benutzer-Freigabe ({pname} geöffnet)..."
        )
        action = await self.ipc_server.prompt_user_close(
            target_name=pkg_name,
            process_name=pname or pkg_id,
            task_id=task_id
        )
        logger.info(f"User response from Tray Helper: {action}")
        if action == "proceed":
            await progress_cb(5, f"Schließe {pname} für Update...", "running", False)
            ProcessChecker.terminate_target(pname)
            await asyncio.sleep(1)
            return True
        return False

    async def _upgrade_winget_package(self, pkg_id: str, task_id: str, progress_cb, has_tray: bool) -> bool:
        """Runs winget upgrade as SYSTEM, falling back to user-session Tray Helper and then SYSTEM install on UAC elevation."""
        res = await self.winget_mgr.install_update(
            pkg_id, task_id, progress_cb, suppress_not_found_fail=has_tray
        )
        if res == "success":
            return True
        if res == "not_found_in_scope" and has_tray:
            logger.info(f"Delegating winget upgrade for '{pkg_id}' to user-session Tray Helper...")
            await progress_cb(15, f"Delegiere '{pkg_id}' an Benutzersitzung...", "running", False)
            u_res = await self.ipc_server.request_user_winget_upgrade(pkg_id, task_id, progress_cb)
            logger.info(f"User-session winget upgrade result for '{pkg_id}': {u_res}")
            if u_res == "success":
                return True
            if u_res == "elevation_required":
                logger.info(f"User-session winget upgrade for '{pkg_id}' required elevation; running 'winget install' as SYSTEM...")
                await progress_cb(25, f"'{pkg_id}' erfordert Admin-Rechte – installiere über SYSTEM-Dienst...", "running", False)
                sys_res = await self.winget_mgr.install_update(
                    pkg_id, task_id, progress_cb, force_install=True
                )
                return sys_res == "success"
        return False

    async def handle_update(self, cmd: Dict[str, Any]):
        task_id = cmd.get("task_id", "upd-unknown")
        target = cmd.get("target", "")
        category = cmd.get("category", "")

        logger.info(f"Handling update command: task_id={task_id}, target={target}, category={category}")

        async def progress_cb(pct: int, msg: str, status: str = "running", requires_reboot: bool = False):
            await self.ws_client.send_progress(
                task_id=task_id,
                target=target,
                category=category,
                status=status,
                progress_percent=pct,
                message=msg,
                requires_reboot=requires_reboot
            )
            if is_windows and hasattr(self, "ipc_server"):
                await self.ipc_server.broadcast_progress(
                    task_id=task_id,
                    target=target,
                    category=category,
                    status=status,
                    progress_percent=pct,
                    message=msg,
                    requires_reboot=requires_reboot
                )
                if requires_reboot and status == "success":
                    logger.info("Patch requires reboot; notifying user via Tray Helper...")
                    await self.ipc_server.notify_reboot_required()

        if is_windows:
            # Process running check before single winget update
            if category == "winget" and target != "all":
                can_proceed = await self._ensure_process_closed_or_prompt(target, target, task_id, category, progress_cb)
                if not can_proceed:
                    await progress_cb(0, f"Update von {target} durch Benutzer um 1 Std. verschoben.", "failed", False)
                    return

            has_tray = bool(hasattr(self, "ipc_server") and self.ipc_server.active_clients)
            if category == "all" or target == "all":
                any_failed = False
                last_err = ""
                reboot_needed = False

                # Upgrade winget first (scaled 10-55%)
                async def winget_cb(pct: int, msg: str, status: str = "running", req_reb: bool = False):
                    nonlocal any_failed, last_err, reboot_needed
                    if req_reb:
                        reboot_needed = True
                    if status == "failed":
                        any_failed = True
                        last_err = msg
                    scaled = int(10 + (pct * 0.45))
                    s = "running" if status in ("success", "failed") else status
                    await progress_cb(scaled, f"[Winget] {msg}", s, req_reb)

                # Upgrade each discovered winget package individually (handles mixed SYSTEM + User scope cleanly)
                winget_pkgs = [u for u in (self.cached_updates or []) if u.get("category") == "winget"]
                if not winget_pkgs and not self.cached_updates:
                    await self._execute_scan()
                    winget_pkgs = [u for u in (self.cached_updates or []) if u.get("category") == "winget"]

                if winget_pkgs:
                    total_w = len(winget_pkgs)
                    for idx, pkg in enumerate(winget_pkgs, start=1):
                        pkg_id = pkg.get("id", "")
                        pkg_name = pkg.get("name", pkg_id)
                        can_proceed = await self._ensure_process_closed_or_prompt(pkg_id, pkg_name, task_id, "all", progress_cb)
                        if not can_proceed:
                            any_failed = True
                            last_err = f"{pkg_name} durch Benutzer verschoben"
                            await winget_cb(
                                int(idx / total_w * 90),
                                f"[{idx}/{total_w}] {pkg_name} übersprungen (vom Benutzer verschoben).",
                                "running",
                                False
                            )
                            continue
                        await winget_cb(
                            int((idx - 1) / total_w * 90),
                            f"[{idx}/{total_w}] Aktualisiere {pkg_name}...",
                            "running",
                            False
                        )
                        w_ok = await self._upgrade_winget_package(pkg_id, task_id, winget_cb, has_tray)
                        if not w_ok:
                            any_failed = True
                else:
                    await winget_cb(100, "Keine Winget-Updates ausstehend.", "running", False)

                # Then Windows Updates (scaled 55-100%)
                async def winupd_cb(pct: int, msg: str, status: str = "running", req_reb: bool = False):
                    nonlocal any_failed, last_err, reboot_needed
                    if req_reb:
                        reboot_needed = True
                    if status == "failed":
                        any_failed = True
                        last_err = msg
                    scaled = int(55 + (pct * 0.45))
                    s = "running" if status in ("success", "failed") else status
                    await progress_cb(scaled, f"[Windows Update] {msg}", s, req_reb)

                await winupd_cb(0, "Starte Windows Updates...", "running", False)
                winupd_ok = await self.winupdate_mgr.install_update("all", task_id, winupd_cb)
                if not winupd_ok:
                    any_failed = True

                if any_failed:
                    await progress_cb(0, f"Update unvollständig/fehlgeschlagen: {last_err or 'Siehe Agent-Log'}", "failed", reboot_needed)
                else:
                    await progress_cb(100, "Alle Windows- und Software-Updates abgeschlossen.", "success", reboot_needed)
            elif category == "winget":
                await self._upgrade_winget_package(target, task_id, progress_cb, has_tray)
            elif category == "windows_update":
                await self.winupdate_mgr.install_update(target, task_id, progress_cb)
            else:
                await progress_cb(0, f"Unbekannte Kategorie für Windows: {category}", "failed", False)

        else:
            # Linux (Auto-detect package manager if mismatch or category=='all')
            if category == "apt":
                if self.apt_mgr.is_apt_available:
                    await self.apt_mgr.install_update(target, task_id, progress_cb)
                elif self.apk_mgr.is_apk_available:
                    logger.info("apt was requested but apk is present on Alpine; using apk manager.")
                    await self.apk_mgr.install_update(target, task_id, progress_cb)
                else:
                    await self.apt_mgr.install_update(target, task_id, progress_cb)
            elif category == "apk":
                if self.apk_mgr.is_apk_available:
                    await self.apk_mgr.install_update(target, task_id, progress_cb)
                elif self.apt_mgr.is_apt_available:
                    await self.apt_mgr.install_update(target, task_id, progress_cb)
                else:
                    await self.apk_mgr.install_update(target, task_id, progress_cb)
            elif category == "docker":
                await self.docker_mgr.update_container(target, task_id, progress_cb)
            elif target == "all" or category in ("all", "linux"):
                any_failed = False
                last_err = ""
                reboot_needed = False

                if not self.cached_updates:
                    await self._execute_scan()
                docker_pkgs = [u for u in (self.cached_updates or []) if u.get("category") == "docker"]
                os_scale = 0.55 if docker_pkgs else 1.0

                async def os_cb(pct: int, msg: str, status: str = "running", req_reb: bool = False):
                    nonlocal any_failed, last_err, reboot_needed
                    if req_reb:
                        reboot_needed = True
                    if status == "failed":
                        any_failed = True
                        last_err = msg
                    scaled = int(pct * os_scale)
                    s = "running" if (docker_pkgs or status in ("success", "failed")) else status
                    if not docker_pkgs and status in ("success", "failed"):
                        s = "running"
                    await progress_cb(scaled, msg, s, req_reb)

                if self.apk_mgr.is_apk_available:
                    await self.apk_mgr.install_update(target, task_id, os_cb)
                elif self.apt_mgr.is_apt_available:
                    await self.apt_mgr.install_update(target, task_id, os_cb)
                elif not docker_pkgs:
                    await progress_cb(0, "Kein unterstützter Paketmanager (apk/apt) gefunden.", "failed", False)
                    return

                if docker_pkgs:
                    total_d = len(docker_pkgs)
                    for idx, d_pkg in enumerate(docker_pkgs, start=1):
                        d_id = d_pkg.get("id", "")
                        d_name = d_pkg.get("name", d_id)

                        async def docker_cb(pct: int, msg: str, status: str = "running", req_reb: bool = False):
                            nonlocal any_failed, last_err, reboot_needed
                            if req_reb:
                                reboot_needed = True
                            if status == "failed":
                                any_failed = True
                                last_err = msg
                            base = 55 + ((idx - 1) / total_d) * 45
                            span = 45 / total_d
                            scaled = int(base + (pct / 100.0) * span)
                            s = "running" if status in ("success", "failed") else status
                            await progress_cb(min(99, scaled), f"[Docker {idx}/{total_d}] {msg}", s, req_reb)

                        await docker_cb(0, f"Aktualisiere Container {d_name}...", "running", False)
                        await self.docker_mgr.update_container(d_id, task_id, docker_cb)

                if any_failed:
                    await progress_cb(0, f"Update unvollständig/fehlgeschlagen: {last_err or 'Siehe Agent-Log'}", "failed", reboot_needed)
                else:
                    await progress_cb(100, "Alle Linux- und Docker-Updates abgeschlossen.", "success", reboot_needed)
            else:
                await progress_cb(0, f"Unbekannte Kategorie für Linux: {category}", "failed", False)

        # Trigger automatic post-update scan to refresh the server database
        if self.ws_client:
            logger.info("Update finished. Performing automatic post-update scan...")
            asyncio.create_task(self.ws_client._safe_run_scan())

    async def handle_self_update(self, cmd: Dict[str, Any]):
        download_url = cmd.get("download_url")
        version = cmd.get("version", "latest")
        if not download_url:
            logger.error("Self-update command missing download_url.")
            return

        logger.info(f"Starting self-update to version {version}...")
        if self.ws_client:
            try:
                await self.ws_client.send_progress(
                    task_id=f"self-upd-{version}",
                    target=f"Agent v{version}",
                    category="self_update",
                    status="running",
                    progress_percent=30,
                    message=f"Lade Agent v{version} herunter und starte neu..."
                )
            except Exception as e:
                logger.debug(f"Could not send self-update progress: {e}")
        await asyncio.to_thread(perform_self_update, download_url, version)

def main():
    if is_windows:
        from agent.windows.win_service import run_as_windows_service

        def _service_entry(stop_event):
            agent = HoneyBadgerAgent()

            async def _runner():
                agent_task = asyncio.create_task(agent.start())
                while not stop_event.is_set() and not agent_task.done():
                    await asyncio.sleep(0.5)
                if not agent_task.done():
                    logger.info("Windows Service stop requested, shutting down agent...")
                    if agent.ws_client:
                        agent.ws_client.stop()
                        if agent.ws_client.ws:
                            try:
                                await agent.ws_client.ws.close()
                            except Exception:
                                pass
                    agent_task.cancel()
                    try:
                        await agent_task
                    except asyncio.CancelledError:
                        pass

            asyncio.run(_runner())

        if run_as_windows_service("HoneyBadgerAgent", _service_entry):
            return

    agent = HoneyBadgerAgent()
    try:
        asyncio.run(agent.start())
    except KeyboardInterrupt:
        logger.info("Agent stopped by user.")

if __name__ == "__main__":
    main()
