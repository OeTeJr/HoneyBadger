import asyncio
import json
import logging
from typing import Optional, Callable, Dict, Any

logger = logging.getLogger("honeybadger.agent.ipc")

DEFAULT_IPC_PORT = 58222

class IPCServer:
    """Runs inside the SYSTEM agent service to communicate with user-space Tray Helper & GUI."""
    def __init__(self, port: int = DEFAULT_IPC_PORT):
        self.port = port
        self.server: Optional[asyncio.Server] = None
        self.active_clients: Dict[asyncio.StreamWriter, asyncio.StreamReader] = {}
        self.pending_responses: Dict[str, asyncio.Future] = {}
        self.upgrade_callbacks: Dict[str, Callable] = {}

        # Callbacks hooked up from HoneyBadgerAgent
        self.on_request_status: Optional[Callable[[], Any]] = None
        self.on_request_scan: Optional[Callable[[], Any]] = None
        self.on_request_update: Optional[Callable[[Dict[str, Any]], Any]] = None
        self.on_sync_updates: Optional[Callable[[list], Any]] = None

    async def start(self):
        for attempt in range(5):
            try:
                self.server = await asyncio.start_server(
                    self._handle_client,
                    host="127.0.0.1",
                    port=self.port
                )
                logger.info(f"IPC Server listening on 127.0.0.1:{self.port}")
                return
            except Exception as e:
                if attempt < 4:
                    logger.debug(f"IPC port {self.port} busy (attempt {attempt + 1}/5), retrying in 1s: {e}")
                    await asyncio.sleep(1)
                else:
                    logger.warning(f"Could not bind IPC server to port {self.port}: {e}")

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.active_clients[writer] = reader
        logger.info("GUI / Tray Helper connected to IPC Server.")
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                try:
                    data = json.loads(line.decode("utf-8").strip())
                    req_id = data.get("req_id")
                    msg_type = data.get("type")

                    # Handle streaming progress from user-session winget upgrade
                    if msg_type == "winget_upgrade_progress" and req_id in self.upgrade_callbacks:
                        cb = self.upgrade_callbacks[req_id]
                        asyncio.create_task(cb(
                            data.get("pct", 0),
                            data.get("msg", ""),
                            data.get("status", "running"),
                            data.get("reboot", False)
                        ))
                        continue

                    # Handle responses to server prompts (e.g. prompt_close response)
                    if req_id and req_id in self.pending_responses:
                        future = self.pending_responses[req_id]
                        if not future.done():
                            future.set_result(data)

                    # Handle client commands from GUI
                    elif msg_type == "get_status":
                        asyncio.create_task(self._process_get_status(writer, req_id))
                    elif msg_type == "trigger_scan":
                        asyncio.create_task(self._process_trigger_scan(writer, req_id))
                    elif msg_type == "trigger_update":
                        asyncio.create_task(self._process_trigger_update(writer, req_id, data))
                    elif msg_type == "sync_updates":
                        updates = data.get("updates", [])
                        if self.on_sync_updates:
                            asyncio.create_task(self.on_sync_updates(updates))

                except Exception as ex:
                    logger.warning(f"IPC error parsing message: {ex}")
        finally:
            self.active_clients.pop(writer, None)
            logger.info("GUI / Tray Helper disconnected from IPC.")

    async def _send_to_writer(self, writer: asyncio.StreamWriter, payload: dict):
        try:
            writer.write((json.dumps(payload) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception:
            pass

    async def broadcast(self, payload: dict):
        """Broadcasts message to all connected Tray / GUI clients."""
        dead_writers = []
        for writer in list(self.active_clients.keys()):
            try:
                writer.write((json.dumps(payload) + "\n").encode("utf-8"))
                await writer.drain()
            except Exception:
                dead_writers.append(writer)
        for w in dead_writers:
            self.active_clients.pop(w, None)

    async def _process_get_status(self, writer: asyncio.StreamWriter, req_id: str):
        res = {}
        if self.on_request_status:
            try:
                res = self.on_request_status()
                if asyncio.iscoroutine(res):
                    res = await res
            except Exception as e:
                res = {"error": str(e)}
        await self._send_to_writer(writer, {"type": "status_resp", "req_id": req_id, "data": res})

    async def _process_trigger_scan(self, writer: asyncio.StreamWriter, req_id: str):
        res = []
        if self.on_request_scan:
            try:
                res = self.on_request_scan()
                if asyncio.iscoroutine(res):
                    res = await res
            except Exception as e:
                logger.error(f"Error in IPC trigger scan: {e}")
        await self._send_to_writer(writer, {"type": "scan_resp", "req_id": req_id, "updates": res})
        # Also broadcast status update to all connected GUIs
        await self.broadcast({"type": "updates_changed", "updates": res})

    async def _process_trigger_update(self, writer: asyncio.StreamWriter, req_id: str, data: dict):
        # Acknowledge request immediately so the GUI doesn't time out while updates are installing
        await self._send_to_writer(writer, {"type": "update_ack", "req_id": req_id})
        if self.on_request_update:
            try:
                res = self.on_request_update(data)
                if asyncio.iscoroutine(res):
                    asyncio.create_task(res)
            except Exception as e:
                logger.error(f"Error in IPC trigger update: {e}")

    async def broadcast_progress(self, task_id: str, target: str, category: str, status: str, progress_percent: int, message: str, requires_reboot: bool = False):
        await self.broadcast({
            "type": "progress_update",
            "task_id": task_id,
            "target": target,
            "category": category,
            "status": status,
            "progress_percent": progress_percent,
            "message": message,
            "requires_reboot": requires_reboot
        })

    async def prompt_user_close(self, target_name: str, process_name: str, task_id: str, timeout: int = 120) -> str:
        """
        Sends close request to Tray Helper.
        Returns: 'proceed', 'delay', or 'no_tray'/'timeout'
        """
        if not self.active_clients:
            logger.warning("No Tray Helper connected. Proceeding with default action.")
            return "no_tray"

        req_id = f"ipc-{task_id}"
        payload = {
            "type": "prompt_close",
            "req_id": req_id,
            "target": target_name,
            "process_name": process_name,
            "task_id": task_id
        }

        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.pending_responses[req_id] = future

        try:
            await self.broadcast(payload)
            resp = await asyncio.wait_for(future, timeout=timeout)
            action = resp.get("action", "delay")
            return action
        except asyncio.TimeoutError:
            logger.warning(f"User prompt for {target_name} timed out.")
            return "timeout"
        finally:
            self.pending_responses.pop(req_id, None)

    async def notify_reboot_required(self):
        await self.broadcast({"type": "reboot_required"})

    async def request_user_winget_scan(self, timeout: float = 30.0) -> list:
        if not self.active_clients:
            return []
        import uuid
        req_id = f"winget-scan-{uuid.uuid4().hex[:6]}"
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.pending_responses[req_id] = future
        try:
            await self.broadcast({"type": "run_winget_scan", "req_id": req_id})
            resp = await asyncio.wait_for(future, timeout=timeout)
            return resp.get("updates", [])
        except Exception as e:
            logger.debug(f"IPC winget scan request timed out or failed: {e}")
            return []
        finally:
            self.pending_responses.pop(req_id, None)

    async def request_user_winget_upgrade(
        self,
        target: str,
        task_id: str,
        progress_callback: Callable[[int, str, str, bool], Any],
        timeout: float = 300.0
    ) -> str:
        if not self.active_clients:
            return "failed"
        import uuid
        req_id = f"winget-upg-{uuid.uuid4().hex[:6]}"
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.pending_responses[req_id] = future
        self.upgrade_callbacks[req_id] = progress_callback
        try:
            await self.broadcast({
                "type": "run_winget_upgrade",
                "req_id": req_id,
                "target": target,
                "task_id": task_id
            })
            resp = await asyncio.wait_for(future, timeout=timeout)
            if "status" in resp:
                return str(resp["status"])
            return "success" if resp.get("success", False) else "failed"
        except Exception as e:
            logger.warning(f"IPC winget upgrade request timed out or failed: {e}")
            return "failed"
        finally:
            self.pending_responses.pop(req_id, None)
            self.upgrade_callbacks.pop(req_id, None)


class IPCClient:
    """Runs inside the user-space Tray Helper and GUI to communicate with SYSTEM Agent."""
    def __init__(
        self,
        port: int = DEFAULT_IPC_PORT,
        on_prompt_close: Optional[Callable[[dict], Any]] = None,
        on_reboot: Optional[Callable[[], Any]] = None,
        on_progress: Optional[Callable[[dict], Any]] = None,
        on_updates_changed: Optional[Callable[[list], Any]] = None,
        on_winget_scan: Optional[Callable[[], Any]] = None,
        on_winget_upgrade: Optional[Callable[[dict, Callable], Any]] = None
    ):
        self.port = port
        self.on_prompt_close = on_prompt_close
        self.on_reboot = on_reboot
        self.on_progress = on_progress
        self.on_updates_changed = on_updates_changed
        self.on_winget_scan = on_winget_scan
        self.on_winget_upgrade = on_winget_upgrade

        self.writer: Optional[asyncio.StreamWriter] = None
        self.is_running = False
        self.is_connected = False
        self.pending_requests: Dict[str, asyncio.Future] = {}
        self.loop: Optional[asyncio.AbstractEventLoop] = None

    async def start(self):
        self.is_running = True
        self.loop = asyncio.get_running_loop()
        while self.is_running:
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
                self.writer = writer
                self.is_connected = True
                logger.info("Connected to Agent IPC Server.")

                while self.is_running:
                    line = await reader.readline()
                    if not line:
                        break
                    try:
                        data = json.loads(line.decode("utf-8").strip())
                        msg_type = data.get("type")
                        req_id = data.get("req_id")

                        if req_id and req_id in self.pending_requests:
                            fut = self.pending_requests.pop(req_id)
                            if not fut.done():
                                fut.set_result(data)

                        elif msg_type == "prompt_close" and self.on_prompt_close:
                            asyncio.create_task(self._handle_prompt(data))
                        elif msg_type == "reboot_required" and self.on_reboot:
                            asyncio.create_task(self._handle_reboot())
                        elif msg_type == "progress_update" and self.on_progress:
                            self.on_progress(data)
                        elif msg_type == "updates_changed" and self.on_updates_changed:
                            self.on_updates_changed(data.get("updates", []))
                        elif msg_type == "run_winget_scan" and self.on_winget_scan:
                            asyncio.create_task(self._handle_winget_scan(data))
                        elif msg_type == "run_winget_upgrade" and self.on_winget_upgrade:
                            asyncio.create_task(self._handle_winget_upgrade(data))
                    except Exception as ex:
                        logger.warning(f"IPC Client parse error: {ex}")

            except (ConnectionRefusedError, OSError):
                self.is_connected = False
                await asyncio.sleep(3)
            except Exception as e:
                self.is_connected = False
                logger.error(f"IPC Client connection exception: {e}")
                await asyncio.sleep(3)
            finally:
                self.is_connected = False
                self.writer = None

    async def _handle_prompt(self, data: dict):
        req_id = data.get("req_id")
        action = await self.on_prompt_close(data)  # 'proceed' or 'delay'
        if self.writer:
            resp = {"req_id": req_id, "action": action}
            self.writer.write((json.dumps(resp) + "\n").encode("utf-8"))
            await self.writer.drain()

    async def _handle_reboot(self):
        if self.on_reboot:
            await self.on_reboot()

    async def _handle_winget_scan(self, data: dict):
        req_id = data.get("req_id")
        updates = []
        if self.on_winget_scan:
            try:
                res = self.on_winget_scan()
                if asyncio.iscoroutine(res):
                    updates = await res
                else:
                    updates = res
            except Exception as e:
                logger.warning(f"Error handling winget scan in user session: {e}")
        await self.send({"req_id": req_id, "updates": updates or []})

    async def _handle_winget_upgrade(self, data: dict):
        req_id = data.get("req_id")
        status_str = "failed"
        async def _progress_sender(pct: int, msg: str, status: str = "running", reboot: bool = False):
            await self.send({
                "type": "winget_upgrade_progress",
                "req_id": req_id,
                "pct": pct,
                "msg": msg,
                "status": status,
                "reboot": reboot
            })

        if self.on_winget_upgrade:
            try:
                res = self.on_winget_upgrade(data, _progress_sender)
                if asyncio.iscoroutine(res):
                    res = await res
                if isinstance(res, str):
                    status_str = res
                else:
                    status_str = "success" if res else "failed"
            except Exception as e:
                logger.warning(f"Error handling winget upgrade in user session: {e}")
                await _progress_sender(0, f"Fehler in Benutzersitzung: {e}", "failed", False)
        await self.send({"req_id": req_id, "type": "winget_upgrade_done", "success": status_str == "success", "status": status_str})

    async def send(self, payload: dict):
        """Sends a JSON message to the IPC server."""
        if self.writer and self.is_connected:
            try:
                self.writer.write((json.dumps(payload) + "\n").encode("utf-8"))
                await self.writer.drain()
            except Exception as e:
                logger.warning(f"IPCClient send failed: {e}")

    async def request(self, req_type: str, extra: dict = None, timeout: float = 30.0) -> dict:
        """Sends request and awaits response."""
        if not self.writer or not self.is_connected:
            raise ConnectionError("Nicht mit HoneyBadger Dienst verbunden.")

        req_id = f"cli-{id(self)}-{asyncio.get_running_loop().time()}"
        payload = {"type": req_type, "req_id": req_id}
        if extra:
            payload.update(extra)

        fut = self.loop.create_future()
        self.pending_requests[req_id] = fut

        try:
            self.writer.write((json.dumps(payload) + "\n").encode("utf-8"))
            await self.writer.drain()
            return await asyncio.wait_for(fut, timeout=timeout)
        except Exception:
            self.pending_requests.pop(req_id, None)
            raise
