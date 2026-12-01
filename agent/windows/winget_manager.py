import sys
import asyncio
import os
import re
import shutil
import logging
import subprocess
from typing import Callable, List, Dict, Any

logger = logging.getLogger("honeybadger.agent.winget")
CREATE_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

def decode_output(raw_bytes: bytes) -> str:
    """Decodes subprocess bytes with proper Windows fallback for Umlauts (CP850 / CP1252 / UTF-8)."""
    if not raw_bytes:
        return ""
    try:
        text = raw_bytes.decode("utf-8")
        if "\ufffd" not in text:
            return text
    except UnicodeDecodeError:
        pass
    try:
        return raw_bytes.decode("cp850")
    except UnicodeDecodeError:
        pass
    try:
        return raw_bytes.decode("windows-1252")
    except UnicodeDecodeError:
        pass
    return raw_bytes.decode("utf-8", errors="replace")

def parse_winget_list_output(output: str) -> List[Dict[str, Any]]:
    """Parses `winget list --upgrade-available` output using column header offsets with regex fallback."""
    updates: List[Dict[str, Any]] = []
    if not output:
        return updates

    # Normalize carriage returns from winget progress spinners (\r)
    cleaned_lines: List[str] = []
    for raw_line in output.splitlines():
        if "\r" in raw_line:
            raw_line = raw_line.split("\r")[-1]
        cleaned_lines.append(raw_line)

    header_idx = -1
    for i, line in enumerate(cleaned_lines):
        if "---" in line and len(line.strip()) >= 10 and i > 0:
            header_idx = i - 1
            break

    if header_idx < 0 or header_idx + 2 >= len(cleaned_lines):
        return updates

    header_line = cleaned_lines[header_idx]
    id_pos = max(header_line.find(" ID "), header_line.find(" Id "))
    if id_pos >= 0:
        id_pos += 1
    else:
        m_id = re.search(r"\b(ID|Id)\b", header_line)
        id_pos = m_id.start() if m_id else -1

    m_ver = re.search(r"\bVersion\b", header_line)
    m_avail = re.search(r"\b(Verfügbar|Verfuegbar|Available)\b", header_line)
    m_src = re.search(r"\b(Quelle|Source)\b", header_line)

    use_slices = (
        id_pos > 0
        and m_ver is not None and m_ver.start() > id_pos
        and m_avail is not None and m_avail.start() > m_ver.start()
    )

    ver_pos = m_ver.start() if m_ver else -1
    avail_pos = m_avail.start() if m_avail else -1
    src_pos = m_src.start() if m_src else -1

    for line in cleaned_lines[header_idx + 2:]:
        stripped = line.strip()
        if not stripped:
            continue
        # Stop at summary lines like "2 Aktualisierungen verfügbar." or "2 upgrades available."
        if re.match(r"^\d+\s+(Aktualisierung|Aktualisierungen|upgrade|upgrades)\b", stripped, re.IGNORECASE):
            break

        if use_slices and len(line) >= avail_pos:
            name = line[:id_pos].strip()
            pkg_id = line[id_pos:ver_pos].strip()
            curr_ver = line[ver_pos:avail_pos].strip()
            avail_ver = (line[avail_pos:src_pos] if src_pos > avail_pos else line[avail_pos:]).strip()
            # If unicode width shifted slices slightly, fallback to whitespace split on tail
            if not pkg_id or " " in pkg_id or not avail_ver:
                parts = re.split(r"\s{2,}", stripped)
                if len(parts) >= 4:
                    name, pkg_id, curr_ver, avail_ver = parts[0], parts[1], parts[2], parts[3]
        else:
            parts = re.split(r"\s{2,}", stripped)
            if len(parts) < 4:
                continue
            name, pkg_id, curr_ver, avail_ver = parts[0], parts[1], parts[2], parts[3]

        if not pkg_id or not avail_ver:
            continue
        # Ignore footer/explanatory lines accidentally split into 4+ chunks
        if len(pkg_id) > 120 or " " in pkg_id:
            continue

        updates.append({
            "id": pkg_id,
            "name": name,
            "current_version": curr_ver,
            "new_version": avail_ver,
            "category": "winget"
        })

    return updates


