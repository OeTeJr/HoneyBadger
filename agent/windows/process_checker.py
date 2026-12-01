import logging
from typing import Tuple, List, Optional
import psutil

logger = logging.getLogger("honeybadger.agent.process")

KNOWN_PROCESS_MAP = {
    "google.chrome": "chrome.exe",
    "microsoft.visualstudiocode": "code.exe",
    "keepersecurity.keeperpasswordmanager": "keeper.exe",
    "mozilla.firefox": "firefox.exe",
    "notepad++.notepad++": "notepad++.exe",
    "brave.brave": "brave.exe",
    "7zip.7zip": "7zfm.exe",
    "microsoft.edge": "msedge.exe",
    "slacktechnologies.slack": "slack.exe",
    "spotify.spotify": "spotify.exe",
    "discord.discord": "discord.exe",
    "zoom.zoom": "zoom.exe",
    "git.git": "git.exe",
    "docker.dockerdesktop": "docker desktop.exe"
}

class ProcessChecker:
    @staticmethod
    def get_candidate_exe_names(target_id: str) -> List[str]:
        target_lower = target_id.lower().strip()
        names = []

        if target_lower in KNOWN_PROCESS_MAP:
            names.append(KNOWN_PROCESS_MAP[target_lower])

        # Heuristic from target_id: "Publisher.Application" -> "application.exe"
        parts = target_lower.split(".")
        last_part = parts[-1]
        names.append(f"{last_part}.exe")
        if len(parts) > 1:
            names.append(f"{parts[-2]}.exe")

        return list(dict.fromkeys(names))

    @classmethod
    def is_target_running(cls, target_id: str) -> Tuple[bool, Optional[str], List[int]]:
        """
        Returns (is_running, process_name, list_of_pids)
        """
        candidates = [c.lower() for c in cls.get_candidate_exe_names(target_id)]
        running_pids = []
        matched_name = None

        try:
            for proc in psutil.process_iter(['pid', 'name']):
                try:
                    pname = proc.info['name']
                    if pname and pname.lower() in candidates:
                        matched_name = pname
                        running_pids.append(proc.info['pid'])
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except Exception as e:
            logger.error(f"Error checking processes: {e}")

        return (len(running_pids) > 0, matched_name, running_pids)

    @classmethod
    def terminate_target(cls, process_name: str, timeout: int = 5) -> bool:
        """Gracefully terminates and if needed kills target processes."""
        terminated = False
        pname_lower = process_name.lower()
        matched = []

        for proc in psutil.process_iter(['pid', 'name']):
            try:
                if proc.info['name'] and proc.info['name'].lower() == pname_lower:
                    matched.append(proc)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        if not matched:
            return True

        # Send SIGTERM first
        for p in matched:
            try:
                p.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        gone, alive = psutil.wait_procs(matched, timeout=timeout)
        # Kill remaining
        for p in alive:
            try:
                p.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        return True
