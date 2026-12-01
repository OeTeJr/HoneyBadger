import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles

from backend.app.config import settings
from backend.app.database import init_db, AsyncSessionLocal
from backend.app.models import HostModel, AuditLogModel, UserModel, utcnow
from backend.app.schemas import ProgressUpdateMessage
from backend.app.ws_hub import hub
from backend.app.auth import (
    hash_password, get_current_user_from_request,
    decode_access_token, COOKIE_NAME
)
from backend.app.routes.auth import router as auth_router
from backend.app.routes.api import router as api_router
from backend.app.routes.installers import router as installers_router
from backend.app.routes.releases import router as releases_router
from sqlalchemy import select

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("honeybadger.main")

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

async def seed_demo_data():
    """Seeds initial demonstration hosts and admin user."""
    async with AsyncSessionLocal() as session:
        # 1. Seed Admin User if not exists
        admin_res = await session.execute(
            select(UserModel).where(UserModel.username == settings.initial_admin_username)
        )
        admin_user = admin_res.scalar_one_or_none()
        if not admin_user:
            new_admin = UserModel(
                username=settings.initial_admin_username,
                hashed_password=hash_password(settings.initial_admin_password),
                email="admin@honeybadger.local",
                is_active=True,
                is_admin=True,
                auth_provider="local",
                created_at=utcnow()
            )
            session.add(new_admin)
            logger.info(f"Default admin user '{settings.initial_admin_username}' successfully seeded.")

        # 2. No automatic demo hosts seeded anymore (clean production state)
        await session.commit()

async def scheduled_fleet_scan_loop():
    """Server-side scheduler that triggers a daily system scan on all connected hosts."""
    interval_seconds = 24 * 3600
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            logger.info("Executing scheduled server-wide fleet scan on all connected agents...")
            for host_id, ws in list(hub.agent_connections.items()):
                try:
                    await ws.send_text(json.dumps({"type": "scan_system"}))
                    logger.info(f"Triggered scheduled daily scan for host: {host_id}")
                except Exception as e:
                    logger.warning(f"Could not trigger scheduled scan for {host_id}: {e}")
        except Exception as e:
            logger.error(f"Error in server scheduled_fleet_scan_loop: {e}")

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    logger.info("Initializing HoneyBadger Database...")
    await init_db()
    await seed_demo_data()

    # Start daily background fleet scan loop
    scan_task = asyncio.create_task(scheduled_fleet_scan_loop())
    yield
    # Shutdown
    scan_task.cancel()
    logger.info("HoneyBadger Backend shutting down...")

app = FastAPI(
    title="HoneyBadger Backend",
    version=settings.version,
    lifespan=lifespan
)

# Include Routers
app.include_router(auth_router)
app.include_router(api_router)
app.include_router(installers_router)
app.include_router(releases_router)

# Mount Static Files (Local JS/CSS/Fonts)
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

@app.get("/", response_class=HTMLResponse)
async def index_view(request: Request):
    user = get_current_user_from_request(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    return templates.TemplateResponse(request=request, name="index.html", context={"current_user": user})

# --- WebSocket Endpoints ---

@app.websocket("/ws/dashboard")
async def websocket_dashboard_endpoint(websocket: WebSocket):
    # Validate session from cookie or query param
    token = websocket.cookies.get(COOKIE_NAME) or websocket.query_params.get("token")
    user = decode_access_token(token) if token else None
    if not user:
        await websocket.close(code=4001, reason="Unauthorized")
        return

    await hub.connect_dashboard(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        hub.disconnect_dashboard(websocket)
    except Exception as e:
        logger.error(f"WebSocket dashboard error: {e}")
        hub.disconnect_dashboard(websocket)

@app.websocket("/ws/agent")
async def websocket_agent_endpoint(websocket: WebSocket):
    await websocket.accept()
    host_id = None
    try:
        while True:
            raw_data = await websocket.receive_text()
            msg = json.loads(raw_data)
            msg_type = msg.get("type")

            if msg_type == "register":
                host_id = msg.get("host_id", "unknown-host")
                await hub.register_agent(host_id, websocket, msg)

            elif msg_type == "progress_update":
                parsed = ProgressUpdateMessage(**msg)
                await hub.handle_progress_update(parsed)

            elif msg_type == "scan_result":
                h_id = msg.get("host_id", host_id)
                updates = msg.get("updates", [])
                logger.info(f"Received scan_result for host '{h_id}': {len(updates)} update(s)")
                await hub.handle_scan_result(h_id, updates, requires_reboot=msg.get("requires_reboot"))

            else:
                logger.warning(f"Unknown message type received from agent {host_id}: {msg_type}")

    except WebSocketDisconnect:
        if host_id:
            await hub.disconnect_agent(host_id, websocket)
    except Exception as e:
        logger.error(f"WebSocket agent error for {host_id}: {e}")
        if host_id:
            await hub.disconnect_agent(host_id, websocket)
