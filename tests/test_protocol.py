import pytest
from agent.common.protocol import create_progress_message, create_register_message, create_scan_result_message
from backend.app.schemas import ProgressUpdateMessage

def test_create_progress_message_clamping():
    # Value over 100 should clamp to 100
    msg = create_progress_message(
        host_id="test-host",
        task_id="upd-101",
        target="Google.Chrome",
        category="winget",
        status="running",
        progress_percent=150,
        message="Running",
        requires_reboot=False
    )
    assert msg["progress_percent"] == 100

    # Negative value should clamp to 0
    msg_low = create_progress_message(
        host_id="test-host",
        task_id="upd-101",
        target="Google.Chrome",
        category="winget",
        status="running",
        progress_percent=-20,
        message="Running",
        requires_reboot=False
    )
    assert msg_low["progress_percent"] == 0

def test_protocol_schema_validation():
    sample = {
        "host_id": "win-client-01",
        "type": "progress_update",
        "task_id": "upd-992",
        "target": "Google.Chrome",
        "category": "winget",
        "status": "running",
        "progress_percent": 45,
        "message": "Lade Installer herunter (45%)...",
        "requires_reboot": False
    }
    model = ProgressUpdateMessage(**sample)
    assert model.host_id == "win-client-01"
    assert model.progress_percent == 45
    assert model.requires_reboot is False
