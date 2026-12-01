import json
import uuid
import pytest
from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app.config import settings
from backend.app.auth import create_access_token, COOKIE_NAME

def test_websocket_flow():
    with TestClient(app) as client:
        # Pass auth session cookie
        token = create_access_token({"sub": "admin", "is_admin": True})
        client.cookies.set(COOKIE_NAME, token)

        # Connect dashboard
        with client.websocket_connect(f"/ws/dashboard?token={token}") as dash_ws:
            # Receive initial state
            init_data_raw = dash_ws.receive_text()
            init_data = json.loads(init_data_raw)
            assert init_data["event"] == "init_state"

            unique_host_id = f"test-ws-{uuid.uuid4().hex[:6]}"
            # Connect agent with valid enrollment token
            with client.websocket_connect("/ws/agent") as agent_ws:
                # 1. Agent registers
                reg_payload = {
                    "type": "register",
                    "host_id": unique_host_id,
                    "hostname": "test-box",
                    "os_type": "windows",
                    "ip_address": "127.0.0.1",
                    "agent_version": "1.0.0",
                    "token": settings.fleet_enrollment_token
                }
                agent_ws.send_text(json.dumps(reg_payload))

                # Agent receives "enrolled" response
                enroll_reply = json.loads(agent_ws.receive_text())
                assert enroll_reply["type"] == "enrolled"
                assert "host_token" in enroll_reply

                # Dashboard should receive hosts_update event
                dash_ev = json.loads(dash_ws.receive_text())
                assert dash_ev["event"] == "hosts_update"

                # 2. Agent sends progress update
                progress_payload = {
                    "host_id": unique_host_id,
                    "type": "progress_update",
                    "task_id": "upd-test-ws",
                    "target": "Google.Chrome",
                    "category": "winget",
                    "status": "running",
                    "progress_percent": 45,
                    "message": "Lade Installer herunter (45%)...",
                    "requires_reboot": False
                }
                agent_ws.send_text(json.dumps(progress_payload))

                # Dashboard must immediately receive the progress_update event
                dash_progress = json.loads(dash_ws.receive_text())
                assert dash_progress["event"] == "progress_update"
                assert dash_progress["data"]["progress_percent"] == 45
                assert dash_progress["data"]["target"] == "Google.Chrome"
                assert dash_progress["data"]["message"] == "Lade Installer herunter (45%)..."
