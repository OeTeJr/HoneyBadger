import os
import re
import sys
import json
import time
import socket
import shutil
import subprocess
from pathlib import Path

# Fix sys.path for running directly as python -m agent.tui
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.layout import Layout
from rich.live import Live
from agent.common.protocol import AGENT_VERSION
from rich.text import Text
from rich import box

from agent.common.config import load_agent_config

def get_service_status():
    if shutil.which("systemctl"):
        try:
            res = subprocess.run(
                ["systemctl", "is-active", "honeybadger.service"],
                capture_output=True,
                text=True,
                timeout=2
            )
            status = res.stdout.strip()
            return "systemd", (status if status else "unknown")
        except Exception:
            return "systemd", "unknown"
    elif shutil.which("rc-service"):
        try:
            res = subprocess.run(
                ["rc-service", "honeybadger", "status"],
                capture_output=True,
                text=True,
                timeout=2
            )
            out = res.stdout.strip().lower()
            if "started" in out:
                return "OpenRC", "active"
            elif "stopped" in out:
                return "OpenRC", "stopped"
            return "OpenRC", (out if out else "unknown")
        except Exception:
            return "OpenRC", "unknown"
    return "Standalone", "running"

def get_recent_service_logs(lines: int = 8):
    if shutil.which("journalctl"):
        try:
            res = subprocess.run(
                ["journalctl", "-u", "honeybadger.service", "-n", str(lines), "--no-pager"],
                capture_output=True,
                text=True,
                timeout=2
            )
            output = res.stdout.strip()
            if output:
                return output.splitlines()[-lines:]
            return ["Keine Journal-Logs für honeybadger.service gefunden."]
        except Exception as e:
            return [f"Konnte journalctl nicht abfragen: {e}"]

    # OpenRC / Standalone log files
    combined = []
    for log_path in [Path("/var/log/honeybadger.log"), Path("/var/log/honeybadger.err")]:
        if log_path.exists():
            try:
                with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                    file_lines = [l.strip() for l in f.readlines() if l.strip()]
                    combined.extend(file_lines)
            except Exception:
                pass
    if combined:
        return combined[-lines:]
    return ["Warte auf Log-Einträge in /var/log/honeybadger.log..."]

def get_pending_updates():
    # Alpine Linux (apk)
    if shutil.which("apk"):
        try:
            # 1. Strategy A: apk list -u
            res_list = subprocess.run(
                ["apk", "list", "-u"],
                capture_output=True,
                text=True,
                timeout=5
            )
            list_lines = [l.strip() for l in res_list.stdout.splitlines() if "upgradable from:" in l]
            if list_lines:
                return list_lines[:10], len(list_lines)

            # 2. Strategy B: apk version -a -l '<'
            res = subprocess.run(
                ["apk", "version", "-a", "-l", "<"],
                capture_output=True,
                text=True,
                timeout=5
            )
            lines = [l.strip() for l in res.stdout.splitlines() if "<" in l and not l.startswith("Installed:")]
            if lines:
                return lines[:10], len(lines)

            # 3. Strategy C: apk version -u -l '<'
            res_u = subprocess.run(
                ["apk", "version", "-u", "-l", "<"],
                capture_output=True,
                text=True,
                timeout=5
            )
            lines_u = [l.strip() for l in res_u.stdout.splitlines() if "<" in l and not l.startswith("Installed:")]
            return lines_u[:10], len(lines_u)
        except Exception:
            return [], 0
    # Debian/Ubuntu (apt)
    elif shutil.which("apt"):
        try:
            res = subprocess.run(
                ["apt", "list", "--upgradable"],
                capture_output=True,
                text=True,
                timeout=5
            )
            lines = [l for l in res.stdout.splitlines() if "/" in l and not l.startswith("Listing")]
            return lines[:10], len(lines)
        except Exception:
            return [], 0
    return [], 0

