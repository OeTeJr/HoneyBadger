#!/bin/bash
set -e

# HoneyBadger Linux Agent One-Liner Installer
# Usage: curl -sL http://<server>:8000/install.sh | sudo bash

SERVER_URL="${HONEYBADGER_SERVER:-http://localhost:8000}"
INSTALL_DIR="/usr/local/bin"
SERVICE_FILE="/etc/systemd/system/honeybadger.service"
CONFIG_DIR="/etc/honeybadger"

if [ "$EUID" -ne 0 ]; then
  echo "[-] Bitte als root ausführen!"
  exit 1
fi

echo "=== HoneyBadger Linux Agent Installation ==="
mkdir -p "$CONFIG_DIR"
cat << EOF > "$CONFIG_DIR/agent.env"
HONEYBADGER_SERVER=$SERVER_URL
HONEYBADGER_HOST_ID=$(hostname)
EOF

echo "[+] Lade Agent Binary herunter..."
curl -sSf "$SERVER_URL/releases/honeybadger-agent-linux" -o "$INSTALL_DIR/honeybadger-agent"
chmod +x "$INSTALL_DIR/honeybadger-agent"

echo "[+] Registriere systemd Service..."
cat << EOF > "$SERVICE_FILE"
[Unit]
Description=HoneyBadger Central Patch & Container Agent
After=network.target docker.service

[Service]
Type=simple
EnvironmentFile=$CONFIG_DIR/agent.env
ExecStart=$INSTALL_DIR/honeybadger-agent
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable honeybadger.service
systemctl restart honeybadger.service

echo "[✓] Installation erfolgreich abgeschlossen."
