import asyncio
import json
import uuid
from typing import Optional
from fastapi import APIRouter, HTTPException, BackgroundTasks, Depends, Request
from sqlalchemy import select
from backend.app.database import AsyncSessionLocal
from backend.app.models import HostModel, AuditLogModel, utcnow
from datetime import datetime, timezone
from backend.app.schemas import (
    TriggerUpdateRequest, SimulateUpdateRequest, ProgressUpdateMessage,
    AvailableUpdateItem, CreateHostRequest
)
from backend.app.config import settings
from backend.app.ws_hub import hub
from backend.app.auth import require_auth
from backend.app.routes.installers import resolve_base_url

router = APIRouter(prefix="/api", tags=["api"], dependencies=[Depends(require_auth)])

@router.get("/hosts")
async def get_hosts():
    async with AsyncSessionLocal() as session:
        res = await session.execute(select(HostModel))
        hosts = res.scalars().all()
        return [
            {
                "id": h.id,
                "hostname": h.hostname,
                "os_type": h.os_type,
                "ip_address": h.ip_address,
                "agent_version": h.agent_version,
                "server_agent_version": settings.version,
                "has_agent_update": h.agent_version != settings.version,
                "status": "online" if h.id in hub.agent_connections else "offline",
                "is_enrolled": h.is_enrolled,
                "enrollment_token": h.enrollment_token,
                "requires_reboot": h.requires_reboot,
                "available_updates": h.available_updates,
                "last_seen": h.last_seen.isoformat() if h.last_seen else "",
                "active_task": hub.active_tasks.get(h.id)
            }
            for h in hosts
        ]

@router.post("/hosts")
async def create_host(req: CreateHostRequest):
    async with AsyncSessionLocal() as session:
        existing = await session.execute(select(HostModel).where(HostModel.id == req.id))
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=400, detail=f"Host mit ID '{req.id}' existiert bereits.")

        token = req.enrollment_token or f"hb_enroll_{uuid.uuid4().hex[:12]}"

        new_host = HostModel(
            id=req.id.strip(),
            hostname=req.hostname.strip(),
            os_type=req.os_type,
            ip_address=req.ip_address.strip(),
            agent_version="1.0.0",
            status="offline",
            requires_reboot=False,
            is_enrolled=False,
            enrollment_token=token,
            auth_token_hash=None,
            available_updates_json="[]",
            last_seen=utcnow()
        )
        session.add(new_host)
        session.add(AuditLogModel(
            host_id=req.id,
            level="INFO",
            message=f"Host '{req.id}' provisioniert. Kopplungs-Token: {token}"
        ))
        await session.commit()

    await hub.broadcast_hosts_update()
    return {
        "status": "ok",
        "message": f"Host '{req.id}' erfolgreich angelegt.",
        "enrollment_token": token
    }

@router.post("/hosts/{host_id}/revoke")
async def revoke_host(host_id: str):
    """Revokes mutual trust / authorization for a host."""
    new_token = f"hb_enroll_{uuid.uuid4().hex[:12]}"
    async with AsyncSessionLocal() as session:
        res = await session.execute(select(HostModel).where(HostModel.id == host_id))
        host = res.scalar_one_or_none()
        if not host:
            raise HTTPException(status_code=404, detail=f"Host '{host_id}' nicht gefunden.")

        host.is_enrolled = False
        host.auth_token_hash = None
        host.enrollment_token = new_token
        session.add(AuditLogModel(
            host_id=host_id,
            level="WARNING",
            message=f"Kopplung für Host '{host_id}' widerrufen. Neuer Token: {new_token}"
        ))
        await session.commit()

    # Disconnect active agent if connected
    if host_id in hub.agent_connections:
        ws = hub.agent_connections.pop(host_id, None)
        if ws:
            try:
                await ws.close(code=4003, reason="Host credentials revoked")
            except Exception:
                pass

    await hub.broadcast_hosts_update()
    return {"status": "ok", "enrollment_token": new_token}

@router.delete("/hosts/{host_id}")
async def delete_host(host_id: str):
    async with AsyncSessionLocal() as session:
        res = await session.execute(select(HostModel).where(HostModel.id == host_id))
        host = res.scalar_one_or_none()
        if not host:
            raise HTTPException(status_code=404, detail=f"Host '{host_id}' nicht gefunden.")

        await session.delete(host)
        session.add(AuditLogModel(
            host_id=host_id,
            level="WARNING",
            message=f"Host '{host_id}' wurde gelöscht."
        ))
        await session.commit()

    # Drop from memory and disconnect if active
    if host_id in hub.active_tasks:
        del hub.active_tasks[host_id]
    if host_id in hub.agent_connections:
        ws = hub.agent_connections.pop(host_id, None)
        if ws:
            try:
                await ws.close()
            except Exception:
                pass

    await hub.broadcast_hosts_update()
    return {"status": "ok", "deleted": host_id}