def render_dashboard(console: Console, live_tick: int) -> Layout:
    config = load_agent_config()
    svc_type, service_status = get_service_status()
    logs = get_recent_service_logs(7)
    pending_updates, total_updates = get_pending_updates()

    layout = Layout()
    layout.split_column(
        Layout(name="header", size=4),
        Layout(name="body", ratio=1),
        Layout(name="footer", size=3)
    )

    # 1. Header
    spinner = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"][live_tick % 10]
    header_text = Text()
    header_text.append(f" {spinner} ", style="bold gold1")
    header_text.append("HONEYBADGER ", style="bold white")
    header_text.append("CLIENT CONSOLE (TUI) ", style="bold cyan")
    header_text.append(" • Zero-Trust Patch & Docker Node", style="slate_grey")
    
    header_panel = Panel(
        header_text,
        style="bold white on grey11",
        border_style="yellow"
    )
    layout["header"].update(header_panel)

    # 2. Body Split
    layout["body"].split_row(
        Layout(name="left", ratio=5),
        Layout(name="right", ratio=6)
    )

    # Left: Host & Enrollment State
    info_table = Table(box=box.SIMPLE_HEAD, show_edge=False, expand=True)
    info_table.add_column("Eigenschaft", style="bold cyan", width=18)
    info_table.add_column("Wert", style="white")

    info_table.add_row("Host-ID", f"[bold yellow]{config['host_id']}[/]")
    info_table.add_row("Hostname", socket.gethostname())
    info_table.add_row("HoneyBadger Server", f"[underline blue]{config['server']}[/]")
    
    # Registration / Enrollment status
    if config["paired"]:
        enroll_badge = "[bold green]✔ GEKOPPELT (Mutual Trust aktiv)[/]"
    elif config["token"]:
        enroll_badge = "[bold yellow]⏳ REGISTRIERT (Kopplung ausstehend)[/]"
    else:
        enroll_badge = "[bold red]✖ NICHT REGISTRIERT (Kein Token)[/]"
    info_table.add_row("Zero-Trust Status", enroll_badge)

    token_display = config["token"][:12] + "..." if len(config["token"]) > 12 else (config["token"] or "keiner")
    info_table.add_row("Aktives Geheimnis", f"[grey70]{token_display}[/]")
    info_table.add_row("Token-Quelle", f"[grey50]{config['token_source']}[/]")

    # Service Status
    svc_color = "green" if service_status == "active" else ("yellow" if "activating" in service_status else "red")
    info_table.add_row(f"Dienst ({svc_type})", f"[bold {svc_color}]{service_status.upper()}[/]")
    info_table.add_row("Ausstehende Updates", f"[bold {'red' if total_updates > 0 else 'green'}]{total_updates} Pakete[/]")

    left_panel = Panel(
        info_table,
        title="[bold yellow]Host- & Verbindungsstatus[/]",
        border_style="grey35"
    )
    layout["left"].update(left_panel)

    # Right: Live Logs & Updates preview
    layout["right"].split_column(
        Layout(name="updates", ratio=4),
        Layout(name="logs", ratio=5)
    )

    # Updates list
    updates_table = Table(box=box.MINIMAL, expand=True, show_header=True)
    updates_table.add_column("Paket", style="bold yellow")
    updates_table.add_column("Version", style="grey70")

    if pending_updates:
        for upd in pending_updates[:5]:
            if "<" in upd:
                parts = upd.split("<", 1)
                pkg_name = parts[0].strip()
                ver_info = parts[1].strip()
            elif "upgradable from:" in upd:
                m = re.match(r"^([^\s]+)-([0-9][^\s]*)\s+.*\[upgradable from:\s*([^\s\]]+)\]", upd)
                if m:
                    pkg_name = m.group(1)
                    ver_info = f"{m.group(3)} -> {m.group(2)}"
                else:
                    parts = upd.split()
                    pkg_name = parts[0] if parts else upd
                    ver_info = "upgradable"
            else:
                parts = upd.split(" ", 2)
                pkg_name = parts[0] if parts else upd
                ver_info = parts[1] if len(parts) > 1 else ""
            updates_table.add_row(pkg_name, ver_info)
    else:
        updates_table.add_row("[green]System ist aktuell[/]", "")

    layout["updates"].update(Panel(
        updates_table,
        title=f"[bold cyan]Verfügbare Updates ({total_updates})[/]",
        border_style="grey35"
    ))

    # Journal logs
    log_text = Text()
    for l in logs:
        if "error" in l.lower() or "failed" in l.lower():
            log_text.append(l + "\n", style="bold red")
        elif "registered" in l.lower() or "enrolled" in l.lower() or "connected" in l.lower():
            log_text.append(l + "\n", style="bold green")
        elif "scan" in l.lower() or "progress" in l.lower():
            log_text.append(l + "\n", style="yellow")
        else:
            log_text.append(l + "\n", style="grey66")

    layout["logs"].update(Panel(
        log_text,
        title="[bold green]Dienst Live-Logs[/]",
        border_style="grey35"
    ))

    # Footer
    footer_text = Text.from_markup(
        f"[bold cyan]Tasten:[/] [yellow][q][/] Beenden  •  [yellow][r][/] Neu laden  •  [yellow][u][/] System-Scan anfordern  •  HoneyBadger v{AGENT_VERSION} • © 2026 OeTeJr"
    )
    layout["footer"].update(Panel(footer_text, style="white on grey15", border_style="grey27"))

    return layout

def run_tui():
    console = Console()
    console.clear()
    tick = 0
    with Live(render_dashboard(console, tick), refresh_per_second=2, screen=True) as live:
        try:
            while True:
                time.sleep(0.5)
                tick += 1
                live.update(render_dashboard(console, tick))
        except KeyboardInterrupt:
            pass

if __name__ == "__main__":
    run_tui()
