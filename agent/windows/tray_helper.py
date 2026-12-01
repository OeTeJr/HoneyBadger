import asyncio
import os
import sys
import threading
import logging
from pathlib import Path
from typing import Optional

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    from PIL import Image
    import pystray
except ImportError:
    pystray = None
    Image = None

import tkinter as tk
from agent.windows.ipc import IPCClient, DEFAULT_IPC_PORT
from agent.windows.gui import HoneyBadgerWindowsGUI, get_asset_path

from logging.handlers import RotatingFileHandler

log_handlers = [logging.StreamHandler(sys.stdout)]
for candidate_dir in (
    Path("C:/Program Files/Honeybadger"),
    Path(os.environ.get("LOCALAPPDATA", "")) / "HoneyBadger",
    Path(os.environ.get("TEMP", "C:/Windows/Temp")),
):
    if not str(candidate_dir).strip():
        continue
    try:
        candidate_dir.mkdir(parents=True, exist_ok=True)
        log_file = candidate_dir / "tray.log"
        file_handler = RotatingFileHandler(str(log_file), maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        file_handler.setFormatter(logging.Formatter("%(asctime)s [TRAY] %(levelname)s: %(message)s"))
        log_handlers.append(file_handler)
        break
    except Exception:
        continue

logging.basicConfig(level=logging.INFO, format="%(asctime)s [TRAY] %(levelname)s: %(message)s", handlers=log_handlers)
logger = logging.getLogger("honeybadger.tray")

def load_tray_icon_image() -> Image.Image:
    """Loads HoneyBadger logo image for tray icon."""
    for fn in ["icon-64.png", "icon.ico", "ícon-honeybadger.png"]:
        p = get_asset_path(fn)
        if p.exists():
            try:
                img = Image.open(p)
                return img.resize((64, 64))
            except Exception:
                pass
    # Fallback badge
    from PIL import ImageDraw
    img = Image.new('RGBA', (64, 64), color=(0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((4, 4, 60, 60), fill="#22c55e", outline="#0f172a", width=3)
    return img

class TrayHelper:
    def __init__(self, port: int = DEFAULT_IPC_PORT):
        self.port = port
        self.icon: Optional[pystray.Icon] = None
        self.ipc_client: Optional[IPCClient] = None
        self.loop: Optional[asyncio.AbstractEventLoop] = None

        self.tk_root: Optional[tk.Tk] = None
        self.gui_app: Optional[HoneyBadgerWindowsGUI] = None
        self._gui_ready = threading.Event()

    def show_popup_close_prompt(self, target: str, process_name: str) -> str:
        """Modal prompt when an app needs to be closed before update."""
        result = {"action": "delay"}
        prompt_done = threading.Event()

        def _do_prompt():
            win = tk.Toplevel(self.tk_root)
            win.title("HoneyBadger Wartungshinweis")
            win.geometry("460x220")
            win.resizable(False, False)
            win.attributes("-topmost", True)
            win.configure(bg="#0f172a")

            ico_path = get_asset_path("icon.ico")
            if ico_path.exists():
                try:
                    win.iconbitmap(str(ico_path))
                except Exception:
                    pass

            header_frame = tk.Frame(win, bg="#1e293b", padx=16, pady=12)
            header_frame.pack(fill="x")
            lbl_title = tk.Label(header_frame, text="🦡 HoneyBadger Update-Anforderung", font=("Segoe UI", 11, "bold"), fg="#f8fafc", bg="#1e293b")
            lbl_title.pack(anchor="w")

            body_frame = tk.Frame(win, bg="#0f172a", padx=20, pady=16)
            body_frame.pack(fill="both", expand=True)
            lbl_desc = tk.Label(
                body_frame,
                text=f"Ein Update für '{target}' steht an.\n\nDas Programm '{process_name}' ist derzeit geöffnet.\nBitte offene Dokumente speichern und schließen.",
                font=("Segoe UI", 10),
                fg="#cbd5e1",
                bg="#0f172a",
                justify="left"
            )
            lbl_desc.pack(anchor="w")

            btn_frame = tk.Frame(win, bg="#0f172a", padx=20, pady=14)
            btn_frame.pack(fill="x", side="bottom")

            def on_proceed():
                result["action"] = "proceed"
                win.destroy()
                prompt_done.set()

            def on_delay():
                result["action"] = "delay"
                win.destroy()
                prompt_done.set()

            win.protocol("WM_DELETE_WINDOW", on_delay)

            btn_p = tk.Button(btn_frame, text="Jetzt schließen & updaten", font=("Segoe UI", 9, "bold"), bg="#16a34a", fg="#ffffff", padx=12, pady=6, relief="flat", cursor="hand2", command=on_proceed)
            btn_p.pack(side="left")

            btn_d = tk.Button(btn_frame, text="Später (1 Std.)", font=("Segoe UI", 9), bg="#334155", fg="#94a3b8", padx=12, pady=6, relief="flat", cursor="hand2", command=on_delay)
            btn_d.pack(side="right")

            win.after(120000, on_delay)

        self.tk_root.after(0, _do_prompt)
        prompt_done.wait(timeout=130)
        return result["action"]

    def show_popup_reboot_prompt(self):
        """Displays reboot required modal."""
        def _do_reboot():
            win = tk.Toplevel(self.tk_root)
            win.title("HoneyBadger Systemhinweis")
            win.geometry("440x190")
            win.resizable(False, False)
            win.attributes("-topmost", True)
            win.configure(bg="#0f172a")

            ico_path = get_asset_path("icon.ico")
            if ico_path.exists():
                try:
                    win.iconbitmap(str(ico_path))
                except Exception:
                    pass

            header_frame = tk.Frame(win, bg="#1e293b", padx=16, pady=10)
            header_frame.pack(fill="x")
            lbl_title = tk.Label(header_frame, text="⚠️ Systemneustart erforderlich", font=("Segoe UI", 11, "bold"), fg="#f59e0b", bg="#1e293b")
            lbl_title.pack(anchor="w")

            body_frame = tk.Frame(win, bg="#0f172a", padx=20, pady=14)
            body_frame.pack(fill="both", expand=True)
            lbl_desc = tk.Label(body_frame, text="Ein System-Patch erfordert einen Neustart Ihres Computers.\nEs wird niemals ohne Ihre Bestätigung neu gestartet.", font=("Segoe UI", 10), fg="#cbd5e1", bg="#0f172a", justify="left")
            lbl_desc.pack(anchor="w")

            btn_frame = tk.Frame(win, bg="#0f172a", padx=20, pady=12)
            btn_frame.pack(fill="x", side="bottom")

            def on_reboot_now():
                win.destroy()
                os.system('shutdown /r /t 60 /c "HoneyBadger Wartungs-Neustart in 60 Sekunden..."')

            def on_remind_later():
                win.destroy()

            tk.Button(btn_frame, text="Jetzt neu starten", font=("Segoe UI", 9, "bold"), bg="#dc2626", fg="#ffffff", padx=12, pady=6, relief="flat", cursor="hand2", command=on_reboot_now).pack(side="left")
            tk.Button(btn_frame, text="Später erinnern", font=("Segoe UI", 9), bg="#334155", fg="#94a3b8", padx=12, pady=6, relief="flat", cursor="hand2", command=on_remind_later).pack(side="right")

        self.tk_root.after(0, _do_reboot)

    async def _on_ipc_prompt_close(self, data: dict) -> str:
        target = data.get("target", "Anwendung")
        pname = data.get("process_name", "anwendung.exe")
        action = await asyncio.to_thread(self.show_popup_close_prompt, target, pname)
        return action

    async def _on_ipc_reboot(self):
        await asyncio.to_thread(self.show_popup_reboot_prompt)

    async def _on_ipc_winget_scan(self) -> list:
        try:
            from agent.windows.winget_manager import WingetManager
            wm = WingetManager()
            if wm.is_available():
                return await wm.scan_updates()
        except Exception as e:
            logger.warning(f"Error scanning winget in user session: {e}")
        return []

    async def _on_ipc_winget_upgrade(self, data: dict, progress_cb) -> str:
        try:
            from agent.windows.winget_manager import WingetManager
            wm = WingetManager()
            target = data.get("target", "all")
            task_id = data.get("task_id", "ipc-upg")
            return await wm.install_update(target, task_id, progress_cb, suppress_elevation_fail=True)
        except Exception as e:
            logger.warning(f"Error upgrading winget in user session: {e}")
            await progress_cb(0, f"User-Session Winget Fehler: {e}", "failed", False)
            return "failed"

    def open_gui(self, *args):
        """Displays and focuses the HoneyBadger GUI window."""
        if self.tk_root:
            def _show():
                self.tk_root.deiconify()
                self.tk_root.lift()
                self.tk_root.focus_force()
            self.tk_root.after(0, _show)

    def hide_gui(self):
        """Hides GUI window to system tray instead of exiting."""
        if self.tk_root:
            self.tk_root.withdraw()

    def request_scan(self, *args):
        if self.gui_app:
            self.tk_root.after(0, self.gui_app.start_scan)

    def request_update_all(self, *args):
        if self.gui_app:
            self.tk_root.after(0, self.gui_app.start_update_all)

    def quit_all(self, *args):
        if self.icon:
            self.icon.stop()
        if self.tk_root:
            self.tk_root.after(0, self.tk_root.destroy)

    def run(self, show_gui_initially: bool = False):
        """Main execution flow: Tkinter on main thread, pystray & IPC in background."""
        # 1. Initialize Tkinter on main thread
        self.tk_root = tk.Tk()
        self.tk_root.protocol("WM_DELETE_WINDOW", self.hide_gui)

        # 2. Setup IPC Client
        self.ipc_client = IPCClient(
            port=self.port,
            on_prompt_close=self._on_ipc_prompt_close,
            on_reboot=self._on_ipc_reboot,
            on_winget_scan=self._on_ipc_winget_scan,
            on_winget_upgrade=self._on_ipc_winget_upgrade
        )

        def _ipc_thread():
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            self.loop.run_until_complete(self.ipc_client.start())

        ipc_t = threading.Thread(target=_ipc_thread, daemon=True)
        ipc_t.start()

        # 3. Setup GUI App
        self.gui_app = HoneyBadgerWindowsGUI(self.tk_root, ipc_client=self.ipc_client)

        if not show_gui_initially:
            self.tk_root.withdraw()

        # 4. Setup Pystray Tray Icon in background thread
        if pystray:
            icon_img = load_tray_icon_image()
            menu = pystray.Menu(
                pystray.MenuItem("HoneyBadger öffnen", self.open_gui, default=True),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("🔍 Jetzt scannen", self.request_scan),
                pystray.MenuItem("⚡ Alle Updates installieren", self.request_update_all),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Beenden", self.quit_all)
            )
            self.icon = pystray.Icon("HoneyBadger", icon_img, "HoneyBadger Patch Console", menu)

            def _tray_thread():
                self.icon.run()

            tray_t = threading.Thread(target=_tray_thread, daemon=True)
            tray_t.start()

        # 5. Start Tkinter event loop
        self.tk_root.mainloop()

if __name__ == "__main__":
    show_gui = "--gui" in sys.argv or "-g" in sys.argv or "--show" in sys.argv
    helper = TrayHelper()
    helper.run(show_gui_initially=show_gui)
