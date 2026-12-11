#!/usr/bin/env bash
# KleinanzeigenDealRadar – inneres Installationsskript, läuft im LXC.
# Versions-Marker: DEALRADAR-INNER-VERSION 1
set -Eeuo pipefail

APP_DIR="${APP_DIR:-/opt/kleinanzeigen-dealradar}"
APP_USER="${APP_USER:-dealradar}"
APP_PORT="${APP_PORT:-8796}"

msg_info() { echo -e " \033[34mℹ\033[0m $*"; }
msg_ok()   { echo -e " \033[32m✓\033[0m $*"; }
msg_error(){ echo -e " \033[31m✗\033[0m $*" >&2; }
on_error() { local rc=$1 line=$2; msg_error "Fehler im Inner-Skript (Exit $rc, Zeile $line): $BASH_COMMAND"; exit "$rc"; }
trap 'on_error $? $LINENO' ERR

msg_info "Stelle sicher, dass DNS funktioniert"
for _ in 1 2 3; do getent hosts deb.debian.org >/dev/null 2>&1 && break; sleep 2; done

msg_info "Installiere Pakete (Python, Chromium-Abhängigkeiten)"
# libatomic1 ist Pflicht: Playwrights Treiber-Node startet sonst gar nicht
# (sonst stoppt schon `playwright install` mit Exit 127).
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends \
  python3 python3-venv python3-pip sqlite3 curl ca-certificates libatomic1 >/dev/null

msg_info "Lege Nutzer $APP_USER an"
if ! id "$APP_USER" >/dev/null 2>&1; then
  useradd --system --create-home --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
fi

msg_info "App-Dateien nach $APP_DIR"
mkdir -p "$APP_DIR"/data
cp -r /root/dealradar-src/. "$APP_DIR"/
[ -f "$APP_DIR/.env" ] || cp "$APP_DIR/.env.example" "$APP_DIR/.env"
cp -n "$APP_DIR/config/searches.example.yaml" "$APP_DIR/config/searches.yaml" 2>/dev/null || true

msg_info "Python-Umgebung + Playwright-Chromium (mit System-Abhängigkeiten)"
python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --quiet --upgrade pip >/dev/null
"$APP_DIR/venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"
# Browser fest ins App-Verzeichnis installieren: dieses Skript läuft als root,
# der Poller als $APP_USER — ohne festen Pfad sucht Playwright im falschen
# $HOME/.cache ("Executable doesn't exist").
export PLAYWRIGHT_BROWSERS_PATH="$APP_DIR/.cache/ms-playwright"
"$APP_DIR/venv/bin/playwright" install --with-deps chromium >/dev/null 2>&1 \
  || "$APP_DIR/venv/bin/playwright" install chromium
chown -R "$APP_USER:$APP_USER" "$APP_DIR"

msg_info "systemd-Services (API :$APP_PORT + Poller)"
cat > /etc/systemd/system/dealradar-api.service <<EOF
[Unit]
Description=KleinanzeigenDealRadar Web-UI/API
After=network-online.target
Wants=network-online.target

[Service]
User=$APP_USER
WorkingDirectory=$APP_DIR
EnvironmentFile=$APP_DIR/.env
Environment=DEALRADAR_DB=$APP_DIR/data/dealradar.db
Environment=DEALRADAR_SEARCHES=$APP_DIR/config/searches.yaml
Environment=DEALRADAR_PROFILE_DIR=$APP_DIR/data/browser-profile
Environment=PLAYWRIGHT_BROWSERS_PATH=$APP_DIR/.cache/ms-playwright
ExecStart=$APP_DIR/venv/bin/uvicorn app.main:app --host 0.0.0.0 --port $APP_PORT
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/dealradar-poller.service <<EOF
[Unit]
Description=KleinanzeigenDealRadar Poller
After=network-online.target dealradar-api.service
Wants=network-online.target

[Service]
User=$APP_USER
WorkingDirectory=$APP_DIR
EnvironmentFile=$APP_DIR/.env
Environment=DEALRADAR_DB=$APP_DIR/data/dealradar.db
Environment=DEALRADAR_SEARCHES=$APP_DIR/config/searches.yaml
Environment=DEALRADAR_PROFILE_DIR=$APP_DIR/data/browser-profile
Environment=PLAYWRIGHT_BROWSERS_PATH=$APP_DIR/.cache/ms-playwright
ExecStart=$APP_DIR/venv/bin/python -m app.service --loop
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable dealradar-api dealradar-poller >/dev/null 2>&1 || true
systemctl restart dealradar-api dealradar-poller
msg_ok "Fertig. Jetzt Web-UI öffnen und Keys/Suchen eintragen: http://<CT-IP>:$APP_PORT"