class WingetManager:
    def __init__(self):
        self.winget_path = self._locate_winget()

    def _locate_winget(self) -> str:
        import glob
        # 1. System PATH
        w = shutil.which("winget")
        if w and os.path.exists(w) and "system32" not in w.lower():
            return w

        # 2. LOCALAPPDATA of current user / process (valid if running in user session)
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        if local_app_data and "systemprofile" not in local_app_data.lower():
            candidate = os.path.join(local_app_data, "Microsoft", "WindowsApps", "winget.exe")
            if os.path.exists(candidate):
                return candidate

        # 3. Query AppX install location via PowerShell (works reliably for SYSTEM with -AllUsers and for normal users)
        try:
            ps_script = (
                "Get-AppxPackage -AllUsers -Name *DesktopAppInstaller* -ErrorAction SilentlyContinue | Select-Object -ExpandProperty InstallLocation; "
                "Get-AppxPackage -Name *DesktopAppInstaller* -ErrorAction SilentlyContinue | Select-Object -ExpandProperty InstallLocation"
            )
            ps_loc_cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_script]
            raw_loc = subprocess.check_output(ps_loc_cmd, creationflags=CREATE_NO_WINDOW, stderr=subprocess.DEVNULL, timeout=5).decode(errors="ignore").strip()
            for line in raw_loc.splitlines():
                p = line.strip()
                if p and os.path.isdir(p):
                    c = os.path.join(p, "winget.exe")
                    if os.path.exists(c):
                        return c
        except Exception:
            pass

        # 4. Direct physical binary in Program Files\WindowsApps (works for SYSTEM!)
        prog_files = os.environ.get("ProgramW6432", os.environ.get("ProgramFiles", "C:\\Program Files"))
        try:
            apps_glob = sorted(glob.glob(os.path.join(prog_files, "WindowsApps", "Microsoft.DesktopAppInstaller_*_8wekyb3d8bbwe", "winget.exe")), reverse=True)
            for cand in apps_glob:
                if os.path.exists(cand):
                    return cand
        except Exception:
            pass

        # 5. Appx Registry Store for DesktopAppInstaller
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Appx\AppxAllUserStore\Applications")
            num_keys = winreg.QueryInfoKey(k)[0]
            for i in range(num_keys):
                sub = winreg.EnumKey(k, i)
                if "DesktopAppInstaller" in sub:
                    sk = winreg.OpenKey(k, sub)
                    manifest_path, _ = winreg.QueryValueEx(sk, "Path")
                    pkg_dir = os.path.dirname(os.path.dirname(manifest_path)) if "AppxMetadata" in manifest_path else os.path.dirname(manifest_path)
                    w_cand = os.path.join(pkg_dir, "winget.exe")
                    if os.path.exists(w_cand):
                        return w_cand
        except Exception:
            pass

        return "winget"

    def is_available(self) -> bool:
        """Checks if winget is available, dynamically re-checking if it was newly installed."""
        if self.winget_path != "winget" and os.path.exists(self.winget_path):
            return True
        if shutil.which(self.winget_path) is not None:
            return True
        # Dynamic re-check
        found = self._locate_winget()
        if found != "winget" and os.path.exists(found):
            self.winget_path = found
            return True
        if shutil.which(found) is not None:
            self.winget_path = found
            return True
        # Check if PowerShell can execute winget directly
        try:
            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", "Get-Command winget"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
                timeout=4
            )
            if res.returncode == 0:
                self.winget_path = "winget"
                return True
        except Exception:
            pass
        return False

    def _build_winget_env(self) -> Dict[str, str]:
        """Adds DesktopAppInstaller & VCLibs WindowsApps folders to PATH so SYSTEM finds required UWP/VC++ DLLs."""
        import glob
        env = os.environ.copy()
        extra_dirs: List[str] = []
        if self.winget_path and self.winget_path != "winget":
            winget_dir = os.path.dirname(self.winget_path)
            if os.path.isdir(winget_dir):
                extra_dirs.append(winget_dir)
        prog_files = os.environ.get("ProgramW6432", os.environ.get("ProgramFiles", "C:\\Program Files"))
        for pattern in (
            os.path.join(prog_files, "WindowsApps", "Microsoft.VCLibs*UWPDesktop*"),
            os.path.join(prog_files, "WindowsApps", "Microsoft.VCLibs*14*"),
            os.path.join(prog_files, "WindowsApps", "Microsoft.UI.Xaml*"),
        ):
            try:
                for p in sorted(glob.glob(pattern), reverse=True):
                    if os.path.isdir(p) and p not in extra_dirs:
                        extra_dirs.append(p)
            except Exception:
                pass
        if extra_dirs:
            env["PATH"] = os.pathsep.join(extra_dirs) + os.pathsep + env.get("PATH", "")
        return env

    async def _exec_winget(self, args: List[str]):
        """Executes winget with given args, automatically falling back to PowerShell wrapper on OSError/WinError 1920."""
        env = self._build_winget_env()
        if self.winget_path == "winget":
            ps_args = " ".join([f'"{a}"' if " " in a else a for a in args])
            ps_cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", f"winget {ps_args}"]
            proc = await asyncio.create_subprocess_exec(
                *ps_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                creationflags=CREATE_NO_WINDOW
            )
            return await proc.communicate(), proc.returncode

        cmd = [self.winget_path, *args]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                creationflags=CREATE_NO_WINDOW
            )
            return await proc.communicate(), proc.returncode
        except OSError as oe:
            logger.info(f"Direct winget execution failed ({oe}), falling back to PowerShell wrapper...")
            ps_args = " ".join([f'"{a}"' if " " in a else a for a in args])
            ps_cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", f"winget {ps_args}"]
            proc = await asyncio.create_subprocess_exec(
                *ps_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                creationflags=CREATE_NO_WINDOW
            )
            return await proc.communicate(), proc.returncode

    async def scan_updates(self) -> List[Dict[str, Any]]:
        """Parses winget list --upgrade-available."""
        if not self.is_available():
            logger.warning("Winget ist auf diesem System nicht installiert.")
            return []

        logger.info(f"Scanning winget updates using: {self.winget_path}")
        updates = []
        try:
            list_args = ["list", "--upgrade-available", "--accept-source-agreements", "--disable-interactivity"]
            (stdout, stderr), rc = await self._exec_winget(list_args)

            if rc != 0:
                err_txt = decode_output(stderr).strip() or decode_output(stdout).strip()
                logger.warning(f"winget list returned code {rc}: {err_txt}. Refreshing winget sources...")
                await self._exec_winget(["source", "update", "--accept-source-agreements", "--disable-interactivity"])
                (stdout, stderr), rc = await self._exec_winget(list_args)
                if rc != 0:
                    logger.error(f"winget list still failed after source update (rc={rc}): {decode_output(stderr).strip()}")

            output = decode_output(stdout)
            updates = parse_winget_list_output(output)
        except Exception as e:
            logger.error(f"Error executing winget list: {e}")

        return updates

    async def install_update(
        self,
        package_id: str,
        task_id: str,
        progress_callback: Callable[[int, str, str, bool], Any],
        suppress_not_found_fail: bool = False,
        suppress_elevation_fail: bool = False,
        force_install: bool = False,
        force_flag: bool = False,
        _allow_lock_retry: bool = True
    ) -> str:
        """Executes winget upgrade (or install when force_install=True) and streams parsed live progress.
        Returns 'success', 'not_found_in_scope', 'elevation_required', or 'failed'."""
        if not self.is_available():
            await progress_callback(0, "Winget ist auf diesem System nicht installiert.", "failed", False)
            return "failed"

        is_all = (package_id.lower() == "all")
        subcmd = "install" if (force_install and not is_all) else "upgrade"

        if is_all:
            cmd = [
                self.winget_path, "upgrade",
                "--all",
                "--include-unknown",
                "--accept-source-agreements",
                "--accept-package-agreements",
                "--silent",
                "--disable-interactivity"
            ]
            await progress_callback(10, "Starte Winget-Upgrade für alle Pakete...", "running", False)
        else:
            # Handle truncated IDs (e.g. Microsoft.EdgeWebView2Ru…) by matching prefix without --exact
            clean_id = package_id.rstrip("….")
            if clean_id != package_id:
                cmd = [
                    self.winget_path, subcmd,
                    "--id", clean_id,
                    "--accept-source-agreements",
                    "--accept-package-agreements",
                    "--silent",
                    "--disable-interactivity"
                ]
            else:
                cmd = [
                    self.winget_path, subcmd,
                    "--exact",
                    "--id", package_id,
                    "--accept-source-agreements",
                    "--accept-package-agreements",
                    "--silent",
                    "--disable-interactivity"
                ]
            if force_flag:
                cmd.append("--force")
            action_label = "Installation" if subcmd == "install" else "Upgrade"
            await progress_callback(10, f"Starte Winget-{action_label} für '{package_id}'...", "running", False)

        try:
            env = self._build_winget_env()
            if self.winget_path == "winget":
                ps_args = " ".join([f'"{arg}"' if " " in arg else arg for arg in cmd[1:]])
                ps_cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", f"winget {ps_args}"]
                process = await asyncio.create_subprocess_exec(
                    *ps_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                    creationflags=CREATE_NO_WINDOW
                )
            else:
                try:
                    process = await asyncio.create_subprocess_exec(
                        *cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=env,
                        creationflags=CREATE_NO_WINDOW
                    )
                except OSError as oe:
                    logger.info(f"Direct winget execution failed ({oe}), using PowerShell wrapper...")
                    ps_args = " ".join([f'"{arg}"' if " " in arg else arg for arg in cmd[1:]])
                    ps_cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", f"winget {ps_args}"]
                    process = await asyncio.create_subprocess_exec(
                        *ps_cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=env,
                        creationflags=CREATE_NO_WINDOW
                    )

            pct_regex = re.compile(r"(\d{1,3})%")
            last_line = ""
            elevation_detected = False
            elevation_patterns = (
                "ausführung als administrator",
                "requires administrator",
                "requires elevation",
                "run as administrator",
                "elevation required",
            )

            while True:
                try:
                    line_bytes = await asyncio.wait_for(process.stdout.readline(), timeout=120.0)
                except asyncio.TimeoutError:
                    logger.warning(f"Winget timed out waiting for output on '{package_id}' (possible UAC/dialog stall); killing process tree.")
                    if suppress_elevation_fail:
                        elevation_detected = True
                    _kill_process_tree(process.pid)
                    try:
                        process.kill()
                    except Exception:
                        pass
                    break
                if not line_bytes:
                    break
                line = decode_output(line_bytes).strip()
                if not line:
                    continue
                last_line = line

                if any(pat in line.lower() for pat in elevation_patterns):
                    elevation_detected = True
                    logger.warning(f"Winget requires elevation/UAC for '{package_id}'; terminating stalled prompt.")
                    _kill_process_tree(process.pid)
                    try:
                        process.kill()
                    except Exception:
                        pass
                    break

                # Parse percentage from line if present
                match = pct_regex.search(line)
                if match:
                    val = int(match.group(1))
                    pct = max(10, min(95, val))
                    await progress_callback(pct, line[:100], "running", False)
                elif any(kw in line for kw in ("Herunterladen", "Downloading", "Download")):
                    await progress_callback(30, line[:100], "running", False)
                elif any(kw in line for kw in ("Paketinstallation", "Starting package install", "Installieren", "Installing", "Install")):
                    await progress_callback(75, line[:100], "running", False)
                elif any(kw in line for kw in ("Erfolgreich", "Successfully", "Upgraded")):
                    await progress_callback(90, line[:100], "running", False)

            code = await process.wait()

            # Winget return codes:
            # 0: Success
            # 0x8A15002B (-1978335189 / 2316632107): Reboot required
            # 3010: Reboot required
            # 0x8A150014 (-1978335212 / 2316632084): APPINSTALLER_CLI_ERROR_NO_APPLICATIONS_FOUND
            # 0x8A15008E (-1978335090 / 2316632206): APPINSTALLER_CLI_ERROR_UPDATE_INSTALL_TECHNOLOGY_MISMATCH
            # 0xC0000135 (-1073741515 / 3221225781): STATUS_DLL_NOT_FOUND (missing VCLibs in SYSTEM context)
            is_reboot = (code in (-1978335189, 2316632107, 3010))
            is_no_updates = (code in (-1978335212, 2316632084))
            is_tech_mismatch = (code in (2316632206, -1978335090))
            is_dll_missing = (code in (3221225781, -1073741515))
            is_elevation_req = elevation_detected or (code in (2316632089, -1978335207, -2147024156))
            is_sharing_violation = (code in (2147942432, -2147024864))

            if code == 0 or is_reboot or (is_all and is_no_updates):
                if is_all and is_no_updates:
                    msg = "Alle Winget-Pakete sind bereits auf dem neuesten Stand."
                else:
                    msg = f"Erfolgreich aktualisiert: {package_id}" + (" (Neustart erforderlich)" if is_reboot else "")
                await progress_callback(
                    100,
                    msg,
                    "success",
                    is_reboot
                )
                return "success"
            elif is_elevation_req and not is_all:
                if suppress_elevation_fail:
                    return "elevation_required"
                await progress_callback(0, f"Winget Upgrade für '{package_id}' erfordert Administrator-Rechte.", "failed", False)
                return "elevation_required"
            elif is_tech_mismatch and not is_all:
                logger.info(f"Install technology mismatch (0x8A15008E) for '{package_id}'; attempting clean uninstall + install...")
                await progress_callback(35, f"Installationstechnologie geändert ({package_id}) – deinstalliere Altversion...", "running", False)
                clean_id = package_id.rstrip("….")
                id_args = ["--id", clean_id] if clean_id != package_id else ["--exact", "--id", package_id]
                (u_out, u_err), u_rc = await self._exec_winget(["uninstall", *id_args, "--silent", "--disable-interactivity", "--accept-source-agreements"])
                if u_rc != 0:
                    err_txt = decode_output(u_err).strip() or decode_output(u_out).strip() or "Deinstallation fehlgeschlagen"
                    await progress_callback(0, f"Tech-Mismatch bei '{package_id}' (Code {u_rc}): {err_txt[:140]}", "failed", False)
                    return "failed"
                await progress_callback(65, f"Installiere neue Version von '{package_id}'...", "running", False)
                (i_out, i_err), i_rc = await self._exec_winget(["install", *id_args, "--silent", "--disable-interactivity", "--accept-source-agreements", "--accept-package-agreements"])
                i_reboot = (i_rc in (-1978335189, 2316632107, 3010))
                if i_rc == 0 or i_reboot:
                    await progress_callback(100, f"Erfolgreich aktualisiert (Neuinstallation): {package_id}" + (" (Neustart erforderlich)" if i_reboot else ""), "success", i_reboot)
                    return "success"
                err_txt = decode_output(i_err).strip() or decode_output(i_out).strip() or "Neuinstallation fehlgeschlagen"
                await progress_callback(0, f"Neuinstallation von '{package_id}' fehlgeschlagen (Code {i_rc}): {err_txt[:140]}", "failed", False)
                return "failed"
            elif is_sharing_violation and _allow_lock_retry:
                logger.warning(f"Winget sharing violation (0x80070020) for '{package_id}'; cleaning stale locks, waiting 3s, and retrying with --force...")
                await progress_callback(20, f"Datei gesperrt ({package_id}) – bereinige Lock & wiederhole...", "running", False)
                _cleanup_stalled_winget_locks(package_id)
                await asyncio.sleep(3)
                return await self.install_update(
                    package_id,
                    task_id,
                    progress_callback,
                    suppress_not_found_fail=suppress_not_found_fail,
                    suppress_elevation_fail=suppress_elevation_fail,
                    force_install=force_install,
                    force_flag=True,
                    _allow_lock_retry=False
                )
            elif (is_no_updates or is_dll_missing) and suppress_not_found_fail:
                logger.info(f"Package '{package_id}' unavailable in current scope (code {code}); delegating to user-session fallback.")
                return "not_found_in_scope"
            else:
                stderr_bytes = await process.stderr.read()
                err = decode_output(stderr_bytes).strip()
                if is_dll_missing:
                    err_detail = "Fehlende VCLibs/C++ Runtime DLLs im SYSTEM-Kontext (0xC0000135)"
                elif is_tech_mismatch:
                    err_detail = "Installationstechnologie geändert (z.B. MSI vs. EXE/MSIX) – manuelle Neuinstallation nötig"
                elif is_sharing_violation:
                    err_detail = f"Datei wird von anderem Prozess verwendet ({package_id}) – App schließen oder neu starten"
                else:
                    err_detail = err or last_line or "Unbekannter Fehler"
                logger.warning(f"Winget {subcmd} failed for '{package_id}' (code {code}): {err_detail}")
                await progress_callback(0, f"Winget Upgrade fehlgeschlagen (Code {code}): {err_detail[:150]}", "failed", False)
                return "not_found_in_scope" if (is_no_updates or is_dll_missing) else "failed"

        except Exception as e:
            logger.error(f"Winget install exception: {e}")
            await progress_callback(0, f"Winget Fehler: {str(e)}", "failed", False)
            return "failed"


