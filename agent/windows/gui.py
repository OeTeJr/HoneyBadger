import os
import sys
import json
import socket
import logging
import threading
import asyncio
from pathlib import Path
from typing import List, Dict, Any, Optional

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import tkinter as tk
from tkinter import ttk, messagebox
from PIL import Image, ImageTk

from agent.common.config import load_agent_config
from agent.windows.ipc import IPCClient, DEFAULT_IPC_PORT
from agent.windows.winget_manager import WingetManager
from agent.windows.win_update_manager import WindowsUpdateManager

logger = logging.getLogger("honeybadger.gui")

def get_asset_path(filename: str) -> Path:
    """Resolves icon/image path for standalone exe or dev script."""
    if hasattr(sys, '_MEIPASS'):
        p = Path(sys._MEIPASS) / filename
        if p.exists():
            return p
    # Search common locations
    candidates = [
        PROJECT_ROOT / filename,
        Path(__file__).resolve().parent / filename,
        Path.cwd() / filename,
        Path("C:/Program Files/Honeybadger") / filename
    ]
    for c in candidates:
        if c.exists():
            return c
    return PROJECT_ROOT / filename

class HoneyBadgerWindowsGUI:
    def __init__(self, root: tk.Tk, ipc_client: Optional[IPCClient] = None):
        self.root = root
        self.ipc_client = ipc_client
        self.config = load_agent_config()
        self.updates: List[Dict[str, Any]] = []
        self.is_scanning = False
        self.is_updating = False

        self.winget_mgr = WingetManager()
        self.winupdate_mgr = WindowsUpdateManager()

        self._setup_window()
        self._create_widgets()
        self._load_cached_state()

        # Connect IPC callbacks if client provided
        if self.ipc_client:
            self.ipc_client.on_progress = self.on_ipc_progress
            self.ipc_client.on_updates_changed = self.on_ipc_updates_changed

        # Initial check
        self.root.after(500, self.refresh_status_from_service)

    def _setup_window(self):
        self.root.title("HoneyBadger Client Console")
        self.root.geometry("880x640")
        self.root.minsize(760, 520)
        self.root.configure(bg="#0f172a")

        # Set window icon
        ico_path = get_asset_path("icon.ico")
        if ico_path.exists():
            try:
                self.root.iconbitmap(str(ico_path))
            except Exception:
                pass

        png_path = get_asset_path("icon-64.png")
        if not png_path.exists():
            png_path = get_asset_path("ícon-honeybadger.png")
        if png_path.exists():
            try:
                img = Image.open(png_path)
                self.icon_photo = ImageTk.PhotoImage(img.resize((32, 32)))
                self.root.iconphoto(True, self.icon_photo)
            except Exception:
                pass

    def _create_widgets(self):
        # 1. Header Frame
        header = tk.Frame(self.root, bg="#1e293b", padx=20, pady=12, highlightthickness=1, highlightbackground="#334155")
        header.pack(fill="x")

        # Logo & App Title
        left_hdr = tk.Frame(header, bg="#1e293b")
        left_hdr.pack(side="left")

        logo_path = get_asset_path("icon-64.png")
        if not logo_path.exists():
            logo_path = get_asset_path("ícon-honeybadger.png")
        if logo_path.exists():
            try:
                logo_img = Image.open(logo_path).resize((40, 40))
                self.header_logo = ImageTk.PhotoImage(logo_img)
                lbl_logo = tk.Label(left_hdr, image=self.header_logo, bg="#1e293b")
                lbl_logo.pack(side="left", padx=(0, 12))
            except Exception:
                pass

        title_box = tk.Frame(left_hdr, bg="#1e293b")
        title_box.pack(side="left")

        lbl_app = tk.Label(title_box, text="HONEYBADGER CLIENT", font=("Segoe UI", 13, "bold"), fg="#ffffff", bg="#1e293b")
        lbl_app.pack(anchor="w")
        from agent.common.protocol import AGENT_VERSION
        lbl_sub = tk.Label(title_box, text=f"Zero-Trust Patch & Endpoint Console • Windows Node • v{AGENT_VERSION} • © 2026 OeTeJr", font=("Segoe UI", 9), fg="#94a3b8", bg="#1e293b")
        lbl_sub.pack(anchor="w")

        # Right Header: Server Connection Pill
        self.right_hdr = tk.Frame(header, bg="#1e293b")
        self.right_hdr.pack(side="right")

        self.lbl_conn_status = tk.Label(
            self.right_hdr,
            text="● VERBINDUNG WIRD GEPRÜFT...",
            font=("Segoe UI", 9, "bold"),
            fg="#f59e0b",
            bg="#0f172a",
            padx=10,
            pady=4,
            relief="solid",
            bd=1
        )
        self.lbl_conn_status.pack(anchor="e")

        # 2. Main Body Container
        body = tk.Frame(self.root, bg="#0f172a", padx=16, pady=12)
        body.pack(fill="both", expand=True)

        # Telemetry / Status Strip
        telem_strip = tk.Frame(body, bg="#1e293b", padx=14, pady=10, highlightthickness=1, highlightbackground="#334155")
        telem_strip.pack(fill="x", pady=(0, 10))

        # Col 1: Host info
        c1 = tk.Frame(telem_strip, bg="#1e293b")
        c1.pack(side="left", fill="y", padx=(0, 20))
        tk.Label(c1, text="Host-ID:", font=("Segoe UI", 8, "bold"), fg="#64748b", bg="#1e293b").pack(anchor="w")
        self.lbl_host_val = tk.Label(c1, text=self.config.get("host_id", socket.gethostname()), font=("Segoe UI", 10, "bold"), fg="#f59e0b", bg="#1e293b")
        self.lbl_host_val.pack(anchor="w")

        # Col 2: Server
        c2 = tk.Frame(telem_strip, bg="#1e293b")
        c2.pack(side="left", fill="y", padx=(0, 20))
        tk.Label(c2, text="Server:", font=("Segoe UI", 8, "bold"), fg="#64748b", bg="#1e293b").pack(anchor="w")
        self.lbl_srv_val = tk.Label(c2, text=self.config.get("server", "http://localhost:8000"), font=("Segoe UI", 9), fg="#38bdf8", bg="#1e293b")
        self.lbl_srv_val.pack(anchor="w")

        # Col 3: Zero-Trust State
        c3 = tk.Frame(telem_strip, bg="#1e293b")
        c3.pack(side="left", fill="y", padx=(0, 20))
        tk.Label(c3, text="Zero-Trust Status:", font=("Segoe UI", 8, "bold"), fg="#64748b", bg="#1e293b").pack(anchor="w")
        self.lbl_trust_val = tk.Label(c3, text="KOPPLUNG AUSSTEHEND", font=("Segoe UI", 9, "bold"), fg="#eab308", bg="#1e293b")
        self.lbl_trust_val.pack(anchor="w")

        # Col 4: KPI Pills
        c4 = tk.Frame(telem_strip, bg="#1e293b")
        c4.pack(side="right", fill="y")

        self.lbl_kpi_winget = tk.Label(c4, text="📦 3P Apps: 0", font=("Segoe UI", 9, "bold"), fg="#60a5fa", bg="#0f172a", padx=8, pady=3, relief="solid", bd=1)
        self.lbl_kpi_winget.pack(side="left", padx=4)

        self.lbl_kpi_winupd = tk.Label(c4, text="🪟 Windows: 0", font=("Segoe UI", 9, "bold"), fg="#818cf8", bg="#0f172a", padx=8, pady=3, relief="solid", bd=1)
        self.lbl_kpi_winupd.pack(side="left", padx=4)

        # 3. Actions Toolbar
        toolbar = tk.Frame(body, bg="#0f172a", pady=4)
        toolbar.pack(fill="x", pady=(0, 8))

        lbl_section = tk.Label(toolbar, text="Verfügbare Updates & Patches", font=("Segoe UI", 11, "bold"), fg="#ffffff", bg="#0f172a")
        lbl_section.pack(side="left")

        btn_box = tk.Frame(toolbar, bg="#0f172a")
        btn_box.pack(side="right")

        self.btn_scan = tk.Button(
            btn_box,
            text="🔍 Jetzt scannen",
            font=("Segoe UI", 9, "bold"),
            bg="#1e293b",
            fg="#f8fafc",
            activebackground="#334155",
            activeforeground="#ffffff",
            relief="flat",
            padx=12,
            pady=5,
            cursor="hand2",
            command=self.start_scan
        )
        self.btn_scan.pack(side="left", padx=4)

        self.btn_update_all = tk.Button(
            btn_box,
            text="⚡ Alle Updates installieren",
            font=("Segoe UI", 9, "bold"),
            bg="#f59e0b",
            fg="#0f172a",
            activebackground="#d97706",
            activeforeground="#0f172a",
            relief="flat",
            padx=14,
            pady=5,
            cursor="hand2",
            command=self.start_update_all
        )
        self.btn_update_all.pack(side="left", padx=4)

        # 4. Updates Treeview Table
        table_frame = tk.Frame(body, bg="#1e293b", highlightthickness=1, highlightbackground="#334155")
        table_frame.pack(fill="both", expand=True)

        columns = ("category", "name", "curr_ver", "new_ver")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")

        self.tree.heading("category", text="Typ")
        self.tree.heading("name", text="Paket / Programmname")
        self.tree.heading("curr_ver", text="Installiert")
        self.tree.heading("new_ver", text="Neu verfügbar")

        self.tree.column("category", width=110, anchor="center")
        self.tree.column("name", width=340, anchor="w")
        self.tree.column("curr_ver", width=140, anchor="w")
        self.tree.column("new_ver", width=140, anchor="w")

        # Scrollbar
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)

        # Table selection action button bar
        table_act_bar = tk.Frame(body, bg="#0f172a", pady=6)
        table_act_bar.pack(fill="x")

        self.btn_patch_selected = tk.Button(
            table_act_bar,
            text="Ausgewähltes Update installieren",
            font=("Segoe UI", 9),
            bg="#334155",
            fg="#cbd5e1",
            activebackground="#475569",
            activeforeground="#ffffff",
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
            command=self.start_patch_selected
        )
        self.btn_patch_selected.pack(side="left")

        # 5. Live Progress HUD Section
        hud_frame = tk.Frame(self.root, bg="#1e293b", padx=16, pady=10, highlightthickness=1, highlightbackground="#334155")
        hud_frame.pack(fill="x", side="bottom")

        hud_top = tk.Frame(hud_frame, bg="#1e293b")
        hud_top.pack(fill="x", pady=(0, 4))

        self.lbl_status_msg = tk.Label(hud_top, text="Bereit.", font=("Segoe UI", 9), fg="#94a3b8", bg="#1e293b")
        self.lbl_status_msg.pack(side="left")

        self.lbl_pct = tk.Label(hud_top, text="0%", font=("Segoe UI", 9, "bold"), fg="#f59e0b", bg="#1e293b")
        self.lbl_pct.pack(side="right")

        self.progress_bar = ttk.Progressbar(hud_frame, orient="horizontal", mode="determinate")
        self.progress_bar.pack(fill="x")

    def _load_cached_state(self):
        self.config = load_agent_config()
        self.lbl_host_val.config(text=self.config.get("host_id", socket.gethostname()))
        self.lbl_srv_val.config(text=self.config.get("server", ""))

        if self.config.get("paired"):
            self.lbl_trust_val.config(text="✔ GEKOPPELT (Trusted)", fg="#22c55e")
        elif self.config.get("token"):
            self.lbl_trust_val.config(text="⏳ REGISTRIERT (Ausstehend)", fg="#eab308")
        else:
            self.lbl_trust_val.config(text="✖ NICHT GEKOPPELT", fg="#ef4444")

    def refresh_status_from_service(self):
        def _fetch():
            if self.ipc_client and self.ipc_client.is_connected and self.ipc_client.loop:
                try:
                    coro = self.ipc_client.request("get_status", timeout=5.0)
                    fut = asyncio.run_coroutine_threadsafe(coro, self.ipc_client.loop)
                    resp = fut.result()
                    data = resp.get("data", {})
                    self.root.after(0, lambda: self._apply_service_status(data))
                    return
                except Exception as e:
                    logger.debug(f"IPC status fetch error: {e}")

            # Fallback to local config check
            self.root.after(0, self._apply_fallback_status)

        threading.Thread(target=_fetch, daemon=True).start()
        # Schedule next periodic status check every 3 seconds
        try:
            self.root.after(3000, self.refresh_status_from_service)
        except Exception:
            pass

    def _apply_service_status(self, data: dict):
        if "error" in data:
            logger.debug(f"Service returned error: {data['error']}")
            return

        connected = data.get("connected", False)
        paired = data.get("paired", False)
        server = data.get("server")
        host_id = data.get("host_id")

        if server:
            self.lbl_srv_val.config(text=server)
        if host_id:
            self.lbl_host_val.config(text=host_id)

        if connected:
            self.lbl_conn_status.config(text="● SERVER VERBUNDEN", fg="#22c55e", bg="#0f172a")
        else:
            self.lbl_conn_status.config(text="● OFFLINE / LOKAL", fg="#94a3b8", bg="#0f172a")

        if paired:
            self.lbl_trust_val.config(text="✔ GEKOPPELT (Trusted)", fg="#22c55e")

        updates = data.get("updates", [])
        if updates or not self.updates:
            self.set_updates(updates)

    def _apply_fallback_status(self):
        self._load_cached_state()
        try:
            state_file = Path(os.environ.get("ProgramData", "C:/ProgramData")) / "HoneyBadger" / "state.json"
            if state_file.exists():
                with open(state_file, "r", encoding="utf-8") as f:
                    state = json.load(f)
                cached_upd = state.get("updates", [])
                if cached_upd and not self.updates:
                    self.set_updates(cached_upd)
        except Exception:
            pass
        if self.config.get("paired"):
            self.lbl_conn_status.config(text="● GEKOPPELT (Warte auf Dienst-IPC...)", fg="#f59e0b")
        else:
            self.lbl_conn_status.config(text="● STANDALONE MODUS", fg="#f59e0b")

    def set_updates(self, updates: List[Dict[str, Any]]):
        self.updates = updates
        # Clear tree
        for item in self.tree.get_children():
            self.tree.delete(item)

        has_winget = self.winget_mgr.is_available() or any(u.get("category") == "winget" for u in updates)
        has_notice = any(u.get("id") == "notice-winget-missing" for u in updates)
        winget_count = sum(1 for u in updates if u.get("category") == "winget")
        winupd_count = sum(1 for u in updates if u.get("category") == "windows_update")

        if not has_winget or has_notice:
            self.lbl_kpi_winget.config(text="📦 3P Apps: Nicht installiert", fg="#f59e0b")
        else:
            self.lbl_kpi_winget.config(text=f"📦 3P Apps: {winget_count}", fg="#f8fafc")
        self.lbl_kpi_winupd.config(text=f"🪟 Windows: {winupd_count}")

        for u in updates:
            cat = u.get("category", "")
            if cat == "notice":
                cat_display = "⚠️ Hinweis"
            elif cat == "winget":
                cat_display = "3P App"
            elif cat == "windows_update":
                cat_display = "Windows"
            else:
                cat_display = cat
            name = u.get("name", u.get("id", ""))
            curr_v = u.get("current_version", "–")
            new_v = u.get("new_version", "–")
            self.tree.insert("", "end", iid=u.get("id"), values=(cat_display, name, curr_v, new_v))

        if not updates:
            self.tree.insert("", "end", values=("–", "Keine ausstehenden Updates vorhanden. System ist aktuell.", "–", "–"))

    def start_scan(self):
        if self.is_scanning or self.is_updating:
            return
        self.is_scanning = True
        self.btn_scan.config(state="disabled", text="Scanne...")
        self.lbl_status_msg.config(text="Prüfe Winget und Windows Updates...", fg="#f59e0b")
        self.progress_bar["value"] = 15
        self.lbl_pct.config(text="15%")

        def _do_scan():
            # If IPC client connected, ask agent service
            if self.ipc_client and self.ipc_client.is_connected and self.ipc_client.loop:
                try:
                    coro = self.ipc_client.request("trigger_scan", timeout=150.0)
                    fut = asyncio.run_coroutine_threadsafe(coro, self.ipc_client.loop)
                    resp = fut.result()
                    updates = resp.get("updates", [])
                    self.root.after(0, lambda: self._on_scan_finished(updates, from_ipc=True))
                    return
                except Exception as e:
                    logger.warning(f"IPC scan error, fallback to local scan: {e}")

            # Local fallback scan
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            all_upd = []
            try:
                winget_upd = loop.run_until_complete(self.winget_mgr.scan_updates())
                all_upd.extend(winget_upd)
                win_upd = loop.run_until_complete(self.winupdate_mgr.scan_updates())
                all_upd.extend(win_upd)
            except Exception as e:
                logger.error(f"Local scan error: {e}")
            finally:
                loop.close()

            self.root.after(0, lambda: self._on_scan_finished(all_upd, from_ipc=False))

        threading.Thread(target=_do_scan, daemon=True).start()

    def _on_scan_finished(self, updates: list, from_ipc: bool = False):
        self.is_scanning = False
        self.btn_scan.config(state="normal", text="🔍 Jetzt scannen")
        self.progress_bar["value"] = 100
        self.lbl_pct.config(text="100%")
        self.lbl_status_msg.config(text=f"Scan abgeschlossen. {len(updates)} Update(s) gefunden.", fg="#22c55e")
        self.set_updates(updates)

        # Synchronize scan results to HoneyBadger SYSTEM agent service & web dashboard only for local fallback scans
        if not from_ipc and self.ipc_client and self.ipc_client.is_connected and self.ipc_client.loop:
            try:
                coro = self.ipc_client.send({"type": "sync_updates", "updates": updates})
                asyncio.run_coroutine_threadsafe(coro, self.ipc_client.loop)
                logger.info(f"Synchronized {len(updates)} updates from GUI to agent service.")
            except Exception as e:
                logger.debug(f"Could not sync GUI updates to agent service: {e}")

    def start_update_all(self):
        actual_updates = [u for u in self.updates if u.get("category") != "notice"]
        if not actual_updates:
            messagebox.showinfo("HoneyBadger", "Keine ausstehenden Updates vorhanden.")
            return
        if self.is_updating:
            return

        confirm = messagebox.askyesno("HoneyBadger", f"Möchten Sie alle {len(actual_updates)} Updates jetzt installieren?")
        if not confirm:
            return

        self._execute_update(target="all", category="all")

    def start_patch_selected(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("HoneyBadger", "Bitte wählen Sie ein Update aus der Tabelle aus.")
            return
        target_id = selected[0]
        # Find item category
        item = next((u for u in self.updates if u.get("id") == target_id), None)
        category = item.get("category", "winget") if item else "winget"
        target_name = item.get("name", target_id) if item else target_id

        if category == "notice":
            messagebox.showinfo("HoneyBadger", f"System-Hinweis:\n\n{target_name}\n\nBitte installieren Sie den Microsoft 'App-Installer' (Winget), um Drittanbieter-Programme verwalten zu können.")
            return

        confirm = messagebox.askyesno("HoneyBadger", f"Möchten Sie das Update für '{target_name}' jetzt installieren?")
        if not confirm:
            return

        self._execute_update(target=target_id, category=category)

    def _execute_update(self, target: str, category: str):
        self.is_updating = True
        self.btn_update_all.config(state="disabled")
        self.btn_patch_selected.config(state="disabled")
        self.lbl_status_msg.config(text=f"Starte Update für '{target}'...", fg="#f59e0b")
        self.progress_bar["value"] = 5
        self.lbl_pct.config(text="5%")

        def _do_update():
            # If IPC client connected, delegate to SYSTEM service
            if self.ipc_client and self.ipc_client.is_connected and self.ipc_client.loop:
                try:
                    coro = self.ipc_client.request("trigger_update", extra={"target": target, "category": category}, timeout=10.0)
                    fut = asyncio.run_coroutine_threadsafe(coro, self.ipc_client.loop)
                    fut.result()
                    return
                except Exception as e:
                    logger.warning(f"IPC update request error: {e}")

            # Local fallback execution
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                async def _cb(pct, msg, status, reboot):
                    self.root.after(0, lambda: self._apply_progress(pct, msg, status))

                if category == "windows_update":
                    loop.run_until_complete(self.winupdate_mgr.install_update(target, "local-task", _cb))
                elif category == "all" or target == "all":
                    loop.run_until_complete(self.winget_mgr.install_update("all", "local-task", _cb))
                    loop.run_until_complete(self.winupdate_mgr.install_update("all", "local-task", _cb))
                else:
                    loop.run_until_complete(self.winget_mgr.install_update(target, "local-task", _cb))
            except Exception as e:
                self.root.after(0, lambda: self._apply_progress(0, f"Fehler: {e}", "failed"))
            finally:
                loop.close()

        threading.Thread(target=_do_update, daemon=True).start()

    def _apply_progress(self, pct: int, msg: str, status: str):
        self.progress_bar["value"] = pct
        self.lbl_pct.config(text=f"{pct}%")
        color = "#ef4444" if status == "failed" else ("#22c55e" if status == "success" else "#f59e0b")
        self.lbl_status_msg.config(text=msg, fg=color)

        if status in ("success", "failed"):
            self.is_updating = False
            self.btn_update_all.config(state="normal")
            self.btn_patch_selected.config(state="normal")
            if status == "success":
                # Rescan to refresh remaining list
                self.root.after(1500, self.start_scan)

    def on_ipc_progress(self, data: dict):
        pct = data.get("progress_percent", 0)
        msg = data.get("message", "")
        status = data.get("status", "running")
        self.root.after(0, lambda: self._apply_progress(pct, msg, status))

    def on_ipc_updates_changed(self, updates: list):
        self.root.after(0, lambda: self.set_updates(updates))

def run_gui():
    root = tk.Tk()
    app = HoneyBadgerWindowsGUI(root)
    root.mainloop()

if __name__ == "__main__":
    run_gui()
