import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Dict, Set, Optional, Any
from fastapi import WebSocket
from sqlalchemy import select, update, func
from backend.app.config import settings
from backend.app.database import AsyncSessionLocal
from backend.app.models import HostModel, TaskModel, AuditLogModel, utcnow, hash_token
from backend.app.schemas import ProgressUpdateMessage

logger = logging.getLogger("honeybadger.hub")

class WebSocketHub:
    def __init__(self):
        # host_id -> WebSocket
        self.agent_connections: Dict[str, WebSocket] = {}
        # Set of active dashboard WebSockets
        self.dashboard_connections: Set[WebSocket] = set()
        # In-memory latest active task per host
        self.active_tasks: Dict[str, dict] = {}

    # --- Dashboard Management ---

    async def connect_dashboard(self, websocket: WebSocket):
        await websocket.accept()
        self.dashboard_connections.add(websocket)
        logger.info(f"Dashboard client connected. Total dashboards: {len(self.dashboard_connections)}")
        # Send initial full state
        await self.send_initial_state(websocket)

    def disconnect_dashboard(self, websocket: WebSocket):
        if websocket in self.dashboard_connections:
            self.dashboard_connections.remove(websocket)
            logger.info(f"Dashboard client disconnected. Remaining: {len(self.dashboard_connections)}")

    async def broadcast_to_dashboards(self, event_type: str, data: Any):
        if not self.dashboard_connections:
            return
        payload = json.dumps({"event": event_type, "data": data})
        stale_clients = set()
        for client in self.dashboard_connections:
            try:
                await client.send_text(payload)
            except Exception:
                stale_clients.add(client)
        for dead in stale_clients:
            self.disconnect_dashboard(dead)

    async def send_initial_state(self, websocket: WebSocket):
        try:
            async with AsyncSessionLocal() as session:
                hosts_res = await session.execute(select(HostModel))
                hosts = hosts_res.scalars().all()
                hosts_data = []
                for h in hosts:
                    h_dict = {
                        "id": h.id,
                        "hostname": h.hostname,
                        "os_type": h.os_type,
                        "ip_address": h.ip_address,
                        "agent_version": h.agent_version,
                        "server_agent_version": settings.version,
                        "has_agent_update": h.agent_version != settings.version,
                        "status": "online" if h.id in self.agent_connections else "offline",
                        "is_enrolled": h.is_enrolled,
                        "enrollment_token": h.enrollment_token,
                        "requires_reboot": h.requires_reboot,
                        "available_updates": h.available_updates,
                        "last_seen": h.last_seen.isoformat() if h.last_seen else "",
                        "active_task": self.active_tasks.get(h.id)
                    }
                    hosts_data.append(h_dict)

                logs_res = await session.execute(
                    select(AuditLogModel).order_by(AuditLogModel.created_at.desc()).limit(30)
                )
                logs = [
                    {
                        "id": l.id,
                        "host_id": l.host_id,
                        "task_id": l.task_id,
                        "level": l.level,
                        "message": l.message,
                        "created_at": l.created_at.strftime("%H:%M:%S")
                    }
                    for l in logs_res.scalars().all()
                ]

                payload = json.dumps({
                    "event": "init_state",
                    "data": {
                        "hosts": hosts_data,
                        "logs": logs,
                        "active_tasks": self.active_tasks
                    }
                })
                await websocket.send_text(payload)
        except Exception as e:
            logger.error(f"Error sending initial state: {e}")

    async def broadcast_audit(self, host_id: str, level: str, message: str, task_id: Optional[str] = None):
        entry = {
            "host_id": host_id,
            "task_id": task_id or "",
            "level": level,
            "message": message,
            "created_at": datetime.now().strftime("%H:%M:%S")
        }
        await self.broadcast_to_dashboards("audit_log", entry)

    # --- Agent Management ---

    async def register_agent(self, host_id: str, websocket: WebSocket, metadata: dict) -> bool:
        token = metadata.get("token")
        now = utcnow()

        async with AsyncSessionLocal() as session:
            stmt = select(HostModel).where(HostModel.id == host_id)
            res = await session.execute(stmt)
            host = res.scalar_one_or_none()

            # Zero-Trust Verification
            if host:
                if host.is_enrolled and host.auth_token_hash:
                    token_matches = bool(token and hash_token(token) == host.auth_token_hash)
                    is_fleet_token = bool(token and token == settings.fleet_enrollment_token)

                    if not (token_matches or is_fleet_token):
                        logger.warning(f"Rejected agent '{host_id}': Invalid or missing auth token.")
                        await websocket.send_text(json.dumps({
                            "type": "auth_error",
                            "message": "Authentifizierungsfehler: Host-Token ungültig oder widerrufen."
                        }))
                        await websocket.close(code=4003)
                        return False

                    if is_fleet_token and not token_matches:
                        host_secret = f"hb_sec_{uuid.uuid4().hex}"
                        host.auth_token_hash = hash_token(host_secret)
                        await websocket.send_text(json.dumps({
                            "type": "enrolled",
                            "host_token": host_secret
                        }))
                        logger.info(f"Host '{host_id}' successfully re-enrolled with fleet token.")
                else:
                    # First pairing/enrollment
                    token_valid = (
                        (host.enrollment_token and token == host.enrollment_token) or
                        (token and token == settings.fleet_enrollment_token)
                    )
                    if not token_valid:
                        logger.warning(f"Rejected agent '{host_id}': Invalid enrollment token.")
                        await websocket.send_text(json.dumps({
                            "type": "auth_error",
                            "message": "Enrollment-Fehler: Ungültiger Kopplungs-Token. Host ist nicht freigegeben."
                        }))
                        await websocket.close(code=4003)
                        return False

                    # Enroll host and issue permanent host secret
                    host_secret = f"hb_sec_{uuid.uuid4().hex}"
                    host.auth_token_hash = hash_token(host_secret)
                    host.is_enrolled = True
                    host.enrollment_token = None
                    await websocket.send_text(json.dumps({
                        "type": "enrolled",
                        "host_token": host_secret
                    }))
                    logger.info(f"Host '{host_id}' successfully enrolled & paired with permanent secret.")

            else:
                # Host does not exist: auto-enrollment only allowed if fleet enrollment token matches
                if not token or token != settings.fleet_enrollment_token:
                    logger.warning(f"Rejected unknown agent '{host_id}': Not pre-registered and no valid fleet token.")
                    await websocket.send_text(json.dumps({
                        "type": "auth_error",
                        "message": "Host nicht autorisiert. Bitte zuerst im Dashboard anlegen oder Flotten-Token angeben."
                    }))
                    await websocket.close(code=4003)
                    return False

                host_secret = f"hb_sec_{uuid.uuid4().hex}"
                host = HostModel(
                    id=host_id,
                    hostname=metadata.get("hostname", host_id),
                    os_type=metadata.get("os_type", "linux"),
                    ip_address=metadata.get("ip_address", "127.0.0.1"),
                    agent_version=metadata.get("agent_version", "1.0.0"),
                    status="online",
                    last_seen=now,
                    requires_reboot=False,
                    is_enrolled=True,
                    auth_token_hash=hash_token(host_secret),
                    available_updates_json="[]"
                )
                session.add(host)
                await websocket.send_text(json.dumps({
                    "type": "enrolled",
                    "host_token": host_secret
                }))
                logger.info(f"New host '{host_id}' auto-enrolled via fleet token.")

            # Update host state
            host.hostname = metadata.get("hostname", host.hostname)
            host.os_type = metadata.get("os_type", host.os_type)
            host.ip_address = metadata.get("ip_address", host.ip_address)
            host.agent_version = metadata.get("agent_version", host.agent_version)
            if "requires_reboot" in metadata and metadata["requires_reboot"] is not None:
                host.requires_reboot = bool(metadata["requires_reboot"])
            host.status = "online"
            host.last_seen = now

            self.agent_connections[host_id] = websocket
            session.add(AuditLogModel(
                host_id=host_id,
                level="INFO",
                message=f"Agent '{host_id}' ({host.os_type}) verifiziert und gekoppelt."
            ))
            await session.commit()

        # Complete any pending self_update progress bar once the restarted agent reconnects
        active_task = self.active_tasks.get(host_id)
        if active_task and active_task.get("category") == "self_update" and active_task.get("status") == "running":
            active_task["status"] = "success"
            active_task["progress_percent"] = 100
            active_task["message"] = f"Agent erfolgreich auf v{metadata.get('agent_version', 'neu')} aktualisiert!"
            await self.broadcast_to_dashboards("progress_update", active_task)

        # Broadcast update to dashboard
        await self.broadcast_hosts_update()
        return True

    async def disconnect_agent(self, host_id: str, websocket: Optional[WebSocket] = None):
        current_ws = self.agent_connections.get(host_id)
        if current_ws is None:
            return
        if websocket is not None and current_ws is not websocket:
            logger.debug(f"Ignoring stale disconnect for '{host_id}'; newer WebSocket is already active.")
            return

        del self.agent_connections[host_id]
        logger.info(f"Agent '{host_id}' disconnected.")

        async with AsyncSessionLocal() as session:
            stmt = select(HostModel).where(HostModel.id == host_id)
            res = await session.execute(stmt)
            host = res.scalar_one_or_none()
            if host:
                host.status = "offline"
                session.add(AuditLogModel(
                    host_id=host_id,
                    level="WARNING",
                    message=f"Agent '{host_id}' hat die Verbindung getrennt."
                ))
                await session.commit()

        await self.broadcast_hosts_update()

    async def handle_progress_update(self, msg: ProgressUpdateMessage):
        """Processes standardized JSON progress update and streams to dashboards."""
        host_id = msg.host_id
        task_data = msg.model_dump()

        # Update in-memory active task tracking
        if msg.status in ("success", "failed"):
            # Keep briefly then clear
            self.active_tasks[host_id] = task_data
        else:
            self.active_tasks[host_id] = task_data

        # Update Database
        async with AsyncSessionLocal() as session:
            # Check/Update Task
            t_res = await session.execute(select(TaskModel).where(TaskModel.task_id == msg.task_id))
            task = t_res.scalar_one_or_none()
            now = utcnow()
            if not task:
                task = TaskModel(
                    task_id=msg.task_id,
                    host_id=msg.host_id,
                    target=msg.target,
                    category=msg.category,
                    status=msg.status,
                    progress_percent=msg.progress_percent,
                    message=msg.message,
                    requires_reboot=msg.requires_reboot,
                    created_at=now,
                    updated_at=now
                )
                session.add(task)
            else:
                task.status = msg.status
                task.progress_percent = msg.progress_percent
                task.message = msg.message
                task.requires_reboot = msg.requires_reboot
                task.updated_at = now

            # If requires_reboot flag was set
            if msg.requires_reboot:
                h_res = await session.execute(select(HostModel).where(HostModel.id == host_id))
                host = h_res.scalar_one_or_none()
                if host:
                    host.requires_reboot = True

            # If task finished successfully, update available_updates
            if msg.status == "success":
                h_res = await session.execute(select(HostModel).where(HostModel.id == host_id))
                host = h_res.scalar_one_or_none()
                if host:
                    curr_updates = host.available_updates
                    if msg.target in ("all", "dist-upgrade"):
                        host.available_updates = []
                    else:
                        new_updates = [u for u in curr_updates if u.get("id") != msg.target and u.get("name") != msg.target]
                        host.available_updates = new_updates

            # Audit log for notable status changes
            if msg.status in ("success", "failed", "waiting_user") or msg.progress_percent in (0, 100):
                log_level = "ERROR" if msg.status == "failed" else ("WARNING" if msg.status == "waiting_user" else "INFO")
                session.add(AuditLogModel(
                    host_id=host_id,
                    task_id=msg.task_id,
                    level=log_level,
                    message=f"[{msg.category}] {msg.target}: {msg.message} ({msg.progress_percent}%)"
                ))

            await session.commit()

        # Immediate broadcast to all dashboard clients for smooth live animation
        await self.broadcast_to_dashboards("progress_update", task_data)

    async def handle_scan_result(self, host_id: str, updates: list, requires_reboot: Optional[bool] = None):
        clean_id = (host_id or "").strip()
        logger.info(f"Processing scan_result for '{clean_id}': {len(updates)} update(s)")
        async with AsyncSessionLocal() as session:
            h_res = await session.execute(select(HostModel).where(func.lower(HostModel.id) == clean_id.lower()))
            host = h_res.scalar_one_or_none()
            if host:
                host.available_updates = updates
                if requires_reboot is not None:
                    host.requires_reboot = bool(requires_reboot)
                session.add(AuditLogModel(
                    host_id=host.id,
                    level="INFO",
                    message=f"Scan abgeschlossen: {len(updates)} Update(s) gefunden."
                ))
                await session.commit()
                await self.broadcast_audit(host.id, "INFO", f"Scan abgeschlossen: {len(updates)} Update(s) gefunden.")
                logger.info(f"Persisted {len(updates)} updates for host '{host.id}' to database.")
            else:
                logger.warning(f"handle_scan_result: Host '{clean_id}' not found in database!")

        await self.broadcast_hosts_update()

    async def send_command(self, host_id: str, command: dict) -> bool:
        ws = self.agent_connections.get(host_id)
        if not ws:
            logger.warning(f"Cannot send command to '{host_id}': Agent is offline.")
            return False
        try:
            await ws.send_text(json.dumps(command))
            return True
        except Exception as e:
            logger.error(f"Failed to send command to '{host_id}': {e}")
            return False

    async def broadcast_hosts_update(self):
        async with AsyncSessionLocal() as session:
            hosts_res = await session.execute(select(HostModel))
            hosts = hosts_res.scalars().all()
            data = [
                {
                    "id": h.id,
                    "hostname": h.hostname,
                    "os_type": h.os_type,
                    "ip_address": h.ip_address,
                    "agent_version": h.agent_version,
                    "server_agent_version": settings.version,
                    "has_agent_update": h.agent_version != settings.version,
                    "status": "online" if h.id in self.agent_connections else "offline",
                    "is_enrolled": h.is_enrolled,
                    "enrollment_token": h.enrollment_token,
                    "requires_reboot": h.requires_reboot,
                    "available_updates": h.available_updates,
                    "last_seen": h.last_seen.isoformat() if h.last_seen else "",
                    "active_task": self.active_tasks.get(h.id)
                }
                for h in hosts
            ]
        await self.broadcast_to_dashboards("hosts_update", data)

hub = WebSocketHub()