@router.get("/stats")
async def get_stats():
    async with AsyncSessionLocal() as session:
        res = await session.execute(select(HostModel))
        hosts = res.scalars().all()
        total_hosts = len(hosts)
        online_hosts = sum(1 for h in hosts if h.id in hub.agent_connections)
        reboot_required = sum(1 for h in hosts if h.requires_reboot)
        total_updates = sum(len(h.available_updates) for h in hosts)
        return {
            "total_hosts": total_hosts,
            "online_hosts": online_hosts,
            "reboot_required": reboot_required,
            "total_pending_updates": total_updates
        }

@router.post("/scan/{host_id}")
async def trigger_scan(host_id: str):
    async with AsyncSessionLocal() as session:
        h_res = await session.execute(select(HostModel).where(HostModel.id == host_id))
        host = h_res.scalar_one_or_none()
        if not host:
            raise HTTPException(status_code=404, detail="Host not found")

    if host_id not in hub.agent_connections:
        # If demo host, populate dummy updates
        if "demo" in host_id:
            demo_updates = [
                {"id": "Google.Chrome", "name": "Google Chrome", "current_version": "122.0.6261.94", "new_version": "122.0.6261.128", "category": "winget"},
                {"id": "Microsoft.VisualStudioCode", "name": "Visual Studio Code", "current_version": "1.86.0", "new_version": "1.87.2", "category": "winget"},
                {"id": "nginx:latest", "name": "nginx (web-proxy)", "current_version": "sha256:1a2b3c", "new_version": "sha256:9f8e7d", "category": "docker"},
                {"id": "openssl", "name": "OpenSSL Library", "current_version": "3.0.2-0ubuntu1.14", "new_version": "3.0.2-0ubuntu1.15", "category": "apt"}
            ]
            await hub.handle_scan_result(host_id, demo_updates)
            return {"status": "ok", "message": "Demo-Scan abgeschlossen."}
        raise HTTPException(status_code=400, detail="Agent is offline")

    sent = await hub.send_command(host_id, {"type": "scan_system"})
    if sent:
        await hub.broadcast_audit(host_id, "INFO", "System-Scan manuell angestoßen.")
    return {"status": "ok", "sent": sent}

@router.post("/update")
async def trigger_update(req: TriggerUpdateRequest):
    task_id = f"upd-{uuid.uuid4().hex[:6]}"
    if req.host_id not in hub.agent_connections:
        # If offline or demo host, return friendly message or simulate
        raise HTTPException(status_code=400, detail=f"Agent '{req.host_id}' ist derzeit offline.")

    command = {
        "type": "install_update",
        "task_id": task_id,
        "target": req.target,
        "category": req.category
    }
    sent = await hub.send_command(req.host_id, command)
    if not sent:
        raise HTTPException(status_code=500, detail="Konnte Befehl nicht an Agent senden.")

    return {"status": "ok", "task_id": task_id}

@router.post("/update-all/{host_id}")
async def trigger_update_all(host_id: str):
    """Triggers upgrade of all available packages/containers on a host."""
    if host_id not in hub.agent_connections:
        raise HTTPException(status_code=400, detail=f"Agent '{host_id}' ist derzeit offline.")

    async with AsyncSessionLocal() as session:
        h_res = await session.execute(select(HostModel).where(HostModel.id == host_id))
        host = h_res.scalar_one_or_none()
        if not host:
            raise HTTPException(status_code=404, detail=f"Host '{host_id}' nicht gefunden.")

    task_id = f"upd-all-{uuid.uuid4().hex[:6]}"
    if host.os_type == "windows":
        category = "all"
    else:
        upds = host.available_updates or []
        has_apk = any(isinstance(u, dict) and u.get("category") == "apk" for u in upds)
        category = "apk" if has_apk else "apt"

    command = {
        "type": "install_update",
        "task_id": task_id,
        "target": "all",
        "category": category
    }
    sent = await hub.send_command(host_id, command)
    if not sent:
        raise HTTPException(status_code=500, detail="Konnte Update-Befehl nicht an Agent senden.")

    return {"status": "ok", "task_id": task_id}

@router.post("/reboot-ack/{host_id}")
async def ack_reboot(host_id: str):
    async with AsyncSessionLocal() as session:
        h_res = await session.execute(select(HostModel).where(HostModel.id == host_id))
        host = h_res.scalar_one_or_none()
        if host:
            host.requires_reboot = False
            session.add(AuditLogModel(
                host_id=host_id,
                level="INFO",
                message="Neustart-Hinweis bestätigt / zurückgesetzt."
            ))
            await session.commit()
    await hub.broadcast_hosts_update()
    return {"status": "ok"}

