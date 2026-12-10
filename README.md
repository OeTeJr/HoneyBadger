<div align="center">

# 🦡 HoneyBadger
### Zentrales Patch-, Flotten- & Container-Management-System

[![Python Version](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue?logo=python)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-009688?logo=fastapi)](https://fastapi.tiangolo.com)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-asyncpg-336791?logo=postgresql)](https://www.postgresql.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-16%20passed-brightgreen?logo=pytest)](tests/)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20HoneyBadger-ff5e5b?logo=ko-fi&logoColor=white)](https://ko-fi.com/oetejr)

**HoneyBadger** ist ein selbstgehostetes, lizenzfreies Patch-Management- und Docker-Update-System für Homelabs und kleine bis mittlere IT-Umgebungen.  
Alle verwalteten Clients (**Debian/Ubuntu**, **Alpine Linux**, **Docker-Hosts**, **Windows 10/11**) verbinden sich ausschließlich **ausgehend per WebSocket (WSS/WS)** zum zentralen Server.

> 🔒 **Kein offener SSH-Port, kein WinRM**, keine eingehenden Firewall-Freigaben auf den Clients nötig.  
> 📊 **Echte Live-Fortschrittswerte** (APT Status-FD, APK, Docker-Layer-Bytes, Winget & Windows Update).  
> 🛡️ **Zero-Trust Onboarding** mit temporären Enrollment-Tokens und permanentem Host-Geheimnis.

</div>

---

## 📑 Inhaltsverzeichnis

- [Kurzbeschreibung & Features](#-kurzbeschreibung--features)
- [Voraussetzungen](#-voraussetzungen)
- [Projekt- & Dateistruktur](#-projekt---dateistruktur)
- [Sicherheit & Passwörter (Vor dem Start)](#-sicherheit--passwörter-vor-dem-start)
- [Server-Installation (Docker Compose)](#-server-installation-docker-compose)
- [Server-Installation (Manuell mit Python)](#-server-installation-manuell-mit-python)
- [Linux- & Docker-Clients einbinden](#-linux---docker-clients-einbinden)
- [Windows-Clients & Tray-Helper](#-windows-clients--tray-helper)
- [Authentifizierung & Authentik SSO](#-authentifizierung--authentik-sso)
- [Agent Self-Update & Windows Build](#-agent-self-update--windows-build)
- [Automatisierte Tests](#-automatisierte-tests)

---

## 🌟 Kurzbeschreibung & Features

HoneyBadger bündelt System- und Anwendungs-Updates über Betriebssystemgrenzen hinweg in einem zentralen Web-Dashboard:

- **Linux (Debian/Ubuntu & Alpine):** Scannt und installiert `apt`- bzw. `apk`-Updates und erkennt automatisch ausstehende Kernel-/Systemneustarts (`/var/run/reboot-required`).
- **Docker-Hosts:** Prüft laufende Container gegen die Registry auf neuere Image-Digests und erstellt Container mit identischer Konfiguration (Env, Volumes, Ports, Labels, Restart-Policy) neu.
- **Windows 10/11:** Kombiniert **Windows Update** (COM API) und **Winget** (3rd-Party Apps im SYSTEM- sowie Benutzerkontext).
- **Benutzerfreundliche Windows-Dialoge:** Erkennt laufende Anwendungen via `psutil` und fragt vor dem Schließen freundlich nach; bei erforderlichen Neustarts erscheint eine dezente Erinnerung ohne Zwangs-Reboot.
- **Zero-Trust Onboarding:** Neue Hosts melden sich mit einem einmaligen Enrollment-Token (`hb_enroll_...`) oder dem Flotten-Token an und erhalten beim Erstkontakt ein permanentes Host-Secret (`hb_sec_...`).

---

## 📋 Voraussetzungen

### Server
- **Docker & Docker Compose** *(empfohlen)* oder **Python 3.11 / 3.12**
- **Datenbank:** PostgreSQL *(empfohlen für Produktion)* oder integriertes SQLite (Fallback ohne Konfiguration)
- **Reverse Proxy (optional, empfohlen für Internet-/LAN-Betrieb):** z. B. Nginx, Caddy, Traefik oder Cloudflare Tunnel mit HTTPS/WSS

### Linux-Clients
- Debian / Ubuntu (`apt`) oder Alpine Linux (`apk`)
- `curl`, `python3` (mit `venv`) – wird vom Installer bei Bedarf eingerichtet
- Optional: Docker Engine + Zugriff auf `/var/run/docker.sock` für Container-Updates

### Windows-Clients
- Windows 10 oder Windows 11 (x64)
- PowerShell (als Administrator für die Erstinstallation)
- **Winget** (App Installer) für 3rd-Party-App-Updates
- *Hinweis für Windows 11 Smart App Control:* Falls Smart App Control unsignierte EXEs blockiert, wechselt der Installer automatisch in den **Python-Runtime-Modus** oder nutzt lokal signierte Binaries (siehe `scripts/sign-windows.ps1`).

---

## 📁 Projekt- & Dateistruktur

```text
Honeybadger/
├── docker-compose.yml            # Container-Setup für den HoneyBadger Server
├── Dockerfile                    # Alpine-basiertes Server-Image (FastAPI + Uvicorn)
├── .env.example                  # Vorlage für alle Server-Umgebungsvariablen
├── requirements-backend.txt      # Python-Abhängigkeiten für das Backend
├── requirements-agent.txt        # Python-Abhängigkeiten für den Agenten
├── pytest.ini                    # Pytest-Konfiguration
│
├── backend/
│   ├── run.py                    # Einstiegspunkt für lokalen Server-Start
│   ├── app/
│   │   ├── main.py               # FastAPI App, WebSocket-Endpunkte (/ws/agent, /ws/dashboard)
│   │   ├── config.py             # Zentrale Settings (DB, JWT, Auth, Fleet-Token, Version)
│   │   ├── database.py           # Async SQLAlchemy Setup (PostgreSQL / SQLite)
│   │   ├── models.py             # DB-Modelle (Hosts, Users, Tasks, Audit-Logs)
│   │   ├── schemas.py            # Pydantic-Schemas für API & WebSocket
│   │   ├── auth.py               # Passwort-Hashing (bcrypt), JWT-Cookies & Authentik OIDC
│   │   ├── ws_hub.py             # WebSocket-Verbindungsmanager & Host-Status-Synchronisation
│   │   ├── routes/
│   │   │   ├── api.py            # REST-API (Hosts, Scans, Updates, Self-Update, Logs)
│   │   │   ├── auth_routes.py    # Login, Logout, Authentik SSO Callback
│   │   │   ├── installers.py     # Dynamische Installer & Deinstaller (.sh / .ps1)
│   │   │   └── releases.py       # Auslieferung von EXEs, Icons & agent_bundle.tar.gz
│   │   └── templates/            # Web-Dashboard & Login HTML/JS/CSS
│   └── releases/                 # Gebaute Windows-EXEs, Icons & Code-Signing-Zertifikat
│
├── agent/
│   ├── agent_main.py             # Hauptprozess des Agenten (Linux-Daemon & Windows-Dienst)
│   ├── updater.py                # Self-Update-Logik (Windows & Linux)
│   ├── tui.py                    # Terminal-Oberfläche (`honeybadger`) für Linux-Clients
│   ├── common/
│   │   ├── config.py             # Laden von agent.env & credentials.json
│   │   ├── protocol.py           # WebSocket-Nachrichten & zentrale AGENT_VERSION
│   │   └── ws_client.py          # Ausgehender WebSocket-Client mit Auto-Reconnect
│   ├── linux/
│   │   ├── apt_manager.py        # APT Scan & Update mit Status-FD Fortschrittsparser
│   │   ├── apk_manager.py        # Alpine APK Scan & Update
│   │   └── docker_manager.py     # Docker Image-Digest-Check & Container-Neuerstellung
│   └── windows/
│       ├── win_service.py        # Windows-Dienst-Integration (SYSTEM-Kontext)
│       ├── win_update_manager.py # Windows Update Scan/Install & Reboot-Pending-Prüfung
│       ├── winget_manager.py     # Winget Scan/Upgrade (SYSTEM + User-Fallback)
│       ├── process_checker.py    # Prüfung auf geöffnete Programme vor App-Updates
│       ├── ipc.py                # Lokaler IPC-Server/Client zwischen Dienst & Tray
│       ├── tray_helper.py        # System-Tray-Icon & Popup-Dialoge in der Benutzersitzung
│       └── gui.py                # Windows Status-GUI
│
├── scripts/
│   ├── build_agent.py            # PyInstaller-Build-Skript für Agent-Binaries
│   ├── sign-windows.ps1          # Selbstsignierung der Windows-EXEs (Code-Signing)
│   ├── install.sh / install.ps1  # Lokale Referenz-Installationsskripte
│
├── docs/images/                  # Screenshots für die Dokumentation
└── tests/                        # Automatisierte Pytest-Suite (API, Auth, Parser, WS)
```

---

## 🔐 Sicherheit & Passwörter (Vor dem Start)

> **Wichtig vor dem ersten Start:** In `.env.example` und `docker-compose.yml` stehen Platzhalterwerte. Ändern Sie vor dem produktiven Einsatz unbedingt **alle** folgenden Werte:

| Variable | Bedeutung | Empfehlung |
| :--- | :--- | :--- |
| `HONEYBADGER_SECRET` | Signaturschlüssel für JWT-Session-Cookies | Langer Zufallsstring (z. B. `openssl rand -hex 32`) |
| `HONEYBADGER_ADMIN_PASSWORD` | Initiales Passwort für den Admin-Benutzer | Sicheres Passwort setzen |
| `HONEYBADGER_ENROLLMENT_TOKEN` | Zentraler Flotten-Token für Auto-Enrollment | Eigener geheimer Token (z. B. `hb_fleet_<random>`) |
| `HONEYBADGER_DB_URL` | PostgreSQL-Verbindungsstring inkl. DB-Passwort | Eigenes DB-Passwort setzen (oder weglassen für SQLite) |
| `AUTHENTIK_CLIENT_SECRET` | Nur nötig bei Nutzung von Authentik SSO | Aus dem Authentik-Provider übernehmen |

---

## 🐳 Server-Installation (Docker Compose)

1. **Repository klonen:**
   ```bash
   git clone https://github.com/OeTeJr/HoneyBadger.git
   cd HoneyBadger
   ```
2. **`.env` anlegen und Passwörter/Secrets anpassen:**
   ```bash
   cp .env.example .env
   ```
   Passen Sie in der `.env` mindestens `HONEYBADGER_SECRET`, `HONEYBADGER_ENROLLMENT_TOKEN`, `HONEYBADGER_ADMIN_PASSWORD` und ggf. `HONEYBADGER_DB_URL` an.  
   *(Wenn der Server nur im lokalen Netz per HTTP ohne Reverse Proxy läuft, setzen Sie `HONEYBADGER_FORCE_HTTPS=false`. Da `.env` in `.gitignore` steht, bleiben Ihre Zugangsdaten bei `git pull` sauber erhalten.)*
3. **Container bauen und starten:**
   ```bash
   docker compose up -d --build
   ```
4. **Logs prüfen & Dashboard öffnen:**
   ```bash
   docker compose logs -f honeybadger
   ```
   Das Dashboard ist anschließend unter `http://<server-ip>:8000` erreichbar.

---

## 💻 Server-Installation (Manuell mit Python)

1. **Repository klonen & Virtual Environment anlegen:**
   ```bash
   git clone https://github.com/OeTeJr/HoneyBadger.git
   cd HoneyBadger
   python3 -m venv .venv
   source .venv/bin/activate   # Windows: .venv\Scripts\Activate.ps1
   ```
2. **Abhängigkeiten installieren:**
   ```bash
   pip install -r requirements-backend.txt
   ```
3. **`.env` erstellen und Passwörter anpassen:**
   ```bash
   cp .env.example .env
   ```
4. **Server starten:**
   ```bash
   python backend/run.py
   ```

---

## 🐧 Linux- & Docker-Clients einbinden

1. Im Web-Dashboard auf **`+ Host hinzufügen`** klicken und eine Host-ID (z. B. `debian-srv-01`) vergeben.
2. Den angezeigten Befehl als `root` / mit `sudo` auf dem Linux-Client ausführen:
   ```bash
   curl -sL "https://<dein-server>/install.sh?token=hb_enroll_xxx&host_id=debian-srv-01" | sudo bash
   ```
   *(Ohne Parameter fragt das Skript Server, Host-ID und Token interaktiv ab.)*

Der Installer richtet automatisch `/etc/honeybadger/agent.env`, `/opt/honeybadger`, den Systemdienst (`honeybadger.service` unter systemd bzw. `/etc/init.d/honeybadger` unter Alpine OpenRC) sowie das Terminal-Dashboard `honeybadger` ein.

---

## 🪟 Windows-Clients & Tray-Helper

Der Windows-Agent besteht aus zwei Komponenten:
1. **HoneyBadgerAgent (SYSTEM-Dienst):** Führt Windows-Updates und Winget-Upgrades im Hintergrund mit Systemrechten aus.
2. **Tray-Helper (Benutzersitzung):** Zeigt Status-GUI, Benutzer-Rückfragen und Neustart-Hinweise an und kümmert sich um Per-User-Winget-Pakete.

### Installation (PowerShell als Administrator)
Den Befehl direkt aus dem Web-Dashboard kopieren oder manuell ausführen:
```powershell
irm "https://<dein-server>/install.ps1?token=hb_enroll_xxx&host_id=win-pc-01" | iex
```

### Benutzer-Dialoge im Alltag

- **Programm noch geöffnet:** Läuft eine zu aktualisierende Anwendung (z. B. Chrome, DBeaver oder KeePass) noch, fragt der Tray-Helper vor dem Schließen nach:

  ![Programm noch geöffnet – Benutzer-Abfrage](docs/images/app-running-prompt.png)

- **Neustart erforderlich:** Erfordert ein Patch einen Systemneustart, informiert ein Hinweis-Fenster im Tray – es wird niemals ungefragt neu gestartet:

  ![Neustart erforderlich – Hinweis](docs/images/reboot-required-prompt.png)

*(Nach dem ersten Reboot nach abgeschlossenen Updates erkennt der Agent den bereinigten Systemstatus automatisch und entfernt die `Reboot Pending`-Markierung im Dashboard.)*

---

## 🔗 Authentifizierung & Authentik SSO

- **Lokal:** Anmeldung mit dem in `.env` / `docker-compose.yml` definierten Admin-Konto (`bcrypt` + HTTP-only JWT-Cookie).
- **Authentik SSO (OIDC):** Sobald `AUTHENTIK_BASE_URL`, `AUTHENTIK_CLIENT_ID` und `AUTHENTIK_CLIENT_SECRET` gesetzt sind, erscheint auf der Login-Seite automatisch der Button **„Mit Authentik anmelden (SSO)“**.

---

## 🔄 Agent Self-Update & Windows Build

### Self-Update über das Dashboard
Nach einem Server-Update (`git pull && docker compose up -d --build`) können verbundene Linux- und Windows-Clients direkt über **`Agent Update`** im Dashboard auf die neue Version aktualisiert werden.

### Windows-Binaries selbst bauen & signieren (optional)
Falls Sie den Agenten unter Windows angepasst haben:
```powershell
.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm --onefile --noconsole --name honeybadger-agent-windows --distpath backend/releases agent/agent_main.py
.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm --onefile --noconsole --name honeybadger-tray --distpath backend/releases agent/windows/tray_helper.py
powershell -ExecutionPolicy Bypass -File scripts/sign-windows.ps1
```

---

## 🧪 Automatisierte Tests

```bash
.venv\Scripts\python.exe -m pytest -v tests
```

Die Test-Suite deckt API-Routen, Authentifizierung, Parser (APT, Docker, Winget, Process-Checker), das WebSocket-Protokoll sowie den Zero-Trust-Handshake ab (`16 passed`).

---

## 📄 Lizenz & Unterstützung

Dieses Projekt steht unter der [MIT-Lizenz](LICENSE) – Copyright © 2026 OeTeJr.

Wenn dir HoneyBadger hilft, freue ich mich über einen Kaffee auf [Ko-fi](https://ko-fi.com/oetejr) ☕.
