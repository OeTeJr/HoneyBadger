import asyncio
import os
import re
import shutil
import logging
from typing import Callable, List, Dict, Any, Optional

logger = logging.getLogger("honeybadger.agent.apk")

class ApkManager:
    def __init__(self):
        self.is_apk_available = shutil.which("apk") is not None

    async def scan_updates(self) -> List[Dict[str, Any]]:
        """Scans for available Alpine APK packages using 'apk update' and 'apk list -u' / 'apk version -a -l <'."""
        if not self.is_apk_available:
            return []

        updates = []
        found_ids = set()
        try:
            # 1. Update repository indexes quietly
            proc_update = await asyncio.create_subprocess_exec(
                "apk", "update", "-q",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            await proc_update.communicate()

            # 2. Strategy A: 'apk list -u' (Alpine 3.13+)
            # Example: curl-8.9.0-r0 x86_64 {curl} (curl) [upgradable from: 8.5.0-r0]
            try:
                proc_list = await asyncio.create_subprocess_exec(
                    "apk", "list", "-u",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE
                )
                stdout_list, _ = await proc_list.communicate()
                out_list = stdout_list.decode("utf-8", errors="replace")
                for line in out_list.splitlines():
                    line = line.strip()
                    if not line or "upgradable from:" not in line:
                        continue
                    m = re.match(r"^([^\s]+)-([0-9][^\s]*)\s+.*\[upgradable from:\s*([^\s\]]+)\]", line)
                    if m:
                        pkg_name = m.group(1)
                        new_ver = m.group(2)
                        curr_ver = m.group(3)
                        if pkg_name not in found_ids:
                            found_ids.add(pkg_name)
                            updates.append({
                                "id": pkg_name,
                                "name": pkg_name,
                                "current_version": curr_ver,
                                "new_version": new_ver,
                                "category": "apk"
                            })
            except Exception as e:
                logger.debug(f"apk list -u query error: {e}")

            # 3. Strategy B: 'apk version -a -l <' (Checks ALL installed packages, not just world)
            # Output format:
            # curl-8.5.0-r0            < 8.9.0-r0
            proc = await asyncio.create_subprocess_exec(
                "apk", "version", "-a", "-l", "<",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, _ = await proc.communicate()
            output = stdout.decode("utf-8", errors="replace")

            # Fallback to without -a if output was empty
            if not output.strip() and not updates:
                proc_u = await asyncio.create_subprocess_exec(
                    "apk", "version", "-u", "-l", "<",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE
                )
                stdout_u, _ = await proc_u.communicate()
                output = stdout_u.decode("utf-8", errors="replace")

            for line in output.splitlines():
                line = line.strip()
                if not line or line.startswith("Installed:") or "<" not in line:
                    continue

                parts = line.split("<", 1)
                installed_part = parts[0].strip()
                available_part = parts[1].strip().split()[0] if parts[1].strip() else ""

                # Extract package name and version: e.g. curl-8.5.0-r0 -> name: curl, ver: 8.5.0-r0
                match = re.match(r"^(.+)-([0-9].*)$", installed_part)
                if match:
                    pkg_name, curr_ver = match.group(1), match.group(2)
                else:
                    pkg_name = installed_part
                    curr_ver = installed_part

                if pkg_name not in found_ids:
                    found_ids.add(pkg_name)
                    updates.append({
                        "id": pkg_name,
                        "name": pkg_name,
                        "current_version": curr_ver,
                        "new_version": available_part,
                        "category": "apk"
                    })

        except Exception as e:
            logger.error(f"Error scanning APK updates: {e}")

        return updates

    async def install_update(
        self,
        target: str,
        task_id: str,
        progress_callback: Callable[[int, str, str, bool], Any]
    ):
        """
        Executes 'apk upgrade' (for all) or 'apk add --upgrade <pkg>'.
        Streams output and calculates percentage values.
        """
        if not self.is_apk_available:
            await progress_callback(0, "apk ist auf diesem System nicht verfügbar.", "failed", False)
            return

        if target in ("all", "upgrade"):
            cmd = ["apk", "upgrade", "--no-interactive"]
            await progress_callback(10, "Starte vollständiges Alpine System-Upgrade...", "running", False)
        else:
            cmd = ["apk", "add", "--upgrade", target, "--no-interactive"]
            await progress_callback(10, f"Starte APK-Aktualisierung für '{target}'...", "running", False)

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT
            )

            # APK prints lines like: (1/5) Upgrading curl (8.5.0-r0 -> 8.9.0-r0)
            pattern_step = re.compile(r"^\((\d+)/(\d+)\)\s+(Upgrading|Installing|Purging)\s+([^\s]+)")

            last_pct = 15
            requires_reboot = False

            while True:
                line_bytes = await proc.stdout.readline()
                if not line_bytes:
                    break

                line = line_bytes.decode("utf-8", errors="replace").strip()
                if not line:
                    continue

                if "kernel" in line.lower() or "linux" in line.lower():
                    requires_reboot = True

                match = pattern_step.match(line)
                if match:
                    curr_idx = int(match.group(1))
                    total_idx = int(match.group(2))
                    action = match.group(3)
                    pkg = match.group(4)

                    pct = int(15 + (curr_idx / max(1, total_idx)) * 80)
                    last_pct = max(last_pct, min(95, pct))
                    await progress_callback(last_pct, f"{action} {pkg} ({curr_idx}/{total_idx})...", "running", requires_reboot)
                elif "OK:" in line:
                    await progress_callback(98, line, "running", requires_reboot)

            await proc.wait()

            if proc.returncode == 0:
                await progress_callback(100, f"Erfolgreich aktualisiert: {target}", "success", requires_reboot)
            else:
                await progress_callback(last_pct, f"APK fehlgeschlagen (Exit Code {proc.returncode})", "failed", requires_reboot)

        except Exception as e:
            logger.error(f"Error executing APK update: {e}")
            await progress_callback(0, f"Ausnahmefehler: {str(e)}", "failed", False)
