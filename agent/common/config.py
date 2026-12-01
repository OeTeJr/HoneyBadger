import os
import sys
import json
import socket
import platform
from pathlib import Path
from typing import Dict, Any, Tuple

def get_config_paths() -> Tuple[Path, Path]:
    """Returns (agent.env path, credentials.json path) based on OS."""
    if platform.system().lower() == "windows":
        prog_data = Path(os.environ.get("ProgramData", "C:\\ProgramData")) / "HoneyBadger"
        candidates = [
            Path("C:/Program Files/Honeybadger"),
            Path(sys.executable).parent if hasattr(sys, "executable") else None,
            prog_data,
            Path.cwd()
        ]
        
        env_file = None
        for base in candidates:
            if base and (base / "agent.env").exists():
                env_file = base / "agent.env"
                break
        if not env_file:
            env_file = Path("C:/Program Files/Honeybadger/agent.env")

        # Check credentials.json in ProgramData first (writable by service/app), then Program Files
        cred_candidates = [
            prog_data / "credentials.json",
            Path("C:/Program Files/Honeybadger/credentials.json")
        ]
        cred_file = None
        for c in cred_candidates:
            if c.exists():
                cred_file = c
                break
        if not cred_file:
            cred_file = prog_data / "credentials.json"

        return env_file, cred_file
    else:
        cfg = Path("/etc/honeybadger")
        return cfg / "agent.env", cfg / "credentials.json"

def load_agent_config() -> Dict[str, Any]:
    """
    Loads agent configuration by inspecting:
    1. System environment variables
    2. /etc/honeybadger/agent.env (or Windows ProgramData)
    3. credentials.json (permanent paired token)
    """
    env_file, cred_file = get_config_paths()

    config = {
        "server": os.getenv("HONEYBADGER_SERVER", "http://localhost:8000"),
        "host_id": os.getenv("HONEYBADGER_HOST_ID") or socket.gethostname().lower(),
        "token": os.getenv("HONEYBADGER_AGENT_TOKEN") or os.getenv("HONEYBADGER_ENROLLMENT_TOKEN", ""),
        "paired": False,
        "token_source": "environment"
    }

    # 1. Parse agent.env if file exists
    if env_file.exists():
        try:
            with open(env_file, "r", encoding="utf-8-sig") as f:
                for line in f:
                    line = line.strip().lstrip('\ufeff')
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        k = k.strip().lstrip('\ufeff')
                        v = v.strip(' "\'')
                        if k == "HONEYBADGER_SERVER":
                            if not os.getenv("HONEYBADGER_SERVER") or config["server"] == "http://localhost:8000":
                                config["server"] = v
                                os.environ["HONEYBADGER_SERVER"] = v
                        elif k == "HONEYBADGER_HOST_ID":
                            if not os.getenv("HONEYBADGER_HOST_ID"):
                                config["host_id"] = v
                                os.environ["HONEYBADGER_HOST_ID"] = v
                        elif k == "HONEYBADGER_AGENT_TOKEN":
                            if not os.getenv("HONEYBADGER_AGENT_TOKEN") and not config["token"]:
                                config["token"] = v
                                config["token_source"] = str(env_file)
                                os.environ["HONEYBADGER_AGENT_TOKEN"] = v
        except Exception:
            pass

    # 2. Check credentials.json (permanent mutual trust token after enrollment)
    if cred_file.exists():
        try:
            with open(cred_file, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
                if data.get("host_token"):
                    config["token"] = data["host_token"]
                    config["paired"] = True
                    config["token_source"] = str(cred_file)
        except Exception:
            pass

    if config["token"] and config["token"].startswith("hb_sec_"):
        config["paired"] = True

    return config
