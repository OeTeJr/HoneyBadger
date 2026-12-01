import asyncio
import os
import re
import shutil
import logging
from typing import Callable, List, Dict, Any, Optional

logger = logging.getLogger("honeybadger.agent.apt")

class AptManager:
    def __init__(self):
        self.is_apt_available = shutil.which("apt-get") is not None

    async def scan_updates(self) -> List[Dict[str, Any]]:
        """Scans for available APT packages."""
        if not self.is_apt_available:
            logger.info("apt-get not available on this host.")
            return []

        updates = []
        try:
            # First update package cache quietly
            proc_update = await asyncio.create_subprocess_exec(
                "apt-get", "update", "-qq",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            await proc_update.communicate()

            # Simulate dist-upgrade to find upgradable packages
            proc = await asyncio.create_subprocess_exec(
                "apt-get", "-s", "dist-upgrade",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, _ = await proc.communicate()
            output = stdout.decode("utf-8", errors="replace")

            # Lines like: Inst nginx [1.18.0-0ubuntu1.4] (1.18.0-0ubuntu1.5 Ubuntu:20.04/focal-updates [amd64])
            pattern = re.compile(r"^Inst\s+([^\s]+)\s+\[([^\]]+)\]\s+\(([\S]+)", re.MULTILINE)
            for match in pattern.finditer(output):
                pkg_name, curr_ver, new_ver = match.groups()
                updates.append({
                    "id": pkg_name,
                    "name": pkg_name,
                    "current_version": curr_ver,
                    "new_version": new_ver,
                    "category": "apt"
                })

        except Exception as e:
            logger.error(f"Error scanning APT updates: {e}")

        return updates

    async def install_update(
        self,
        target: str,
        task_id: str,
        progress_callback: Callable[[int, str, str, bool], Any]
    ):
        """
        Executes apt-get with -o APT::Status-Fd=1 to extract real percentage values in real-time.
        Format emitted by APT: pmstatus:<pkg>:<percent>:<message>
        """
        if not self.is_apt_available:
            await progress_callback(0, f"Fehler: apt-get ist auf diesem System nicht verfügbar.", "failed", False)
            return

        env = os.environ.copy()
        env["DEBIAN_FRONTEND"] = "noninteractive"
        env["NEEDRESTART_MODE"] = "a"
        env["DEBIAN_PRIORITY"] = "critical"
        env["TERM"] = "dumb"

        base_opts = [
            "-y",
            "--auto-remove",
            "-o", "Dpkg::Options::=--force-confdef",
            "-o", "Dpkg::Options::=--force-confold"
        ]

        if target in ("all", "dist-upgrade"):
            cmd = ["apt-get"] + base_opts + ["dist-upgrade"]
        else:
            cmd = ["apt-get"] + base_opts + ["--only-upgrade", "install", target]

        await progress_callback(0, f"Starte APT-Installation für '{target}'...", "running", False)

        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env
            )

            current_pct = 10
            output_history = []

            while True:
                line_bytes = await process.stdout.readline()
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="replace").strip()
                if not line:
                    continue

                output_history.append(line)
                if len(output_history) > 30:
                    output_history.pop(0)

                # 1. Download phase: Get:1 ... / Holen:1 ...
                if line.startswith("Get:") or line.startswith("Holen:"):
                    parts = line.split()
                    pkg = parts[1] if len(parts) > 1 else ""
                    current_pct = min(40, current_pct + 2)
                    await progress_callback(current_pct, f"Lade {pkg}...", "running", False)

                # 2. Unpack phase: Preparing to unpack ... or Unpacking ...
                elif "Preparing to unpack" in line or "Vorbereitung zum Entpacken" in line:
                    current_pct = min(60, max(42, current_pct + 1))
                    await progress_callback(current_pct, line[:60], "running", False)
                elif "Unpacking " in line or "Entpacken von " in line:
                    current_pct = min(75, max(50, current_pct + 2))
                    await progress_callback(current_pct, line[:60], "running", False)

                # 3. Setup / Configure phase: Setting up ... / Richte ... ein
                elif line.startswith("Setting up ") or line.startswith("Richte ") or "Einrichten von " in line:
                    parts = line.split()
                    pkg = parts[2] if len(parts) > 2 else (parts[1] if len(parts) > 1 else "")
                    current_pct = min(92, max(75, current_pct + 2))
                    await progress_callback(current_pct, f"Konfiguriere {pkg}...", "running", False)

                # 4. Triggers phase
                elif "Processing triggers" in line or "Trigger für" in line:
                    current_pct = 95
                    await progress_callback(95, "Verarbeite System-Trigger...", "running", False)

                # 5. Fallback for pmstatus:
                elif line.startswith("pmstatus:"):
                    m = re.match(r"^pmstatus:([^:]+):([\d\.]+):(.*)$", line)
                    if m:
                        pkg, pct_str, msg = m.groups()
                        try:
                            p = min(100, max(0, int(float(pct_str))))
                        except ValueError:
                            p = current_pct
                        await progress_callback(p, f"[{pkg}] {msg.strip()}", "running", False)

            return_code = await process.wait()

            # Check if reboot is required
            reboot_required = os.path.exists("/var/run/reboot-required")

            if return_code == 0:
                await progress_callback(
                    100,
                    f"Paket '{target}' erfolgreich installiert." + (" (Neustart erforderlich)" if reboot_required else ""),
                    "success",
                    reboot_required
                )
            else:
                err_text = " | ".join(output_history[-4:]) if output_history else f"Code {return_code}"
                await progress_callback(0, f"APT Fehler (Code {return_code}): {err_text[:250]}", "failed", False)

        except Exception as e:
            logger.error(f"APT installation exception: {e}")
            await progress_callback(0, f"Ausnahmefehler bei APT: {str(e)}", "failed", False)
