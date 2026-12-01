from typing import List, Optional, Any, Literal
from pydantic import BaseModel, Field

# Agent Messages (Inbound to Server)

class ProgressUpdateMessage(BaseModel):
    host_id: str
    type: Literal["progress_update"] = "progress_update"
    task_id: str
    target: str
    category: str  # winget, apt, docker, windows_update, self_update
    status: str    # pending, running, waiting_user, success, failed, reboot_required
    progress_percent: int = Field(ge=0, le=100)
    message: str
    requires_reboot: bool = False

class AgentRegisterMessage(BaseModel):
    host_id: str
    type: Literal["register"] = "register"
    hostname: str = "unknown"
    os_type: str = "linux"  # "linux" or "windows"
    ip_address: str = "127.0.0.1"
    agent_version: str = "1.0.0"
    token: Optional[str] = None  # Enrollment token or permanent host secret

class AvailableUpdateItem(BaseModel):
    id: str
    name: str
    current_version: Optional[str] = None
    new_version: Optional[str] = None
    category: str  # winget, apt, docker, windows_update

class ScanResultMessage(BaseModel):
    host_id: str
    type: Literal["scan_result"] = "scan_result"
    updates: List[AvailableUpdateItem] = []

# Server Commands (Outbound to Agent)

class CommandScanSystem(BaseModel):
    type: Literal["scan_system"] = "scan_system"

class CommandInstallUpdate(BaseModel):
    type: Literal["install_update"] = "install_update"
    task_id: str
    target: str
    category: str

class CommandSelfUpdate(BaseModel):
    type: Literal["self_update"] = "self_update"
    version: str
    download_url: str

class CreateHostRequest(BaseModel):
    id: str = Field(min_length=2, max_length=128, description="Eindeutige Host-ID (z. B. win-client-02)")
    hostname: str = Field(min_length=1, max_length=255, description="Hostname des Computers")
    os_type: Literal["windows", "linux"] = "windows"
    ip_address: str = "127.0.0.1"
    enrollment_token: Optional[str] = None  # Optional custom token, or auto-generated if None

# Dashboard REST / WS Models

class HostResponse(BaseModel):
    id: str
    hostname: str
    os_type: str
    ip_address: str
    agent_version: str
    status: str
    is_enrolled: bool = False
    enrollment_token: Optional[str] = None
    requires_reboot: bool
    available_updates: List[AvailableUpdateItem] = []
    last_seen: str
    active_task: Optional[ProgressUpdateMessage] = None

class TriggerUpdateRequest(BaseModel):
    host_id: str
    target: str
    category: str

class SimulateUpdateRequest(BaseModel):
    host_id: str = "demo-host-01"
    target: str = "Google.Chrome"
    category: str = "winget"
    speed_factor: float = 1.0  # multiplier for simulation speed
