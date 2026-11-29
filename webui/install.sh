#!/bin/bash
# Install or update ER2 WebUI and passwordless Web Shell (ttyd) on JDCloud ER2
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="/opt/er2-webui"
TTYD_VER="1.7.7"
TTYD_URL="https://github.com/tsl0922/ttyd/releases/download/${TTYD_VER}/ttyd.aarch64"

echo "[1/4] Installing WebUI files to ${INSTALL_DIR}..."
mkdir -p "${INSTALL_DIR}/backend" "${INSTALL_DIR}/frontend/icons"
cp -r "${SCRIPT_DIR}/backend/"*.py "${INSTALL_DIR}/backend/"
cp "${SCRIPT_DIR}/frontend/index.html" "${SCRIPT_DIR}/frontend/style.css" "${SCRIPT_DIR}/frontend/app.js" "${INSTALL_DIR}/frontend/"
cp "${SCRIPT_DIR}/frontend/icons/sprite.svg" "${INSTALL_DIR}/frontend/icons/"

echo "[2/4] Ensuring ttyd (${TTYD_VER} aarch64) is installed..."
if [ ! -x /usr/local/bin/ttyd ]; then
  curl -fsSL "${TTYD_URL}" -o /usr/local/bin/ttyd
  chmod +x /usr/local/bin/ttyd
fi

echo "[3/4] Installing systemd units..."
cp "${SCRIPT_DIR}/er2-webui.service" /etc/systemd/system/er2-webui.service
cp "${SCRIPT_DIR}/er2-shell.service" /etc/systemd/system/er2-shell.service
systemctl daemon-reload

echo "[4/4] Enabling and starting services..."
systemctl enable --now er2-webui.service er2-shell.service
systemctl restart er2-webui.service er2-shell.service
systemctl is-active er2-webui.service er2-shell.service

echo "Done. WebUI: http://192.168.26.1/  |  Web Shell (LAN only): http://192.168.26.1:7681/"
