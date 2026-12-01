"""
HoneyBadger PyInstaller Build Script
Builds standalone single-file binaries for Linux and Windows and places them in backend/releases/
"""
import os
import sys
import shutil
import platform
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
RELEASES_DIR = BASE_DIR / "backend" / "releases"
RELEASES_DIR.mkdir(parents=True, exist_ok=True)

def build():
    system = platform.system().lower()
    print(f"=== HoneyBadger Agent Builder for {system.upper()} ===")

    # Check PyInstaller
    try:
        import PyInstaller
    except ImportError:
        print("[*] Installing PyInstaller...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pyinstaller"])

    agent_main_script = BASE_DIR / "agent" / "agent_main.py"
    tray_script = BASE_DIR / "agent" / "windows" / "tray_helper.py"

    if system == "windows":
        # 1. Build Agent Executable
        print("[+] Compiling honeybadger-agent.exe...")
        subprocess.check_call([
            sys.executable, "-m", "PyInstaller",
            "--noconfirm",
            "--onefile",
            "--name", "honeybadger-agent-windows",
            "--paths", str(BASE_DIR),
            str(agent_main_script)
        ])

        # 2. Build Tray Executable (noconsole windowed app)
        print("[+] Compiling honeybadger-tray.exe...")
        subprocess.check_call([
            sys.executable, "-m", "PyInstaller",
            "--noconfirm",
            "--onefile",
            "--noconsole",
            "--name", "honeybadger-tray",
            "--paths", str(BASE_DIR),
            str(tray_script)
        ])

        # Move to releases
        dist_dir = BASE_DIR / "dist"
        shutil.copy2(dist_dir / "honeybadger-agent-windows.exe", RELEASES_DIR / "honeybadger-agent-windows.exe")
        shutil.copy2(dist_dir / "honeybadger-tray.exe", RELEASES_DIR / "honeybadger-tray.exe")
        print(f"[✓] Artifacts copied to: {RELEASES_DIR}")

    else:
        # Linux
        print("[+] Compiling honeybadger-agent-linux...")
        subprocess.check_call([
            sys.executable, "-m", "PyInstaller",
            "--noconfirm",
            "--onefile",
            "--name", "honeybadger-agent-linux",
            "--paths", str(BASE_DIR),
            str(agent_main_script)
        ])

        dist_dir = BASE_DIR / "dist"
        shutil.copy2(dist_dir / "honeybadger-agent-linux", RELEASES_DIR / "honeybadger-agent-linux")
        print(f"[✓] Artifact copied to: {RELEASES_DIR}")

if __name__ == "__main__":
    build()
