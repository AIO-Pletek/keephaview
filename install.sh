#!/usr/bin/env bash
# KeephaView installer — deploy the HAProxy + Keepalived web monitor on the host.
# Usage: ./install.sh   (run as root)
set -euo pipefail

APP_DIR="/opt/keephaview"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UNIT="keephaview"

log(){ echo -e "\033[36m[keephaview]\033[0m $*"; }

if [[ $EUID -ne 0 ]]; then echo "run as root"; exit 1; fi

log "target dir: $APP_DIR"
mkdir -p "$APP_DIR"

# --- app files (no .venv yet) ---
tar -C "$SRC_DIR" --exclude='.venv' --exclude='*.pyc' --exclude='__pycache__' \
    -cf - app.py static install.sh keephaview.service README.md docs test wheels 2>/dev/null \
  | tar -C "$APP_DIR" -xf -

# --- venv: reuse bundled one if it imports, else build from system python ---
if [[ -d "$SRC_DIR/.venv" ]]; then
  log "copying bundled venv"
  cp -a "$SRC_DIR/.venv" "$APP_DIR/.venv"
fi
if ! "$APP_DIR/.venv/bin/python" -c "import fastapi, uvicorn" 2>/dev/null; then
  log "bundled venv not usable here — rebuilding with system python3"
  rm -rf "$APP_DIR/.venv"
  python3 -m venv "$APP_DIR/.venv"
  if [[ -d "$APP_DIR/wheels" ]] && compgen -G "$APP_DIR/wheels/*" > /dev/null; then
    log "installing from bundled wheels (offline)"
    if ! "$APP_DIR/.venv/bin/pip" install -q --no-index --find-links "$APP_DIR/wheels" fastapi "uvicorn[standard]"; then
      log "offline install failed — falling back to online pip"
      "$APP_DIR/.venv/bin/pip" install -q fastapi "uvicorn[standard]"
    fi
  else
    log "installing fastapi + uvicorn[standard] (online)"
    "$APP_DIR/.venv/bin/pip" install -q fastapi "uvicorn[standard]"
  fi
fi
log "python: $("$APP_DIR/.venv/bin/python" -V 2>&1)"

# --- tunables (edit before restarting the service if needed) ---
cat > "$APP_DIR/keephaview.env" <<EOF
# KeephaView runtime config
HA_PORT=8080
HA_HOST=0.0.0.0
HA_DB=/var/lib/keephaview/history.db
# stats socket: leave empty to auto-detect from haproxy.cfg \`stats socket\` line.
# Examples: /run/haproxy/admin.sock  or  127.0.0.1:8404
HAPROXY_STATS_SOCKET=
HAPROXY_STATS_LEVEL=admin
HAPROXY_CFG=/etc/haproxy/haproxy.cfg
KEEPALIVED_CFG=/etc/keepalived/keepalived.conf
# log files: leave empty to auto-detect (file > journal > /var/log/messages)
#HAPROXY_LOG_FILE=/var/log/haproxy.log
#KEEPALIVED_LOG_FILE=/var/log/keepalived.log
HA_INTERVAL=5
HA_RETENTION_DAYS=7
EOF
log "wrote $APP_DIR/keephaview.env (adjust stats socket / paths if non-default)"

# --- runtime dirs ---
mkdir -p /var/lib/keephaview "$APP_DIR/logs"
chown -R root:root /var/lib/keephaview 2>/dev/null || true

# --- systemd unit ---
cat > /etc/systemd/system/$UNIT.service <<EOF
[Unit]
Description=KeephaView — HAProxy + Keepalived web monitor
After=network.target

[Service]
Type=simple
WorkingDirectory=$APP_DIR
EnvironmentFile=$APP_DIR/keephaview.env
ExecStart=$APP_DIR/.venv/bin/python -m uvicorn app:app --host \${HA_HOST} --port \${HA_PORT}
Restart=always
RestartSec=3
User=root
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable $UNIT
systemctl restart $UNIT
sleep 1
systemctl --no-pager status $UNIT | head -5
echo
log "done. open http://<host>:8080"
