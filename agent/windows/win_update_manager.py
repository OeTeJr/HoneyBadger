import sys
import json
import asyncio
import logging
import subprocess
from typing import Callable, List, Dict, Any

logger = logging.getLogger("honeybadger.agent.winupdate")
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
    for enc in ("cp850", "windows-1252"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw_bytes.decode("utf-8", errors="replace")


class WindowsUpdateManager:
    """Manages online Windows Update discovery and installation via Microsoft.Update.Session COM API."""

    @staticmethod
    def check_reboot_pending() -> bool:
        """Checks Windows registry for reboot required flags."""
        import winreg
        keys_to_check = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending"),
        ]
        for root, subkey in keys_to_check:
            try:
                k = winreg.OpenKey(root, subkey, 0, winreg.KEY_READ)
                winreg.CloseKey(k)
                return True
            except (FileNotFoundError, OSError):
                pass
        return False

    async def scan_updates(self) -> List[Dict[str, Any]]:
        """
        Queries Windows Update Agent (WUA) online directly against Microsoft Update servers
        (ServerSelection = 2, Online = $true) with offline cache fallback.
        Collects all applicable, non-hidden, uninstalled Windows Updates.
        """
        updates: List[Dict[str, Any]] = []
        ps_script = r"""
        [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
        $OutputEncoding = [System.Text.Encoding]::UTF8
        $ErrorActionPreference = 'Stop'

        # Ensure Windows Update service is running if possible
        try {
            $svc = Get-Service -Name wuauserv -ErrorAction SilentlyContinue
            if ($svc -and $svc.Status -ne 'Running' -and $svc.StartType -ne 'Disabled') {
                Start-Service -Name wuauserv -ErrorAction SilentlyContinue
            }
        } catch {}

        $UpdateSession = New-Object -ComObject Microsoft.Update.Session
        $UpdateSession.ClientApplicationID = "HoneyBadger Patch Agent"
        $UpdateSearcher = $UpdateSession.CreateUpdateSearcher()

        $SearchResult = $null
        try {
            # Force online search directly against Windows/Microsoft Update servers
            $UpdateSearcher.ServerSelection = 2
            $UpdateSearcher.Online = $true
            $SearchResult = $UpdateSearcher.Search("IsInstalled=0 and IsHidden=0")
        } catch {
            # Fallback to default server selection (e.g., WSUS or local cache if offline)
            try {
                $UpdateSearcher.ServerSelection = 0
                $UpdateSearcher.Online = $true
                $SearchResult = $UpdateSearcher.Search("IsInstalled=0 and IsHidden=0")
            } catch {
                $UpdateSearcher.ServerSelection = 0
                $UpdateSearcher.Online = $false
                $SearchResult = $UpdateSearcher.Search("IsInstalled=0 and IsHidden=0")
            }
        }

        if ($SearchResult -and $SearchResult.Updates.Count -gt 0) {
            $SearchResult.Updates | ForEach-Object {
                [PSCustomObject]@{
                    Title = $_.Title
                    KB = ($_.KBArticleIDs -join ",")
                }
            } | ConvertTo-Json -Compress
        }
        """
        try:
            logger.info("Starting online Windows Update scan (Microsoft.Update.Session)...")
            proc = await asyncio.create_subprocess_exec(
                "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=CREATE_NO_WINDOW
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120.0)
            if proc.returncode != 0:
                err_txt = decode_output(stderr).strip()
                logger.warning(f"Windows Update scan returned code {proc.returncode}: {err_txt}")

            output = decode_output(stdout).strip()
            if output:
                # Find JSON payload in case PowerShell emitted extra lines
                json_start = min(
                    [idx for idx in (output.find("["), output.find("{")) if idx >= 0],
                    default=-1
                )
                if json_start >= 0:
                    parsed = json.loads(output[json_start:])
                    if isinstance(parsed, dict):
                        parsed = [parsed]
                    seen_ids = set()
                    for item in parsed:
                        title = (item.get("Title") or "Windows Update").strip()
                        kb = (item.get("KB") or "").strip()
                        pkg_id = f"KB{kb}" if kb else title[:40]
                        if pkg_id in seen_ids:
                            continue
                        seen_ids.add(pkg_id)
                        updates.append({
                            "id": pkg_id,
                            "name": title,
                            "current_version": "ausstehend",
                            "new_version": "bereit",
                            "category": "windows_update"
                        })
            logger.info(f"Online Windows Update scan finished: {len(updates)} update(s) found.")
        except asyncio.TimeoutError:
            logger.error("Windows Update online scan timed out after 120s.")
        except Exception as e:
            logger.error(f"Error querying Windows Updates: {e}")

        return updates

    async def install_update(
        self,
        target: str,
        task_id: str,
        progress_callback: Callable[[int, str, str, bool], Any]
    ) -> bool:
        """Downloads and installs Windows Update(s) via Microsoft.Update.Session. Returns True on success."""
        await progress_callback(10, f"Suche Windows Update(s) für '{target}'...", "running", False)

        safe_target = target.replace('"', '`"').replace("'", "''")
        ps_script = f"""
        [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
        $OutputEncoding = [System.Text.Encoding]::UTF8
        $ErrorActionPreference = 'Stop'
        try {{
            $Session = New-Object -ComObject Microsoft.Update.Session
            $Session.ClientApplicationID = "HoneyBadger Patch Agent"
            $Searcher = $Session.CreateUpdateSearcher()
            try {{
                $Searcher.ServerSelection = 2
                $Searcher.Online = $true
                $Result = $Searcher.Search("IsInstalled=0 and IsHidden=0")
            }} catch {{
                $Searcher.ServerSelection = 0
                $Searcher.Online = $false
                $Result = $Searcher.Search("IsInstalled=0 and IsHidden=0")
            }}

            if ("{safe_target}".ToLower() -eq "all") {{
                $TargetUpdates = @($Result.Updates)
            }} else {{
                $cleanKb = "{safe_target}".TrimStart('K','B','k','b')
                $TargetUpdates = @($Result.Updates | Where-Object {{
                    $_.Title -like "*{safe_target}*" -or
                    ($_.KBArticleIDs -join ",") -like "*$cleanKb*"
                }})
            }}

            if (-not $TargetUpdates -or $TargetUpdates.Count -eq 0) {{
                Write-Output "STATUS:NO_UPDATES"
                exit 0
            }}

            $DownloaderCollection = New-Object -ComObject Microsoft.Update.UpdateColl
            foreach ($u in $TargetUpdates) {{
                if (-not $u.EulaAccepted) {{
                    $u.AcceptEula()
                }}
                [void]$DownloaderCollection.Add($u)
            }}

            $Downloader = $Session.CreateUpdateDownloader()
            $Downloader.Updates = $DownloaderCollection
            Write-Output "STATUS:DOWNLOADING"
            $DownloadResult = $Downloader.Download()
            if ($DownloadResult.ResultCode -ge 4) {{
                Write-Error "Download fehlgeschlagen (ResultCode $($DownloadResult.ResultCode), HResult $($DownloadResult.HResult))"
                exit 1
            }}

            $InstallerCollection = New-Object -ComObject Microsoft.Update.UpdateColl
            foreach ($u in $TargetUpdates) {{
                if ($u.IsDownloaded) {{
                    [void]$InstallerCollection.Add($u)
                }}
            }}
            if ($InstallerCollection.Count -eq 0) {{
                Write-Error "Keine heruntergeladenen Updates zur Installation bereit."
                exit 1
            }}

            $Installer = $Session.CreateUpdateInstaller()
            $Installer.Updates = $InstallerCollection
            Write-Output "STATUS:INSTALLING"
            $InstallResult = $Installer.Install()
            if ($InstallResult.ResultCode -ge 4) {{
                Write-Error "Installation fehlgeschlagen (ResultCode $($InstallResult.ResultCode), HResult $($InstallResult.HResult))"
                exit 1
            }}

            if ($InstallResult.RebootRequired) {{
                Write-Output "STATUS:REBOOT_REQUIRED"
            }} else {{
                Write-Output "STATUS:SUCCESS"
            }}
        }} catch {{
            Write-Error $_.Exception.Message
            exit 1
        }}
        """

        try:
            proc = await asyncio.create_subprocess_exec(
                "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=CREATE_NO_WINDOW
            )

            reboot_needed = False
            no_updates = False
            while True:
                line_bytes = await proc.stdout.readline()
                if not line_bytes:
                    break
                line = decode_output(line_bytes).strip()
                if "STATUS:NO_UPDATES" in line:
                    no_updates = True
                elif "STATUS:DOWNLOADING" in line:
                    await progress_callback(40, "Lade Windows Updates herunter...", "running", False)
                elif "STATUS:INSTALLING" in line:
                    await progress_callback(75, "Installiere Windows Updates...", "running", False)
                elif "STATUS:REBOOT_REQUIRED" in line:
                    reboot_needed = True

            code = await proc.wait()
            if code == 0:
                if no_updates:
                    await progress_callback(100, "Keine ausstehenden Windows Updates gefunden.", "success", False)
                else:
                    is_reboot = reboot_needed or self.check_reboot_pending()
                    await progress_callback(100, "Windows Updates erfolgreich installiert.", "success", is_reboot)
                return True
            else:
                stderr_bytes = await proc.stderr.read()
                err = decode_output(stderr_bytes).strip()
                await progress_callback(0, f"Windows Update '{target}' fehlgeschlagen: {err[:180]}", "failed", False)
                return False

        except Exception as e:
            logger.error(f"Error installing Windows Update: {e}")
            await progress_callback(0, f"Fehler bei Windows Update: {str(e)}", "failed", False)
            return False