@router.post("/agent-self-update/{host_id}")
async def trigger_agent_self_update(host_id: str, request: Request):
    """Instructs an enrolled agent to update its binary/code from the server releases."""
    async with AsyncSessionLocal() as session:
        h_res = await session.execute(select(HostModel).where(HostModel.id == host_id))
        host = h_res.scalar_one_or_none()
        if not host:
            raise HTTPException(status_code=404, detail=f"Host '{host_id}' nicht gefunden.")

    if host_id not in hub.agent_connections:
        raise HTTPException(status_code=400, detail=f"Host '{host_id}' ist derzeit offline.")

    ws = hub.agent_connections[host_id]
    base_url = resolve_base_url(request)
    download_url = (
        f"{base_url}/releases/agent_bundle.tar.gz?v={settings.version}"
        if host.os_type == "linux"
        else f"{base_url}/releases/honeybadger-agent-windows.exe?v={settings.version}"
    )
    
    cmd = {
        "type": "self_update",
        "version": settings.version,
        "download_url": download_url
    }
    try:
        await ws.send_text(json.dumps(cmd))
        async with AsyncSessionLocal() as session:
            session.add(AuditLogModel(
                host_id=host_id,
                level="INFO",
                message=f"Agent Self-Update auf v{settings.version} initiiert."
            ))
            await session.commit()
        await hub.broadcast_audit(host_id, "INFO", f"Agent Self-Update auf v{settings.version} initiiert.")
        return {"status": "ok", "message": f"Self-Update-Befehl an Agent '{host_id}' gesendet."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Fehler beim Senden des Update-Befehls: {e}")

@router.post("/agent-self-update-all")
async def trigger_agent_self_update_all(request: Request):
    """Instructs ALL online agents to update themselves to the latest server version."""
    sent_count = 0
    base_url = resolve_base_url(request)
    async with AsyncSessionLocal() as session:
        h_res = await session.execute(select(HostModel))
        hosts = {h.id: h for h in h_res.scalars().all()}

    for host_id, ws in list(hub.agent_connections.items()):
        host = hosts.get(host_id)
        if not host:
            continue
        download_url = (
        f"{base_url}/releases/agent_bundle.tar.gz?v={settings.version}"
        if host.os_type == "linux"
        else f"{base_url}/releases/honeybadger-agent-windows.exe?v={settings.version}"
    )
        cmd = {
            "type": "self_update",
            "version": settings.version,
            "download_url": download_url
        }
        try:
            await ws.send_text(json.dumps(cmd))
            sent_count += 1
            await hub.broadcast_audit(host_id, "INFO", f"Agent Self-Update auf v{settings.version} initiiert.")
        except Exception:
            pass

    return {"status": "ok", "message": f"Self-Update-Befehl an {sent_count} Agent(en) gesendet.", "updated_count": sent_count}

async def run_simulation_task(host_id: str, target: str, category: str, speed: float = 1.0):
    task_id = f"sim-{uuid.uuid4().hex[:6]}"
    sleep_base = 0.5 / max(0.1, speed)

    stages = [
        (0, "Prüfe Systemvoraussetzungen und Abhängigkeiten...", "running", False),
        (10, "Verbindung zum Repository hergestellt...", "running", False),
        (25, "Lade Paketdaten / Layer herunter (25%)...", "running", False),
        (45, "Lade Installer herunter (45%)...", "running", False),
        (60, "Warte auf Benutzer-Freigabe (Prozess geöffnet)...", "waiting_user", False),
        (65, "Benutzer hat 'Jetzt schließen & updaten' gewählt.", "running", False),
        (75, "Installiere Komponenten und Patches (75%)...", "running", False),
        (90, "Bereinige temporäre Setup-Dateien...", "running", False),
        (100, f"Erfolgreich aktualisiert: {target}", "success", True if "kernel" in target or "windows" in category else False)
    ]

    for percent, msg, status, req_reboot in stages:
        progress_msg = ProgressUpdateMessage(
            host_id=host_id,
            type="progress_update",
            task_id=task_id,
            target=target,
            category=category,
            status=status,
            progress_percent=percent,
            message=msg,
            requires_reboot=req_reboot
        )
        await hub.handle_progress_update(progress_msg)
        # Extra pause on user prompt to demonstrate the UI behavior
        if status == "waiting_user":
            await asyncio.sleep(sleep_base * 4)
        else:
            await asyncio.sleep(sleep_base * 2)

@router.post("/simulate")
async def trigger_simulation(req: SimulateUpdateRequest, background_tasks: BackgroundTasks):
    """Triggers a simulated update showing live 0-100% progress bar and status phases."""
    # Ensure demo host exists in DB
    async with AsyncSessionLocal() as session:
        h_res = await session.execute(select(HostModel).where(HostModel.id == req.host_id))
        host = h_res.scalar_one_or_none()
        if not host:
            host = HostModel(
                id=req.host_id,
                hostname="demo-workstation",
                os_type="windows" if "win" in req.host_id else "linux",
                ip_address="192.168.1.100",
                agent_version="1.0.0",
                status="online",
                requires_reboot=False,
                available_updates_json='[{"id":"Google.Chrome","name":"Google Chrome","category":"winget","current_version":"120.0","new_version":"121.0"}]'
            )
            session.add(host)
            await session.commit()

    background_tasks.add_task(run_simulation_task, req.host_id, req.target, req.category, req.speed_factor)
    return {"status": "ok", "message": f"Simulation für {req.host_id} ({req.target}) gestartet."}
