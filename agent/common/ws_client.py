import os
import asyncio
import json
import logging
import socket
import platform
from pathlib import Path
from typing import Callable, Optional, Dict, Any
import websockets
from agent.common.config import get_config_paths, load_agent_config
from agent.common.protocol import (
    AGENT_VERSION,
    create_progress_message,
    create_register_message,
    create_scan_result_message
)

logger = logging.getLogger("honeybadger.agent.ws")

def get_local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

class AgentWebSocketClient:
    def __init__(
        self,
        server_url: str,
        host_id: Optional[str] = None,
        agent_version: str = AGENT_VERSION,
        token: Optional[str] = None
    ):
        self.server_url = server_url.rstrip("/")
        if not (self.server_url.startswith("ws://") or self.server_url.startswith("wss://")):
            # Convert http(s) to ws(s)
            if self.server_url.startswith("https://"):
                self.server_url = "wss://" + self.server_url[8:]
            elif self.server_url.startswith("http://"):
                self.server_url = "ws://" + self.server_url[7:]
            else:
                self.server_url = "ws://" + self.server_url

        self.ws_endpoint = f"{self.server_url}/ws/agent"
        self.host_id = host_id or socket.gethostname().lower()
        self.hostname = socket.gethostname()
        self.os_type = "windows" if platform.system().lower() == "windows" else "linux"
        self.ip_address = get_local_ip()
        self.agent_version = agent_version
        
        # Load token: parameter > credentials.json > env
        self.token = token
        if not self.token:
            _, cred_file = get_config_paths()
            if cred_file.exists():
                try:
                    with open(cred_file, "r") as f:
                        data = json.load(f)
                        self.token = data.get("host_token")
                except Exception:
                    pass
        if not self.token:
            self.token = os.getenv("HONEYBADGER_AGENT_TOKEN") or os.getenv("HONEYBADGER_ENROLLMENT_TOKEN")

        self.ws: Optional[websockets.WebSocketClientProtocol] = None
        self.is_running = False
        self.is_connected = False

        # Command callbacks
        self.on_scan: Optional[Callable[[], Any]] = None
        self.on_update: Optional[Callable[[Dict[str, Any]], Any]] = None
        self.on_self_update: Optional[Callable[[Dict[str, Any]], Any]] = None

    async def connect_and_listen(self):
        """Main connection loop with auto-reconnect."""
        self.is_running = True
        retry_delay = 2

        while self.is_running:
            try:
                # Reload latest token from config / credentials before each connection
                latest_cfg = load_agent_config()
                if latest_cfg.get("token"):
                    self.token = latest_cfg["token"]

                logger.info(f"Connecting to HoneyBadger Server at {self.ws_endpoint}...")
                async with websockets.connect(self.ws_endpoint) as ws:
                    self.ws = ws
                    self.is_connected = True
                    retry_delay = 2
                    logger.info(f"Connected! Registering host '{self.host_id}' ({self.os_type})...")

                    # Send Registration with Token
                    reg_msg = create_register_message(
                        host_id=self.host_id,
                        hostname=self.hostname,
                        os_type=self.os_type,
                        ip_address=self.ip_address,
                        agent_version=self.agent_version,
                        token=self.token
                    )
                    await self.ws.send(json.dumps(reg_msg))

                    # Automatically perform an initial scan if already paired (otherwise 'enrolled' triggers it)
                    if self.on_scan and self.token and self.token.startswith("hb_sec_"):
                        asyncio.create_task(self._safe_run_scan())

                    # Listen for incoming commands
                    async for raw_msg in self.ws:
                        try:
                            cmd = json.loads(raw_msg)
                            asyncio.create_task(self.handle_command(cmd))
                        except json.JSONDecodeError:
                            logger.warning(f"Invalid JSON received from server: {raw_msg}")

            except (websockets.ConnectionClosedError, websockets.ConnectionClosedOK) as e:
                self.is_connected = False
                logger.warning(f"WebSocket connection closed: {e}")
            except Exception as e:
                self.is_connected = False
                logger.error(f"WebSocket connection failed: {e}")
            finally:
                self.is_connected = False
                self.ws = None

            if self.is_running:
                logger.info(f"Reconnecting in {retry_delay}s...")
                await asyncio.sleep(retry_delay)
                retry_delay = min(30, retry_delay * 1.5)

    async def handle_command(self, cmd: Dict[str, Any]):
        cmd_type = cmd.get("type")
        logger.info(f"Received server command: {cmd_type}")

        if cmd_type == "enrolled":
            host_token = cmd.get("host_token")
            if host_token:
                self.token = host_token
                logger.info(f"Host '{self.host_id}' successfully enrolled & paired! Mutual trust established.")
                # Persist credentials to credentials.json if running as root / service
                try:
                    _, cred_path = get_config_paths()
                    cred_path.parent.mkdir(parents=True, exist_ok=True)
                    with open(cred_path, "w") as f:
                        json.dump({"host_id": self.host_id, "host_token": host_token}, f)
                    try:
                        os.chmod(cred_path, 0o600)
                    except Exception:
                        pass
                except Exception as e:
                    logger.debug(f"Could not persist credentials to {cred_path}: {e}")

                # Automatically trigger immediate scan after first enrollment
                if self.on_scan:
                    asyncio.create_task(self._safe_run_scan())

        elif cmd_type == "auth_error":
            logger.error(f"Authentication failed: {cmd.get('message')}")
            # If rejected by server, remove stale credentials to fall back to agent.env
            try:
                _, cred_file = get_config_paths()
                if cred_file.exists():
                    cred_file.unlink()
                    logger.info(f"Removed stale credentials file: {cred_file}")
            except Exception as e:
                logger.debug(f"Could not remove stale credentials: {e}")

            latest_cfg = load_agent_config()
            if latest_cfg.get("token"):
                self.token = latest_cfg["token"]

        elif cmd_type == "scan_system":
            if self.on_scan:
                await self._safe_run_scan()

        elif cmd_type == "install_update":
            if self.on_update:
                try:
                    res = self.on_update(cmd)
                    if asyncio.iscoroutine(res):
                        await res
                except Exception as e:
                    logger.error(f"Error handling update command: {e}")
                    await self.send_progress(
                        task_id=cmd.get("task_id", "unknown"),
                        target=cmd.get("target", "unknown"),
                        category=cmd.get("category", "unknown"),
                        status="failed",
                        progress_percent=0,
                        message=f"Fehler: {str(e)}"
                    )

        elif cmd_type == "self_update":
            if self.on_self_update:
                try:
                    res = self.on_self_update(cmd)
                    if asyncio.iscoroutine(res):
                        await res
                except Exception as e:
                    logger.error(f"Error handling self_update command: {e}")

    async def _safe_run_scan(self):
        try:
            logger.info("Running system update scan...")
            res = self.on_scan()
            if asyncio.iscoroutine(res):
                updates = await res
            else:
                updates = res
            logger.info(f"Scan finished. Total {len(updates or [])} updates processed.")
        except Exception as e:
            logger.error(f"Scan failed: {e}")

    async def send_progress(
        self,
        task_id: str,
        target: str,
        category: str,
        status: str,
        progress_percent: int,
        message: str,
        requires_reboot: bool = False
    ):
        msg = create_progress_message(
            host_id=self.host_id,
            task_id=task_id,
            target=target,
            category=category,
            status=status,
            progress_percent=progress_percent,
            message=message,
            requires_reboot=requires_reboot
        )
        await self.send_raw(msg)

    async def send_raw(self, data: Dict[str, Any]):
        if self.ws:
            try:
                await self.ws.send(json.dumps(data))
            except Exception as e:
                logger.error(f"Failed to send data to server: {e}")

    def stop(self):
        self.is_running = False