def _kill_process_tree(pid: int) -> None:
    """Terminates a process and all its child processes on Windows."""
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            timeout=10,
        )
    except Exception:
        pass


def _cleanup_stalled_winget_locks(package_id: str) -> None:
    """Kills hung winget.exe processes (>10 min old) and removes stale %TEMP%\\WinGet\\<pkg> cache folders."""
    import glob
    import time
    try:
        import psutil
        now = time.time()
        for proc in psutil.process_iter(["pid", "name", "create_time"]):
            try:
                name = (proc.info.get("name") or "").lower()
                ctime = proc.info.get("create_time") or now
                if name == "winget.exe" and (now - ctime) > 600:
                    logger.warning(f"Terminating stale hung winget.exe (PID {proc.info['pid']}, age {int(now - ctime)}s)...")
                    _kill_process_tree(proc.info["pid"])
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except Exception:
        pass

    clean_id = package_id.rstrip("….")
    temp_dir = os.environ.get("TEMP") or os.environ.get("TMP") or ""
    if temp_dir and clean_id:
        winget_temp = os.path.join(temp_dir, "WinGet")
        for match in glob.glob(os.path.join(winget_temp, f"{clean_id}*")):
            if os.path.isdir(match):
                shutil.rmtree(match, ignore_errors=True)
