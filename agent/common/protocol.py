import os
import platform
from typing import List, Optional, Dict, Any

AGENT_VERSION = "2.0.13"

def check_system_reboot_pending() -> bool:
    """Check whether the local OS currently reports a pending reboot."""
    try:
        if platform.system() == "Windows":
            from agent.windows.win_update_manager import WindowsUpdateManager
            return bool(WindowsUpdateManager.check_reboot_pending())
        return os.path.exists("/var/run/reboot-required")
    except Exception:
        return False

def create_progress_message(
    host_id: str,
    task_id: str,
    target: str,
    category: str,
    status: str,
    progress_percent: int,
    message: str,
    requires_reboot: bool = False
) -> Dict[str, Any]:
    """
    Standardized HoneyBadger WebSocket JSON schema:
    {
      "host_id": "win-client-01",
      "type": "progress_update",
      "task_id": "upd-992",
      "target": "Google.Chrome",
      "category": "winget",
      "status": "running",
      "progress_percent": 45,
      "message": "Lade Installer herunter (45%)...",
      "requires_reboot": false
    }
    """
    return {
        "host_id": host_id,
        "type": "progress_update",
        "task_id": task_id,
        "target": target,
        "category": category,
        "status": status,
        "progress_percent": max(0, min(100, int(progress_percent))),
        "message": message,
        "requires_reboot": requires_reboot
    }

def create_register_message(
    host_id: str,
    hostname: str,
    os_type: str,
    ip_address: str,
    agent_version: str = AGENT_VERSION,
    token: Optional[str] = None,
    requires_reboot: Optional[bool] = None
) -> Dict[str, Any]:
    return {
        "host_id": host_id,
        "type": "register",
        "hostname": hostname,
        "os_type": os_type,
        "ip_address": ip_address,
        "agent_version": agent_version,
        "token": token,
        "requires_reboot": check_system_reboot_pending() if requires_reboot is None else requires_reboot
    }

def create_scan_result_message(
    host_id: str,
    updates: List[Dict[str, Any]],
    requires_reboot: Optional[bool] = None
) -> Dict[str, Any]:
    return {
        "host_id": host_id,
        "type": "scan_result",
        "updates": updates,
        "requires_reboot": check_system_reboot_pending() if requires_reboot is None else requires_reboot
    }
